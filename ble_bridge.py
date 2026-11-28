"""
ELM327 Bluetooth Low Energy (BLE) -> TCP bridge, for Linux (and anywhere bleak runs).

Many cheap ELM327 adapters (names like OBDBLE, "IOS-Vlink", Vgate iCar Pro BLE, Veepeak BLE) speak
only Bluetooth Low Energy. They have no serial port to pair, so /dev/rfcomm and the macOS
"OBD Bridge.app" can't reach them. This bridge talks to the adapter's BLE data channel with bleak
and serves the same raw byte stream on tcp://127.0.0.1:35000, exactly like bt_bridge.py does on a
Mac, so obd_dashboard.py works unchanged.

What it does
  * Scans for the adapter (bridge.json "name"/"address"; default: any name containing "OBD").
  * Finds the BLE characteristics to talk through (FFF0/FFF1/FFF2, FFE0/FFE1, 18F0/2AF0/2AF1, Nordic
    UART, vLinker), or uses ble_service / ble_notify / ble_write from bridge.json.
  * Checks the adapter really answers (ATI), then marks the link "up" in logs/bridge_status.json.
  * Reconnects by itself when the adapter disconnects or stops answering.

Run:  .venv/bin/python ble_bridge.py          (./start_linux.sh does this for you)
Scan: .venv/bin/python ble_bridge.py --scan   (lists nearby BLE devices so you can find your adapter)
"""
import argparse, asyncio, json, os, sys, time, traceback

import bridge_config

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = os.path.join(HERE, "logs", "bridge_status.json")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def u16(x):
    return f"0000{x}-0000-1000-8000-00805f9b34fb"


# (service, notify characteristic, write characteristic) used by common ELM327 BLE adapters
KNOWN_CHANNELS = [
    (u16("fff0"), u16("fff1"), u16("fff2")),                       # most "OBDBLE" / generic Chinese clones
    (u16("ffe0"), u16("ffe1"), u16("ffe1")),                       # HM-10 style modules (one char both ways)
    (u16("18f0"), u16("2af0"), u16("2af1")),                       # Vgate iCar Pro BLE
    ("e7810a71-73ae-499d-8c15-faa9aef0c3f2", "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f",
     "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"),                      # vLinker / some Vgate models
    ("6e400001-b5a3-f393-e0a9-e50e24dcca9e", "6e400003-b5a3-f393-e0a9-e50e24dcca9e",
     "6e400002-b5a3-f393-e0a9-e50e24dcca9e"),                      # Nordic UART service
]
GENERIC_SERVICES = {u16("1800"), u16("1801"), u16("180a"), u16("180f")}


def choose_channel(services, conf):
    """services: iterable of objects with .uuid and .characteristics (each with .uuid and .properties).
    Returns (notify_uuid, write_uuid, write_with_response) or raises RuntimeError."""
    services = list(services)
    chars = {}
    for s in services:
        for c in s.characteristics:
            chars.setdefault(c.uuid.lower(), (s.uuid.lower(), c))

    def wants_response(c):
        return "write-without-response" not in c.properties

    if conf.get("ble_notify") and conf.get("ble_write"):
        n, w = conf["ble_notify"].lower(), conf["ble_write"].lower()
        if n in chars and w in chars:
            return n, w, wants_response(chars[w][1])
        raise RuntimeError(f"bridge.json BLE characteristics {n} / {w} not found on the adapter")

    for svc, n, w in KNOWN_CHANNELS:
        if conf.get("ble_service") and svc != conf["ble_service"].lower():
            continue
        if n in chars and w in chars and chars[n][0] == svc:
            nc, wc = chars[n][1], chars[w][1]
            if ({"notify", "indicate"} & set(nc.properties)) and ({"write", "write-without-response"} & set(wc.properties)):
                return n, w, wants_response(wc)

    # Unknown adapter: first non-standard service with one notify and one write characteristic.
    for s in services:
        if s.uuid.lower() in GENERIC_SERVICES:
            continue
        if conf.get("ble_service") and s.uuid.lower() != conf["ble_service"].lower():
            continue
        notify = [c for c in s.characteristics if {"notify", "indicate"} & set(c.properties)]
        write = [c for c in s.characteristics if {"write", "write-without-response"} & set(c.properties)]
        if notify and write:
            return notify[0].uuid.lower(), write[0].uuid.lower(), wants_response(write[0])
    raise RuntimeError("Adapter has no BLE notify + write characteristic pair; set ble_notify/ble_write in bridge.json")


