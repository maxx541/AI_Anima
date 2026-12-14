#!/bin/bash
# muse-slack watchdog: keeps monitor.py alive.
#
# Run it on a schedule (cron / Muse hook / Task Scheduler), e.g. every
# 5-10 minutes. Each run:
#   - if the monitor pid is alive AND monitor.heartbeat is fresh
#     (<= HEARTBEAT_STALE_SECS, default 120s): print OK, do nothing.
#   - otherwise: kill any stale monitor, rotate monitor.log, start a new
#     monitor fully detached (nohup) so the scheduler cannot kill it.
#
# Tokens: inherited from this script's environment
# (SLACK_BOT_TOKEN / SLACK_APP_TOKEN), or read by monitor.py itself from
# the token files named in config.yaml. This script never reads token
# values; it only warns when neither source looks present.
#
# Output contract:
#   "OK ..."    healthy or recovered
#   "ALERT: ..." monitor could not be (re)started / token rejected
#
# Usage: watchdog.sh [--check]   (--check reports status, never restarts)
set -u
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEARTBEAT_STALE_SECS="${HEARTBEAT_STALE_SECS:-120}"
PYTHON="${PYTHON:-python3}"
CONFIG="${MUSE_SLACK_CONFIG:-$DIR/config.yaml}"
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

# Never overlap: two watchdog runs must not start two monitors.
exec 9>"$DIR/watchdog.lock"
if ! flock -n 9; then
  echo "OK another watchdog run in progress"
  exit 0
fi

now=$(date +%s)
pid=""
[ -f "$DIR/monitor.pid" ] && pid=$(cat "$DIR/monitor.pid" 2>/dev/null || true)
alive=0
if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then alive=1; fi

heartbeat_age=999999
if [ -f "$DIR/monitor.heartbeat" ]; then
  hb=$(cat "$DIR/monitor.heartbeat" 2>/dev/null || echo 0)
  case "$hb" in ''|*[!0-9]*) hb=0;; esac
  heartbeat_age=$((now - hb))
fi

if [ "$alive" = 1 ] && [ "$heartbeat_age" -le "$HEARTBEAT_STALE_SECS" ]; then
  echo "OK monitor pid=$pid heartbeat_age=${heartbeat_age}s"
  exit 0
fi

echo "monitor unhealthy: alive=$alive pid=${pid:-none} heartbeat_age=${heartbeat_age}s"
if [ "$CHECK_ONLY" = 1 ]; then
  echo "ALERT: monitor unhealthy (check only, not restarting)"
  exit 1
fi

# Token presence sanity check (values are never read or printed).
if [ -z "${SLACK_BOT_TOKEN:-}" ] && [ -z "${SLACK_APP_TOKEN:-}" ] \
   && ! grep -q "token_file" "$CONFIG" 2>/dev/null; then
  echo "ALERT: no SLACK_BOT_TOKEN/SLACK_APP_TOKEN in env and no token_file in $CONFIG"
  exit 1
fi

# Stop the stale process, if any.
if [ "$alive" = 1 ]; then
  kill "$pid" 2>/dev/null || true
  for _ in 1 2 3 4 5; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  kill -9 "$pid" 2>/dev/null || true
fi

# Rotate log, keep one previous generation.
[ -f "$DIR/monitor.log" ] && mv -f "$DIR/monitor.log" "$DIR/monitor.log.1"

# Start detached; env (incl. tokens) is inherited.
nohup "$PYTHON" "$DIR/monitor.py" --config "$CONFIG" \
  >>"$DIR/monitor.log" 2>&1 &
new_pid=$!
disown 2>/dev/null || true

# Give it a moment to write pid/heartbeat or fail loudly (token rejected).
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if grep -q "TOKEN REJECTED" "$DIR/monitor.log" 2>/dev/null; then
    echo "ALERT: monitor reports TOKEN REJECTED; fix tokens/scopes, see monitor.log"
    exit 1
  fi
  if [ -f "$DIR/monitor.heartbeat" ]; then
    hb=$(cat "$DIR/monitor.heartbeat" 2>/dev/null || echo 0)
    case "$hb" in ''|*[!0-9]*) hb=0;; esac
    if [ $(( $(date +%s) - hb )) -le "$HEARTBEAT_STALE_SECS" ] \
       && kill -0 "$new_pid" 2>/dev/null; then
      echo "OK monitor restarted pid=$new_pid"
      exit 0
    fi
  fi
  kill -0 "$new_pid" 2>/dev/null || break
done

if kill -0 "$new_pid" 2>/dev/null; then
  echo "OK monitor restarted pid=$new_pid (heartbeat not yet confirmed)"
  exit 0
fi
echo "ALERT: monitor failed to start; see $DIR/monitor.log"
exit 1
