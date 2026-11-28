#!/usr/bin/env bash
# Start the BLE bridge (if not running) and the dashboard on Linux.
#   ./start_linux.sh [--lan] [--replay] [--protocol N] [other obd_dashboard.py options]
cd "$(dirname "$(readlink -f "$0")")"
mkdir -p logs
ARGS=()
LAN=0
for a in "$@"; do
  if [[ "$a" == "--lan" ]]; then LAN=1; else ARGS+=("$a"); fi
done
[[ $LAN == 1 ]] && ARGS+=(--host 0.0.0.0)

open_browser() { (sleep 2; xdg-open "http://127.0.0.1:8327" >/dev/null 2>&1) & }

pkill -f "obd_dashboard.py" 2>/dev/null; sleep 1
if [[ " ${ARGS[*]} " == *" --replay"* || " ${ARGS[*]} " == *" --demo "* ]]; then
  echo "Replay dashboard: http://127.0.0.1:8327"
  open_browser
  exec .venv/bin/python -u obd_dashboard.py "${ARGS[@]}"
fi

if ! pgrep -f "ble_bridge.py" >/dev/null; then
  echo "Starting the BLE bridge (log: logs/bridge.log)…"
  nohup .venv/bin/python -u ble_bridge.py >> logs/bridge.log 2>&1 &
fi
echo "Dashboard: http://127.0.0.1:8327"
open_browser
# keep the laptop from sleeping while the dashboard runs (closing the lid may still suspend it)
if command -v systemd-inhibit >/dev/null; then
  exec systemd-inhibit --what=idle:sleep --why="OBD dashboard running" .venv/bin/python -u obd_dashboard.py "${ARGS[@]}"
fi
exec .venv/bin/python -u obd_dashboard.py "${ARGS[@]}"
