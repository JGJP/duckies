#!/bin/sh
# Installs a launchd agent that keeps `nr start` running in the `duckies` tmux
# session: every 30s, if it isn't running anywhere (e.g. in another tmux
# session), the session is (re)created. Re-run after editing this file.
set -eu
LABEL=jp.co.werks.duckies
SESSION=duckies
ROOT=$(cd "$(dirname "$0")" && pwd)
PATTERN='[d]uckies-run.ts'
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
KEEP="pgrep -qf '$PATTERN' || { tmux kill-session -t '=$SESSION' 2>/dev/null; tmux new-session -d -s '$SESSION' -c '$ROOT' fish -lc 'nr start'; }"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/sh</string><string>-c</string><string>$KEEP</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>StartInterval</key><integer>30</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/tmp/$LABEL.log</string>
  <key>StandardErrorPath</key><string>/tmp/$LABEL.log</string>
</dict>
</plist>
PLIST
plutil -lint -s "$PLIST"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed $PLIST"
