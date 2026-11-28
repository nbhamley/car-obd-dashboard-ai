"""Adapter settings shared by both bridges (bt_bridge.py on macOS, ble_bridge.py on Linux).

Settings come from bridge.json in the project folder (copy bridge.example.json), and environment
variables override them. A file is used because macOS starts "OBD Bridge.app" through `open`,
which does not pass the shell's environment variables to the app.

    name     part of the adapter's Bluetooth name, matched without case ("OBD" finds OBDII, OBDBLE, OBD2...)
    address  exact Bluetooth address; wins over name when set
    tcp_port local port the bridge serves the adapter on (the dashboard connects here)
    stall_seconds  bytes sent and nothing back for this long means the link is stuck
    ble_service, ble_notify, ble_write  optional BLE UUIDs, only if auto-detection picks the wrong ones
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_FILE = os.path.join(HERE, "bridge.json")

DEFAULTS = {
    "name": "OBD",
    "address": "",
    "tcp_port": 35000,
    # ELM327 protocol search on older cars can stay silent for 10+ s; 6 s used to cut it off mid-search
    "stall_seconds": 15.0,
    "ble_service": "",
    "ble_notify": "",
    "ble_write": "",
}

ENV = {
    "name": "OBD_BT_NAME", "address": "OBD_BT_ADDR", "tcp_port": "OBD_TCP_PORT",
    "stall_seconds": "OBD_STALL_SECONDS", "ble_service": "OBD_BLE_SERVICE",
    "ble_notify": "OBD_BLE_NOTIFY", "ble_write": "OBD_BLE_WRITE",
}

# Names cheap adapters commonly use, matched as substrings when the configured name finds nothing.
KNOWN_NAMES = ("OBD", "ELM", "VLINK", "V-LINK", "VEEPEAK", "KONNWEI", "VGATE", "ICAR", "CARISTA", "VIECAR")


def load():
    conf = dict(DEFAULTS)
    try:
        with open(CONF_FILE) as f:
            conf.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    for key, var in ENV.items():
        if os.environ.get(var):
            conf[key] = os.environ[var]
    conf["tcp_port"] = int(conf["tcp_port"])
    conf["stall_seconds"] = float(conf["stall_seconds"])
    conf["address"] = (conf["address"] or "").strip()
    return conf


def name_score(device_name, wanted):
    """2 = contains the configured name, 1 = looks like a common adapter name, 0 = not an adapter."""
    n = (device_name or "").upper().replace(" ", "")
    if not n:
        return 0
    w = (wanted or "").upper().replace(" ", "")
    if w and w in n:
        return 2
    return 1 if any(k in n for k in KNOWN_NAMES) else 0


def pick(devices, conf):
    """devices: list of (name, address, obj). Returns the obj of the best match, or None."""
    if conf["address"]:
        for name, addr, obj in devices:
            if (addr or "").upper().replace("-", ":") == conf["address"].upper().replace("-", ":"):
                return obj
    scored = sorted(((name_score(name, conf["name"]), name or "", obj) for name, addr, obj in devices),
                    key=lambda x: -x[0])
    return scored[0][2] if scored and scored[0][0] > 0 else None
