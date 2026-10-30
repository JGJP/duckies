"""Sublime command: mark the current duckies line for reveal, then save.

Prepends a `!` to each selected line — right after its leading tabs, where parse() in
duckies.ts looks for the sigil — and saves the file. On the next tick the supervisor
switches the attached tmux client to that item's pane (the shell for a `$command`, the
claude pane for a prompt, the session for a header/worktree), then strips the `!` itself,
so the mark is self-consuming. Idempotent: a line that already carries a leading `!` is
left untouched, and saving still re-fires the reveal.

Installed into Packages/User by setup.ts (alongside duckies.sublime-syntax); Sublime
auto-loads any *.py there. The command palette entry lives in duckies.sublime-commands.
"""

import os
import re

import sublime
import sublime_plugin


def _is_duckies(view):
    # Only offer the command in `.dk` buffers. Prefer the ST4 syntax scope; fall back
    # to the settings string so it still works on older builds / unassigned syntaxes.
    syntax = view.syntax() if hasattr(view, "syntax") else None
    if syntax is not None:
        return syntax.scope == "source.duckies"
    return (view.settings().get("syntax") or "").lower().endswith("duckies.sublime-syntax")


_saved_caret = {}
_reloading = set()


class DuckiesPreserveCaret(sublime_plugin.EventListener):
    """Keep the caret and scroll put when the supervisor rewrites a `.dk` file.

    duckies saves via atomic rename (write a temp, rename it over the file), which swaps
    the file's inode; Sublime sees that as an external change and reloads the clean
    buffer, and the reload yanks the caret away (to the top, or some fixed line) rather
    than leaving it where the user had it. Sublime exposes no pre-reload hook, so we can't
    snapshot right before — instead we remember the caret on every real cursor move and
    restore it after the reload, so an edit duckies makes doesn't move the user's cursor.

    The reload both empties the buffer (a selection change to (0, 0)) and then repositions
    the caret itself (more selection changes) — all of which would overwrite the position
    we want to keep. So while a reload is in flight we stop tracking (the `_reloading`
    gate) and restore from the last position the user actually set.

    Position is kept by row/col (not raw offset): if the supervisor inserts/removes a
    status line, the caret stays on the same screen row rather than sliding with the text.
    """

    def _track(self, view):
        # size 0 is the buffer-clear Sublime does at the very start of a reload, before
        # on_reload fires the `_reloading` gate — guard it explicitly so the clear's
        # jump to (0, 0) can't overwrite the position we're about to put back.
        if not _is_duckies(view) or view.id() in _reloading or view.size() == 0 or view.is_loading():
            return
        _saved_caret[view.id()] = (
            [(view.rowcol(r.a), view.rowcol(r.b)) for r in view.sel()],
            view.viewport_position(),
        )

    def _restore(self, view):
        vid = view.id()
        state = _saved_caret.get(vid)
        if state is None or not _is_duckies(view):
            return
        regions, viewport = state
        # Ignore the reload's own caret moves until it settles, then resume tracking.
        _reloading.add(vid)

        def apply():
            sel = view.sel()
            sel.clear()
            for (row_a, col_a), (row_b, col_b) in regions:
                sel.add(sublime.Region(view.text_point(row_a, col_a), view.text_point(row_b, col_b)))
            view.set_viewport_position(viewport, False)

        # Defer: the reload repositions the caret itself, so an inline restore gets
        # overridden — running on the next tick (and once more after) lets ours win.
        sublime.set_timeout(apply, 0)
        sublime.set_timeout(apply, 30)
        sublime.set_timeout(lambda: _reloading.discard(vid), 100)

    def on_close(self, view):
        _saved_caret.pop(view.id(), None)
        _reloading.discard(view.id())

    on_selection_modified = _track
    # External-change reloads fire on_reload; a user-invoked revert fires on_revert.
    on_reload = _restore
    on_revert = _restore


class DuckiesRevealCommand(sublime_plugin.TextCommand):
    def run(self, edit):
        view = self.view
        # The insert column for each line touched by a selection: just past its leading
        # tab run. Dedupe (multi-cursor on one line) and skip lines already marked.
        cols = set()
        for region in view.sel():
            for line in view.lines(region):
                text = view.substr(line)
                tabs = len(text) - len(text.lstrip("\t"))
                col = line.begin() + tabs
                if view.substr(sublime.Region(col, col + 1)) != "!":
                    cols.add(col)
        # Insert bottom-to-top so earlier inserts don't shift later columns.
        for col in sorted(cols, reverse=True):
            view.insert(edit, col, "!")
        # Save once, after this edit is committed, to trigger the supervisor.
        sublime.set_timeout(lambda: view.run_command("save"), 0)

    def is_enabled(self):
        return _is_duckies(self.view)

    def is_visible(self):
        return _is_duckies(self.view)


