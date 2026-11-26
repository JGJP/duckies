// Non-interactive snapshot of the notifier board: the same lanes the supervisor's
// dashboard shows (NEEDS ATTENTION / DONE / EXECUTING / WAITING), grouped and printed as
// plain text so it can be piped, messaged, or read over a wire. Reuses the SAME parse +
// readLanes the supervisor uses, so it can't drift from the live view.
//
//   tsx duckies-status.ts            # human-readable board
//   tsx duckies-status.ts --json     # machine-readable {attention,done,running} lane lists
//   tsx duckies-status.ts --lanes    # every lane, set-aside ones included, with what a client needs
//                                    # to show and reach it (its tmux session, dir, file + line)
//   tsx duckies-status.ts --show <label> [pane]
//                                    # bring a lane's session up the way the board's enter does: wake
//                                    # it if asleep, and bang its header so the supervisor spawns it
//   tsx duckies-status.ts --snooze <label> <pane> <untilMs>
//   tsx duckies-status.ts --unsnooze <label> <pane>
//                                    # snooze a lane's current notification until then (epoch ms), or
//                                    # cancel that, as the board's `s` does — via the running supervisor
//                                    # (add --sleep to sleep & snooze, as `S` does: woken on expiry)
//   tsx duckies-status.ts --dismiss|--undismiss|--clear|--done|--sleep <label> <pane>
//                                    # the board's `d` (and `u` undoing it), `x` (a `%` clear, and
//                                    # dismissed), `D` (an attention lane marked [DONE]) and `z`
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { controlFiles, loadAliases, loadMacros, loadWidgets, parse } from './duckies'
import { applyNotify, clearLane, dismissKey, markLaneDone, readLanes, requestNotify, revealLaneHeader, Store, toggleSleep, type Lane, type NotifyRequest } from './duckies-notify'

const STATE = join(dirname(fileURLToPath(import.meta.url)), 'state')

function lanes(): Lane[] {
	const aliases = loadAliases()
	const macros = loadMacros()
	const widgets = loadWidgets()
	const parsed = controlFiles().map((f) => {
		try {
			return { file: f, sessions: parse(readFileSync(f, 'utf8'), aliases, macros, widgets).sessions }
		} catch {
			return { file: f, sessions: [] }
		}
	})
	return readLanes(parsed, STATE)
}

// Show only lanes the supervisor's board shows as active — drop the ones the human
// has dismissed, snoozed, or put to sleep (same filter as the menu's `active` set).
const store = new Store(join(STATE, 'notify.json'))
const now = Date.now()

const show = process.argv.indexOf('--show')
if (show >= 0) {
	const label = process.argv[show + 1]
	const pane = Number(process.argv[show + 2] ?? 1)
	const l = lanes().find((x) => x.label === label && x.pane === pane)
	if (!l) {
		process.stderr.write(`no lane ${label}${pane > 1 ? `:${pane}` : ''}\n`)
		process.exit(1)
	}
	if (l.asleep) {
		toggleSleep(l)
		store.clearSleepSnooze(dismissKey(l))
	}
	revealLaneHeader(l)
	process.exit(0)
}

// A live supervisor's board keeps the store in memory, so ask it to apply the change (it does at its
// next tick); with none running, the store on disk is the only copy and is safe to change here.
function supervisorRunning(): boolean {
	try {
		process.kill(Number(readFileSync(join(STATE, 'supervisor.lock'), 'utf8').trim()), 0)
		return true
	} catch (e) {
		return (e as NodeJS.ErrnoException).code === 'EPERM'
	}
}

const snoozeArg = process.argv.findIndex((a) => a === '--snooze' || a === '--unsnooze')
if (snoozeArg >= 0) {
	const [label, paneArg, untilArg] = process.argv.slice(snoozeArg + 1)
	const pane = Number(paneArg ?? 1)
	const l = lanes().find((x) => x.label === label && x.pane === pane)
	if (!l) {
		process.stderr.write(`no lane ${label}${pane > 1 ? `:${pane}` : ''}\n`)
		process.exit(1)
	}
	const until = Number(untilArg)
	if (process.argv[snoozeArg] === '--snooze' && !(until > now)) {
		process.stderr.write(`bad snooze time ${untilArg ?? ''}\n`)
		process.exit(1)
	}
	const sleep = process.argv[snoozeArg] === '--snooze' && process.argv.includes('--sleep')
	if (sleep && !l.asleep) toggleSleep(l)
	const req: NotifyRequest = process.argv[snoozeArg] === '--snooze' ? { op: 'snooze', key: dismissKey(l), until, sleep } : { op: 'unsnooze', key: dismissKey(l) }
	if (supervisorRunning()) requestNotify(STATE, req)
	else applyNotify(store, req)
	process.exit(0)
}