class BleBridge:
    def __init__(self, conf, scan=None, client_factory=None):
        self.conf = conf
        self.scan = scan or self._bleak_scan
        self.client_factory = client_factory or self._bleak_client
        self.device = None
        self.ble = None
        self.notify_uuid = self.write_uuid = None
        self.write_response = False
        self.chunk = 20
        self.up = False
        self.probe_buf = None
        self.pending = False
        self.last_tx = self.last_rx = 0.0
        self.writer = None                 # current TCP client
        self.tx = asyncio.Queue()
        self.link_lost = asyncio.Event()
        self.fails = 0
        self.backoff = 1.0
        self.st = {
            "state": "starting", "kind": "ble", "device": None, "address": None,
            "link_generation": 0, "reconnects": 0, "stalls": 0, "client": None,
            "bytes_tx": 0, "bytes_rx": 0, "last_error": None, "since": None,
            "pid": os.getpid(), "tcp_port": conf["tcp_port"], "updated": time.time(),
        }
        os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
        self.write_status()

    # ---------- status ----------
    def write_status(self, **kw):
        self.st.update(kw)
        self.st["updated"] = time.time()
        tmp = STATUS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.st, f)
        os.replace(tmp, STATUS_FILE)

    # ---------- bleak glue (replaced in tests) ----------
    async def _bleak_scan(self, timeout=8.0):
        from bleak import BleakScanner
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
        return [(adv.local_name or d.name, d.address, d) for d, adv in found.values()]

    def _bleak_client(self, device, on_disconnect):
        from bleak import BleakClient
        return BleakClient(device, disconnected_callback=lambda _c: on_disconnect())

    # ---------- BLE link ----------
    def on_rx(self, _sender, data):
        data = bytes(data)
        self.last_rx = time.time()
        self.pending = False
        self.st["bytes_rx"] += len(data)
        if self.probe_buf is not None:
            self.probe_buf += data
            return
        w = self.writer
        if w is not None and not w.is_closing():
            w.write(data)

    def on_disconnect(self):
        if self.up:
            log("adapter disconnected")
        self.link_lost.set()

    async def write_ble(self, data):
        for i in range(0, len(data), self.chunk):
            await self.ble.write_gatt_char(self.write_uuid, data[i:i + self.chunk], response=self.write_response)
        if not self.pending:
            self.pending = True
            self.last_tx = time.time()
        self.st["bytes_tx"] += len(data)

    async def probe(self, data, timeout):
        self.probe_buf = bytearray()
        await self.write_ble(data)
        end = time.time() + timeout
        while time.time() < end and b">" not in self.probe_buf:
            await asyncio.sleep(0.02)
        out, self.probe_buf = bytes(self.probe_buf), None
        self.pending = False
        return out

    async def open_link(self):
        self.write_status(state="scanning" if self.device is None else "connecting")
        if self.device is None:
            found = await self.scan()
            self.device = bridge_config.pick(found, self.conf)
            if self.device is None:
                names = ", ".join(sorted({n for n, _a, _d in found if n})) or "none"
                raise RuntimeError(f"No BLE adapter named like {self.conf['name']!r} found (seen: {names}). "
                                   "Plug it in, switch the ignition on, and close any phone app using it.")
            name = next((n for n, _a, d in found if d is self.device), None)
            addr = next((a for _n, a, d in found if d is self.device), None)
            self.write_status(device=name, address=addr, state="connecting")
        self.link_lost.clear()
        self.ble = self.client_factory(self.device, self.on_disconnect)
        await asyncio.wait_for(self.ble.connect(), 20)
        self.notify_uuid, self.write_uuid, self.write_response = choose_channel(self.ble.services, self.conf)
        self.chunk = 20                 # always fits the smallest BLE packet; ELM327 commands are short anyway
        await self.ble.start_notify(self.notify_uuid, self.on_rx)
        await asyncio.sleep(0.3)

        # Self-test: wake the ELM, then make sure bytes really flow both ways.
        await self.probe(b"\r", 1.5)
        reply = await self.probe(b"ATI\r", 4.0)
        if b">" not in reply:
            reply = await self.probe(b"ATZ\r", 5.0)
        if b">" not in reply:
            raise RuntimeError("Connected over BLE but the adapter does not answer AT commands")
        ident = reply.replace(b"\r", b" ").replace(b"\n", b" ").replace(b">", b"").strip().decode(errors="replace")
        self.fails, self.backoff = 0, 1.0
        gen = self.st["link_generation"] + 1
        log(f"link up: {self.st.get('device')} {self.st.get('address')} notify {self.notify_uuid} "
            f"write {self.write_uuid} -> {ident!r} (generation {gen})")
        self.up = True
        self.write_status(state="up", link_generation=gen, since=time.time(), last_error=None, adapter=ident,
                          ble_notify=self.notify_uuid, ble_write=self.write_uuid,
                          reconnects=self.st["reconnects"] + (1 if gen > 1 else 0))

    async def close_link(self):
        self.up = False
        self.drop_client()
        ble, self.ble = self.ble, None
        if ble is not None:
            try:
                await asyncio.wait_for(ble.disconnect(), 5)
            except Exception:
                pass

    # ---------- tcp ----------
    def drop_client(self):
        w, self.writer = self.writer, None
        if w is not None:
            try:
                w.close()
            except Exception:
                pass
        self.st["client"] = None
        while not self.tx.empty():
            self.tx.get_nowait()

    async def on_client(self, reader, writer):
        old, self.writer = self.writer, writer
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        peer = writer.get_extra_info("peername")
        self.st["client"] = f"{peer[0]}:{peer[1]}" if peer else "?"
        log(f"client connected {peer}")
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                if self.up and self.writer is writer:
                    await self.tx.put(data)
        except (ConnectionError, OSError):
            pass
        if self.writer is writer:
            self.writer = None
            self.st["client"] = None
        log("client disconnected")

    # ---------- main loop ----------
    async def pump(self):
        """Forward TCP bytes to BLE and watch for a stuck adapter until the link drops."""
        while not self.link_lost.is_set():
            try:
                data = await asyncio.wait_for(self.tx.get(), 0.1)
                await self.write_ble(data)
            except asyncio.TimeoutError:
                pass
            if self.pending and time.time() - self.last_tx > self.conf["stall_seconds"]:
                log("adapter stopped answering; reconnecting BLE")
                self.write_status(stalls=self.st["stalls"] + 1, last_error="adapter stopped answering")
                self.pending = False
                return
        self.write_status(last_error="adapter disconnected")

    async def heartbeat(self):
        while True:
            self.write_status()
            await asyncio.sleep(1)

    async def run(self, once=False):
        beat = asyncio.create_task(self.heartbeat())
        server = await asyncio.start_server(self.on_client, "127.0.0.1", self.conf["tcp_port"])
        log(f"serving ELM327 on tcp://127.0.0.1:{self.conf['tcp_port']}")
        async with server:
            while True:
                try:
                    await self.open_link()
                    await self.pump()
                except Exception as e:
                    log(f"connect failed: {type(e).__name__}: {e}")
                    self.fails += 1
                    if self.fails % 3 == 0:
                        self.device = None          # rescan: the address may have changed or another device answered
                    self.write_status(state="down", last_error=f"{type(e).__name__}: {e}")
                    await self.close_link()
                    if once:
                        raise
                    await asyncio.sleep(self.backoff)
                    self.backoff = min(self.backoff * 2, 15.0)
                    continue
                self.write_status(state="down")
                await self.close_link()
                if once:
                    return
                await asyncio.sleep(1)


