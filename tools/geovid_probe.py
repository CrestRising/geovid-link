"""Low-level debug tool (predates the protocol work; geovid.py is the real client).
Finds the Geovid, dumps its GATT, subscribes to everything and logs raw traffic.
Range some targets while it runs.

Usage: python tools/geovid_probe.py [listen_seconds] [--listen]   (low-level debug tool)
"""
import asyncio
import sys
import time

from bleak import BleakAdapter, BleakClient, BleakScanner

SVC = "81480000-b0b7-4074-8a24-ae554e5cdbc4"
GAP = "00001800-0000-1000-8000-00805f9b34fb"
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
LISTEN = float(ARGS[0]) if ARGS else 90.0
NO_TX = "--listen" in sys.argv  # don't send queries (when sharing link with Leica app)
QUERIES = [":LP,GET,SN", ":LP,GET,FW", ":LP,GET,HW", ":LP,GET,BL", ":LP,GET,MC", ":GS"]


def fmt(b: bytes) -> str:
    asc = "".join(chr(c) if 32 <= c < 127 else "." for c in b)
    return f"{asc!r}  [{b.hex(' ')}]"


async def find(total: float = 300.0):
    """Alternate between checking system-connected peripherals (e.g. the Leica
    app holds the link) and scanning for advertisements, until found."""
    adapter = await BleakAdapter.get()
    deadline = time.time() + total
    print(f"Searching up to {total:.0f}s (press the rangefinder button / connect it in the Leica app) ...")
    while time.time() < deadline:
        # macOS only indexes connected peripherals by services it discovered; the
        # Geovid shows up under GAP (0x1800), so filter by name.
        conn = [d for d in await adapter.get_connected_devices([GAP])
                if (d.name or "").startswith("GPro")]
        if conn:
            print(f"Already-connected peripheral(s): {[(d.address, d.name) for d in conn]}")
            return conn[0]
        dev = await BleakScanner.find_device_by_filter(
            lambda d, a: SVC in [u.lower() for u in a.service_uuids], timeout=4)
        if dev:
            print("Found advertising device")
            return dev
    return None


async def main():
    dev = await find()
    if not dev:
        sys.exit("Geovid not found. Is bt=On, and the Leica app closed?")
    print(f"Connecting to {dev.address} {dev.name!r}")
    t0 = time.time()
    async with BleakClient(dev, timeout=30) as c:
        print(f"connected, mtu={c.mtu_size}")
        write_chars, notify_chars = [], []
        for s in c.services:
            print(f"[service] {s.uuid}")
            for ch in s.characteristics:
                print(f"   [char] {ch.uuid} h={ch.handle} {ch.properties}")
                if "read" in ch.properties:
                    try:
                        print(f"          = {fmt(bytes(await c.read_gatt_char(ch)))}")
                    except Exception as e:
                        print(f"          read err {e}")
                if s.uuid.lower() == SVC:
                    if {"write", "write-without-response"} & set(ch.properties):
                        write_chars.append(ch)
                if {"notify", "indicate"} & set(ch.properties):
                    notify_chars.append(ch)

        def mk(ch):
            def h(_, data):
                print(f"{time.time()-t0:7.2f}s RX {ch.uuid[:8]} {fmt(bytes(data))}", flush=True)
            return h

        for ch in notify_chars:
            try:
                await c.start_notify(ch, mk(ch))
                print(f"subscribed {ch.uuid}")
            except Exception as e:
                print(f"subscribe {ch.uuid} failed: {e}")

        if write_chars and not NO_TX:
            w = write_chars[0]
            resp = "write" in w.properties
            for q in QUERIES:
                pkt = (q + "\r\n").encode()
                print(f"{time.time()-t0:7.2f}s TX {w.uuid[:8]} {fmt(pkt)}", flush=True)
                try:
                    await c.write_gatt_char(w, pkt, response=resp)
                except Exception as e:
                    print(f"   write err {e}")
                await asyncio.sleep(1.0)

        print(f"\n>>> Listening {LISTEN:.0f}s -- RANGE SOME TARGETS NOW (note distance/angle/heading shown) <<<\n", flush=True)
        await asyncio.sleep(LISTEN)


asyncio.run(main())
