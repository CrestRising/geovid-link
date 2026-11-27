"""Scan for BLE devices and print everything advertised. Look for the Leica."""
import asyncio
from bleak import BleakScanner


async def main(seconds: float = 10.0):
    print(f"Scanning {seconds}s ... (wake the rangefinder / press its button)")
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    rows = sorted(found.values(), key=lambda t: -t[1].rssi)
    for dev, adv in rows:
        name = adv.local_name or dev.name or "?"
        mfr = {hex(k): v.hex() for k, v in adv.manufacturer_data.items()}
        print(f"{adv.rssi:4d} dBm  {dev.address}  {name!r}")
        if adv.service_uuids:
            print(f"           services: {adv.service_uuids}")
        if mfr:
            print(f"           mfr: {mfr}")
        if adv.service_data:
            print(f"           svcdata: { {k: v.hex() for k, v in adv.service_data.items()} }")


if __name__ == "__main__":
    import sys
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 10.0))
