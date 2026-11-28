#!/usr/bin/env bash
# One-time setup on Linux (tested target: Ubuntu 22.04/24.04) for BLE ELM327 adapters such as "OBDBLE".
set -e
cd "$(dirname "$(readlink -f "$0")")"
echo "1/3  System packages (Python venv + BlueZ Bluetooth stack)"
if command -v apt-get >/dev/null; then
  sudo apt-get install -y python3-venv bluez
fi
echo "2/3  Python environment (.venv)"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements-linux.txt
mkdir -p logs
[ -f bridge.json ] || cp bridge.example.json bridge.json
echo "3/3  Done."
echo
echo "Adapter settings are in bridge.json (name is \"OBDBLE\"). To see nearby BLE devices:"
echo "   .venv/bin/python ble_bridge.py --scan"
echo "Then, with the adapter plugged in and the engine running:"
echo "   ./start_linux.sh          dashboard on this laptop"
echo "   ./start_linux.sh --lan    also open it from your phone on the same Wi-Fi or hotspot"
echo "   ./start_linux.sh --replay try it without a car"