async def list_devices(seconds):
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    conf = bridge_config.load()
    rows = sorted(((adv.local_name or d.name or "", d.address, adv.rssi) for d, adv in found.values()),
                  key=lambda r: -(r[2] or -999))
    for name, addr, rssi in rows:
        mark = " <- looks like an OBD adapter" if bridge_config.name_score(name, conf["name"]) else ""
        print(f"{addr}  {rssi:>4} dBm  {name or '(no name)'}{mark}")
    if not rows:
        print("No BLE devices found. Is Bluetooth on? (bluetoothctl power on)")


def main():
    ap = argparse.ArgumentParser(description="ELM327 BLE -> TCP bridge")
    ap.add_argument("--scan", action="store_true", help="list nearby BLE devices and exit")
    ap.add_argument("--seconds", type=float, default=10, help="scan time for --scan")
    a = ap.parse_args()
    if a.scan:
        asyncio.run(list_devices(a.seconds))
        return
    conf = bridge_config.load()
    b = BleBridge(conf)
    try:
        asyncio.run(b.run())
    except KeyboardInterrupt:
        b.write_status(state="stopped")
    except Exception:
        traceback.print_exc()
        b.write_status(state="crashed", last_error=traceback.format_exc(limit=2))
        sys.exit(1)


if __name__ == "__main__":
    main()