// Dismissing has to go through the board just like a snooze; a clear and the rest only edit the .dk
// file, which the supervisor watches.
const laneOp = process.argv.findIndex((a) => ['--dismiss', '--undismiss', '--clear', '--done', '--sleep'].includes(a))
if (laneOp >= 0) {
	const op = process.argv[laneOp]
	const [label, paneArg] = process.argv.slice(laneOp + 1)
	const pane = Number(paneArg ?? 1)
	const l = lanes().find((x) => x.label === label && x.pane === pane)
	if (!l) {
		process.stderr.write(`no lane ${label}${pane > 1 ? `:${pane}` : ''}\n`)
		process.exit(1)
	}
	const notify = (req: NotifyRequest) => (supervisorRunning() ? requestNotify(STATE, req) : applyNotify(store, req))
	if (op === '--dismiss') notify({ op: 'dismiss', key: dismissKey(l) })
	else if (op === '--undismiss') notify({ op: 'undismiss', key: dismissKey(l) })
	else if (op === '--sleep') toggleSleep(l)
	else if (op === '--done') {
		if (l.status !== 'ATTENTION') {
			process.stderr.write(`${label}${pane > 1 ? `:${pane}` : ''} doesn't need attention (${l.status})\n`)
			process.exit(1)
		}
		markLaneDone(l)
	} else {
		if (l.idle) {
			process.stderr.write(`${label}${pane > 1 ? `:${pane}` : ''} has nothing to clear\n`)
			process.exit(1)
		}
		// A [NEEDS ATTENTION] frontier blocks duckies's `%` clear, so demote it to [DONE] first.
		if (l.status === 'ATTENTION') markLaneDone(l)
		clearLane(l)
		notify({ op: 'dismiss', key: dismissKey(l) })
	}
	process.exit(0)
}

if (process.argv.includes('--lanes')) {
	const full = lanes().map((l) => ({
		id: l.id,
		label: l.label,
		pane: l.pane,
		status: l.status,
		text: l.text,
		at: l.at,
		dir: l.dir,
		file: l.file,
		line: l.line,
		session: `__${l.label}`,
		asleep: l.asleep,
		idle: !!l.idle,
		dismissed: !!l.idle || store.isDismissed(dismissKey(l)),
		snoozed: store.isSnoozed(dismissKey(l), now),
	}))
	process.stdout.write(JSON.stringify(full) + '\n')
	process.exit(0)
}

const all = lanes().filter((l) => !l.asleep && !store.isDismissed(dismissKey(l)) && !store.isSnoozed(dismissKey(l), now))
const attention = all.filter((l) => l.status === 'ATTENTION' || l.status === 'ERROR')
const done = all.filter((l) => l.status === 'DONE').sort((a, b) => a.at - b.at)
const running = all.filter((l) => l.status === 'EXECUTING' || l.status === 'WAITING')

if (process.argv.includes('--json')) {
	const slim = (l: Lane) => ({ id: l.id, label: l.label, status: l.status, text: l.text })
	process.stdout.write(JSON.stringify({ attention: attention.map(slim), done: done.map(slim), running: running.map(slim) }, null, 2) + '\n')
	process.exit(0)
}

const clip = (s: string, n = 72) => (s.length > n ? s.slice(0, n - 1) + '…' : s)
const line = (l: Lane) => `  ${l.label}${l.pane > 1 ? `:${l.pane}` : ''} — ${clip(l.text.replace(/\s+/g, ' ').trim())}`

const out: string[] = []
out.push(`NEEDS ATTENTION (${attention.length})`)
out.push(...(attention.length ? attention.map(line) : ['  —']))
out.push('')
out.push(`DONE (${done.length})`)
out.push(...(done.length ? done.map(line) : ['  —']))
out.push('')
out.push(`RUNNING (${running.length})`)
out.push(...(running.length ? running.map(line) : ['  —']))

process.stdout.write(out.join('\n') + '\n')
