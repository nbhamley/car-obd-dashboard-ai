#!/usr/bin/env bash
# Stop the dashboard and the BLE bridge.
pkill -f "obd_dashboard.py"; pkill -f "ble_bridge.py"; echo stopped
