#!/bin/bash
# service.sh: keep FIFO (600) running at http://localhost:8765 in the background.
#
# Uses macOS launchd (a "LaunchAgent"): the server starts now, starts again every
# time you log in, and restarts by itself if it ever crashes. It keeps running when
# you close VS Code, the terminal or Claude. The 10 bots only browse while a WINDOW
# page is open; the rest of the time they wait.
#
#   ./service.sh install                  start it and keep it on
#   ./service.sh install --record-video   same, with any server.py flags
#   ./service.sh status                   is it running?
#   ./service.sh logs                     server messages (start, errors); no visit log is kept here
#   ./service.sh restart                  after you edit server.py or fifo.json
#   ./service.sh uninstall                stop it and remove it for good

set -euo pipefail

LABEL="local.fifo-600"
HERE="$(cd "$(dirname "$0")" && pwd)"            # fifo-600
PY="$HERE/.venv/bin/python"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HERE/server.log"
DOMAIN="gui/$(id -u)"

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

case "${1:-}" in
  install|start)
    shift || true
    [ -x "$PY" ] || { echo "no $PY: make the venv first (see README)"; exit 1; }
    mkdir -p "$HOME/Library/LaunchAgents"
    # write the LaunchAgent file (plistlib takes care of the XML)
    "$PY" - "$PLIST" "$PY" "$HERE/server.py" "$HERE" "$LOG" "$LABEL" "$@" <<'EOF'
import plistlib, sys
plist, py, server, root, log, label, *flags = sys.argv[1:]
with open(plist, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [py, "-u", server, *flags],
        "WorkingDirectory": root,
        "RunAtLoad": True,              # start now and at every login
        "KeepAlive": True,              # restart if it stops
        "ThrottleInterval": 10,         # but not more than once every 10 s
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1"},
    }, f)
EOF
    if loaded; then launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true; sleep 1; fi
    rm -f "$LOG"                        # fresh server log each install (launchd creates it)
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "FIFO (600) is on: http://localhost:8765"
    echo "  server messages: $LOG"
    echo "  stop for good: $0 uninstall"
    ;;

  uninstall|stop)
    if loaded; then launchctl bootout "$DOMAIN/$LABEL"; fi
    rm -f "$PLIST"
    echo "FIFO (600) stopped and removed (it won't start at login any more)"
    ;;

  restart)
    loaded || { echo "not installed: run $0 install"; exit 1; }
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "restarted"
    ;;

  status)
    if loaded; then
      launchctl print "$DOMAIN/$LABEL" | grep -E "^	(state|pid|last exit code) =" || true
    else
      echo "not installed"
    fi
    code=$(curl -s -o /dev/null -m 3 -w "%{http_code}" http://127.0.0.1:8765/ || true)
    echo "http://localhost:8765 -> ${code:-no answer}"
    ;;

  logs)
    tail -n 40 -f "$LOG"
    ;;

  *)
    sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
    ;;
esac