# ---------------------------------------------------------------- autocomplete
#
# Offer the names duckies resolves at runtime as you type: `@` → macros, `&`/`&&` →
# widgets, and a bare word at a header position → labels (alias keys plus the `~/_dev`
# repos a bare name resolves to). The sources are the same per-machine config files
# duckies.ts reads, honouring the same env overrides, so completions always match what
# the supervisor would actually resolve. Files are tiny and re-read only when their
# mtime changes (`_cached`), so completing on every keystroke stays cheap.


def _config_dir():
    return os.environ.get("DUCKIES_CONFIG_DIR") or os.path.expanduser("~/.config/duckies")


def _macros_file():
    return os.environ.get("DUCKIES_MACROS") or os.path.join(_config_dir(), "macros.yaml")


def _widgets_file():
    return os.environ.get("DUCKIES_WIDGETS") or os.path.join(_config_dir(), "widgets.yaml")


def _aliases_file():
    return os.environ.get("DUCKIES_ALIASES") or os.path.join(_config_dir(), "aliases.yaml")


def _dev_dir():
    return os.environ.get("DUCKIES_DEV_DIR") or os.path.expanduser("~/_dev")


_cache = {}


def _cached(key, path, load):
    # Re-run `load` only when `path`'s mtime changes; cache the result per key.
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    hit = _cache.get(key)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    value = load(path) if mtime is not None else []
    _cache[key] = (mtime, value)
    return value


def _top_keys(path):
    # The column-0 `name:` keys of a YAML mapping — macros/widgets/aliases are all flat
    # top-level maps, so a dependency-free line scan suffices (Sublime ships no PyYAML).
    keys = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^([^\s#][^:]*):(?:\s|$)", line)
                if m:
                    keys.append(m.group(1).strip())
    except OSError:
        pass
    return keys


def _dev_repos(path):
    try:
        return [n for n in os.listdir(path) if not n.startswith(".") and os.path.isdir(os.path.join(path, n))]
    except OSError:
        return []


def _macros():
    return _cached("macros", _macros_file(), _top_keys)


def _widgets():
    return _cached("widgets", _widgets_file(), _top_keys)


def _labels():
    # Alias keys plus `~/_dev` repo names — exactly what resolveTarget maps a bare header to.
    seen, out = set(), []
    for name in _cached("aliases", _aliases_file(), _top_keys) + _cached("dev", _dev_dir(), _dev_repos):
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _item(name, kind, annotation):
    return sublime.CompletionItem(name, annotation=annotation, completion=name, kind=kind)


class DuckiesCompletions(sublime_plugin.EventListener):
    MACRO_KIND = (sublime.KIND_ID_FUNCTION, "@", "Macro")
    WIDGET_KIND = (sublime.KIND_ID_NAMESPACE, "&", "Widget")
    LABEL_KIND = (sublime.KIND_ID_VARIABLE, "#", "Label")

    def on_query_completions(self, view, prefix, locations):
        if not _is_duckies(view):
            return None
        point = locations[0]
        line = view.line(point)
        head = view.substr(sublime.Region(line.begin(), point)).lstrip("\t")
        # A leading reveal `!` / sleep `?` sits before the sigil — step past one.
        if head[:1] in "!?":
            head = head[1:]
        if head.startswith("@"):
            items = [_item(n, self.MACRO_KIND, "macro") for n in _macros()]
            return (items, sublime.INHIBIT_WORD_COMPLETIONS)
        if head.startswith("&"):
            items = [_item(n, self.WIDGET_KIND, "widget") for n in _widgets()]
            return (items, sublime.INHIBIT_WORD_COMPLETIONS)
        # A header/worktree label: a bare word (no sigil, no path separator) at the start
        # of the line's content. Don't inhibit word completions — a header can be any new name.
        if re.match(r"^[\w.\-]*$", head):
            return [_item(n, self.LABEL_KIND, "label") for n in _labels()]
        return None
