"""Connect to the rangefinder, dump its GATT table, read everything readable,
then subscribe to every notify/indicate characteristic and log what arrives.

Usage: python tools/explore.py [NAME_PREFIX_OR_ADDRESS] [listen_seconds]   (generic GATT explorer)
"""
import asyncio
import sys
import time
from bleak import BleakClient, BleakScanner

TARGET = sys.argv[1] if len(sys.argv) > 1 else "GPro"  # name prefix or address
LISTEN = float(sys.argv[2]) if len(sys.argv) > 2 else 60.0


def fmt(b: bytes) -> str:
    asc = "".join(chr(c) if 32 <= c < 127 else "." for c in b)
    return f"{b.hex(' ')}  |{asc}|"


async def main():
    print(f"Looking for {TARGET} ...")
    dev = await BleakScanner.find_device_by_filter(
        lambda d, a: d.address == TARGET or (a.local_name or d.name or "").startswith(TARGET), timeout=20)
    if not dev:
        sys.exit("not found - wake the rangefinder and make sure the phone app is disconnected")
    async with BleakClient(dev, timeout=30) as c:
        print(f"Connected: {c.is_connected}  mtu={c.mtu_size}")
        notifiable = []
        for s in c.services:
            print(f"\n[service] {s.uuid}  {s.description}")
            for ch in s.characteristics:
                props = ",".join(ch.properties)
                line = f"  [char] {ch.uuid} h={ch.handle} ({props}) {ch.description}"
                if "read" in ch.properties:
                    try:
                        line += f"\n         = {fmt(await c.read_gatt_char(ch))}"
                    except Exception as e:
                        line += f"\n         read err: {e}"
                print(line)
                for d in ch.descriptors:
                    print(f"     [desc] {d.uuid} h={d.handle} {d.description}")
                if {"notify", "indicate"} & set(ch.properties):
                    notifiable.append(ch)

        t0 = time.time()

        def cb(ch):
            def _h(_, data: bytearray):
                print(f"{time.time()-t0:7.2f}s  {ch.uuid[:8]} h={ch.handle} len={len(data):3d}  {fmt(bytes(data))}", flush=True)
            return _h

        for ch in notifiable:
            try:
                await c.start_notify(ch, cb(ch))
                print(f"subscribed {ch.uuid}")
            except Exception as e:
                print(f"subscribe {ch.uuid} failed: {e}")
        print(f"\nListening {LISTEN}s -- TAKE SOME RANGE MEASUREMENTS NOW\n", flush=True)
        await asyncio.sleep(LISTEN)


asyncio.run(main())
