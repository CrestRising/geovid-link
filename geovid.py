"""Geovid Live - read a Leica Geovid Pro rangefinder over Bluetooth LE.

Streams distance, inclination and compass heading every time the range button
is pressed, and can fire the rangefinder remotely. No Leica app required.
Run `python geovid.py --help` for usage, or see README.md.

Protocol (details in NOTES.md):
  BLE service 49535343-fe7d-4ae5-8fa9-9fafd205e455; write fff1, notify fff2.
  After connecting send ':DU,<unlock_code(name)>' to unlock the session.
  ':MR' fires the rangefinder; each shot returns ':LG' (cm) and ':SL' lines.
  Commands are terminated by ',<XOR checksum ^ 0xA6>\\r'.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import socket
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import AsyncIterator, Callable, Optional

from bleak import BleakAdapter, BleakClient, BleakScanner

UART_SVC = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
TX_CHAR = "0000fff1-0000-1000-8000-00805f9b34fb"   # host -> device (write)
RX_CHAR = "0000fff2-0000-1000-8000-00805f9b34fb"   # device -> host (notify)
GAP_SVC = "00001800-0000-1000-8000-00805f9b34fb"   # how macOS indexes an already-connected Geovid
# Advertised names: "GPro<serial>" normally, "HG-<last 3 MAC bytes>" right after power-up.
NAME_PREFIXES = ("GPro", "HG-")
YD = 0.9144
CONFIG = Path(__file__).with_name("geovid.json")    # remembered device (see --use / --forget)
CSV_HEADER = ["time", "range_m", "inclination_deg", "azimuth_deg", "source", "raw"]


# --------------------------------------------------------------------------- protocol helpers

@dataclass
class Measurement:
    t: float                    # unix time of the shot
    range_m: Optional[float]    # metres; None = no target
    range_display: Optional[float]    # in the binoculars' display units (yards in this setup)
    inclination_deg: Optional[float]  # + up / - down; valid even on a miss (None if not reported)
    azimuth_deg: Optional[float]      # compass heading 0..360; valid even on a miss (None if not reported)
    ballistic: list             # ':SL' fields 1..7 (zero without a ballistic profile)
    raw: str                    # the raw ':SL' line

    @property
    def valid(self) -> bool:
        return self.range_m is not None


def parse_fields(line: str) -> tuple[str, list[str]]:
    """':SL,1,2,CK' -> ('SL', ['1', '2']); trailing 2-hex-digit checksum dropped."""
    parts = line.lstrip(":").split(",")
    tag, body = parts[0], parts[1:]
    if body and len(body[-1]) == 2 and all(c in "0123456789ABCDEF" for c in body[-1]):
        body = body[:-1]
    return tag, body


def _s32(x: int) -> int:
    x &= 0xFFFFFFFF
    return x - (1 << 32) if x & 0x80000000 else x


def unlock_code(name: str) -> int:
    """Session unlock code sent as ':DU,<code>' right after connecting.

    A hash of the device's BLE name ('GPro123456' -> 1436608522). Until it is
    sent the device only repeats a framed ':A+' beacon and ignores commands.
    Taken from Leica Ballistics (0x1001b56b0, called from 'UNLOCK DEVICE: ').
    """
    if not name:
        return 0
    h = 0
    for c in name.encode("utf-16-le")[::2]:
        r = _s32(h - int(h / 34) * 34)          # C-style signed h % 34
        h = _s32(_s32(_s32(r * 11 + _s32(h + c)) * 570 + h) + 0xF96)
    return abs(_s32(h * 3))


def with_checksum(cmd: str) -> bytes:
    """':MR' -> b':MR,83\\r'  (checksum = XOR of all bytes ^ 0xA6)."""
    x = 0
    for c in cmd.encode():
        x ^= c
    return f"{cmd},{x ^ 0xA6:02X}\r".encode()


def _is_geovid(name: Optional[str]) -> bool:
    return (name or "").startswith(NAME_PREFIXES)


# --------------------------------------------------------------------------- device

async def _connected_devices() -> list:
    """Devices already connected to this computer (e.g. held by the Leica app).
    macOS only; elsewhere we rely on advertising."""
    try:
        adapter = await BleakAdapter.get()
        return await adapter.get_connected_devices([GAP_SVC])
    except Exception:
        return []


async def discover(seconds: float = 6.0) -> list[tuple[str, str, Optional[int]]]:
    """List nearby Geovids as (name, address, rssi). Includes ones already
    connected to this Mac (they don't advertise while connected)."""
    found: dict[str, tuple[str, str, Optional[int]]] = {}      # keyed by address
    for d in await _connected_devices():
        if _is_geovid(d.name):
            found[d.address] = (d.name, d.address, None)
    for d, adv in (await BleakScanner.discover(timeout=seconds, return_adv=True)).values():
        name = adv.local_name or d.name
        if _is_geovid(name):
            found[d.address] = (name, d.address, adv.rssi)
    return sorted(found.values())


class Geovid:
    """One connection to a Geovid Pro.

        g = Geovid()
        await g.connect()                 # or Geovid("GPro123456") / Geovid(address=...)
        m = await g.measure()             # remote shot
        async for m in g.measurements():  # every shot (button or remote)
            ...
    """

    def __init__(self, name: Optional[str] = None, address: Optional[str] = None,
                 on_line: Optional[Callable[[str], None]] = None):
        self.want_name = name            # match this name ...
        self.want_address = address      # ... or this address; neither = first Geovid found
        self.name = ""
        self.on_line = on_line           # callback for every raw protocol line
        self.client: Optional[BleakClient] = None
        self.disconnected = asyncio.Event()
        self._buf = bytearray()
        self._queue: asyncio.Queue[Measurement] = asyncio.Queue()
        self._last_cm: Optional[int] = None
        self._last_disp: Optional[float] = None
        self._pending_lg: Optional[asyncio.TimerHandle] = None

    def _match(self, name: Optional[str], address: str) -> bool:
        if self.want_name or self.want_address:
            return ((self.want_address is not None and address.upper() == self.want_address.upper())
                    or (self.want_name is not None and name == self.want_name))
        return _is_geovid(name)

    async def find(self, timeout: float = 300.0):
        """Wait for the device: already connected to this Mac, or advertising.
        Returns (device, current_name)."""
        deadline = time.time() + timeout
        names: dict[str, str] = {}
        while time.time() < deadline:
            for d in await _connected_devices():
                if self._match(d.name, d.address):
                    return d, d.name

            def flt(d, a):
                name = a.local_name or d.name      # advertised name beats macOS' cached one
                if self._match(name, d.address):
                    names[d.address] = name
                    return True
                return False

            dev = await BleakScanner.find_device_by_filter(
                flt, timeout=min(4.0, max(0.5, deadline - time.time())))
            if dev:
                return dev, names.get(dev.address) or dev.name
        return None, None

    async def connect(self, timeout: float = 300.0):
        device, current_name = await self.find(timeout)
        if device is None:
            who = self.want_name or self.want_address or "Geovid"
            raise RuntimeError(f"{who} not found (bt On? press the range button to wake it)")
        loop = asyncio.get_running_loop()
        self.disconnected = asyncio.Event()
        self.client = BleakClient(
            device, timeout=30,
            disconnected_callback=lambda _: loop.call_soon_threadsafe(self.disconnected.set))
        await self.client.connect()
        await self.client.start_notify(RX_CHAR, self._on_notify)
        # The unlock code must be computed from the name the device is advertising
        # right now (a stale name re-locks it).
        self.name = current_name or ""
        await self.send(f":DU,{unlock_code(self.name)}")
        await asyncio.sleep(0.3)
        return device

    async def send(self, cmd: str):
        """Send an ASCII command such as ':MR'; checksum and CR are appended."""
        if not self.client:
            raise RuntimeError("not connected")
        await self.client.write_gatt_char(TX_CHAR, with_checksum(cmd), response=True)

    async def trigger(self):
        """Fire the rangefinder; the result arrives ~1.2 s later in measurements()."""
        await self.send(":MR")

    async def measure(self, timeout: float = 5.0) -> Measurement:
        """Fire the rangefinder and return the result."""
        while not self._queue.empty():
            self._queue.get_nowait()
        await self.trigger()
        return await asyncio.wait_for(self._queue.get(), timeout)

    async def measurements(self) -> AsyncIterator[Measurement]:
        while True:
            yield await self._queue.get()

    async def disconnect(self):
        if self.client:
            await self.client.disconnect()

    # ---- incoming data
    def _on_notify(self, _, data: bytearray):
        self._buf += data
        while b"\r" in self._buf:
            line, _, rest = self._buf.partition(b"\r")
            self._buf = bytearray(rest)
            i = line.find(b":")      # drop framing bytes of the locked-state ':A+' beacon
            if i < 0:
                continue
            text = line[i:].decode("ascii", "replace").strip()
            if text and text != ":A+":
                self._handle(text)

    def _handle(self, line: str):
        if self.on_line:
            self.on_line(line)
        tag, f = parse_fields(line)
        if tag == "LG" and f and "Target Range" in f[0]:      # 'Target Range - 1222 cm / 13.3'
            try:
                self._last_cm = int(f[0].split("-")[1].split("cm")[0])
                disp = float(f[0].split("/")[1])
            except (IndexError, ValueError):
                self._last_cm, disp = None, None
            self._last_disp = disp
            # ':SL' (with inclination/heading) normally follows within ~0.2 s. If it never
            # comes (seen when the binoculars are idle/low power), report the range alone.
            if self._pending_lg:
                self._pending_lg.cancel()
            self._pending_lg = asyncio.get_running_loop().call_later(
                1.5, self._lg_only, self._last_cm, disp, line)
        elif tag == "SL" and len(f) >= 10:
            if self._pending_lg:
                self._pending_lg.cancel()
                self._pending_lg = None
            try:
                rng, incl, az = float(f[0]), float(f[8]), float(f[9])
            except ValueError:
                return
            # ':LG' is authoritative for range; ':SL' field 0 reads 0.00 in some device states.
            if self._last_disp is not None:
                rng = self._last_disp
            if self._last_cm:
                range_m = self._last_cm / 100.0
            elif rng > 0:
                range_m = round(rng * YD, 2)                     # fallback; assumes yards
            else:
                range_m = None
            self._queue.put_nowait(Measurement(
                t=time.time(), range_m=range_m, range_display=rng,
                inclination_deg=incl, azimuth_deg=az % 360.0,
                ballistic=f[1:8], raw=line))
            self._last_cm = self._last_disp = None

    def _lg_only(self, cm: Optional[int], disp: Optional[float], line: str):
        self._pending_lg = None
        self._last_cm = self._last_disp = None
        self._queue.put_nowait(Measurement(
            t=time.time(), range_m=cm / 100.0 if cm else None, range_display=disp,
            inclination_deg=None, azimuth_deg=None, ballistic=[], raw=line))


# --------------------------------------------------------------------------- remembered device

def saved_device() -> dict:
    """{'name': ..., 'address': ...} of the remembered device, or {}."""
    try:
        d = json.loads(CONFIG.read_text())
        if "device" in d and "name" not in d:          # older format
            d["name"] = d["device"]
        return {k: d[k] for k in ("name", "address") if d.get(k)}
    except (OSError, ValueError):
        return {}


def save_device(dev: Optional[dict]):
    if dev:
        CONFIG.write_text(json.dumps(dev, indent=2) + "\n")
    elif CONFIG.exists():
        CONFIG.unlink()


def _looks_like_address(s: str) -> bool:
    return (len(s) == 17 and s.count(":") == 5) or (len(s) == 36 and s.count("-") == 4)


# --------------------------------------------------------------------------- CLI

COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
TTY = sys.stderr.isatty()


def info(msg: str):
    line = f"{time.strftime('%H:%M:%S')}  {msg}"
    print(f"\033[2m{line}\033[0m" if TTY else line, file=sys.stderr, flush=True)


def pretty(m: Measurement, source: str) -> str:
    t = time.strftime("%H:%M:%S", time.localtime(m.t))
    dist = (f"{m.range_m:7.2f} m  ({m.range_m / YD:6.1f} yd)" if m.valid
            else "   --- no target ---   ")
    incl = f"{m.inclination_deg:+6.1f}°" if m.inclination_deg is not None else "    -- "
    if m.azimuth_deg is not None:
        card = COMPASS[int((m.azimuth_deg + 11.25) // 22.5) % 16]
        head = f"{m.azimuth_deg:5.0f}° {card:<3}"
    else:
        head = "   --     "
    return f"{t}  {source:<6} {dist}   incl {incl}   heading {head}"


EXAMPLES = """\
examples:
  geovid.py                         live view (button presses; ENTER = remote shot)
  geovid.py --every 2               auto-range every 2 s
  geovid.py --once                  one remote shot as JSON, then exit
  geovid.py --json                  JSON line per shot
  geovid.py --udp 127.0.0.1:9000    also stream JSON over UDP
  geovid.py --log hunt.csv          log to another file (--log '' = off)

devices:
  geovid.py --list                  show Geovids in range
  geovid.py --use GPro123456        always connect to this one (name or address)
  geovid.py --device GPro654321     use another one just this time
  geovid.py --forget                connect to the first Geovid found again
"""


def parse_args():
    ap = argparse.ArgumentParser(
        prog="geovid.py", description="Live reader for the Leica Geovid Pro rangefinder.",
        epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    out = ap.add_argument_group("output")
    out.add_argument("--json", action="store_true", help="print JSON lines instead of the readable view")
    out.add_argument("--udp", metavar="HOST:PORT", help="also send each shot as JSON over UDP")
    out.add_argument("--log", metavar="FILE", default="shots.csv",
                     help="CSV shot log (default: shots.csv; '' disables)")
    out.add_argument("--raw", action="store_true", help="show raw protocol lines (debugging)")
    rng = ap.add_argument_group("ranging")
    rng.add_argument("--once", action="store_true", help="fire one remote shot, print JSON, exit")
    rng.add_argument("--every", type=float, metavar="SEC", help="fire a remote shot every SEC seconds")
    dev = ap.add_argument_group("device selection")
    dev.add_argument("--list", action="store_true", help="list Geovids in range and exit")
    dev.add_argument("--device", metavar="ID", help="connect to this device (name like GPro123456, or address) this time")
    dev.add_argument("--use", metavar="ID", help="remember this device (name or address) as the default and exit")
    dev.add_argument("--forget", action="store_true", help="forget the remembered device and exit")
    args = ap.parse_args()
    if args.every is not None and args.every <= 0:
        ap.error("--every must be > 0")
    if args.udp and ":" not in args.udp:
        ap.error("--udp needs HOST:PORT, e.g. 127.0.0.1:9000")
    return args


async def cmd_list():
    print("Scanning for Geovids (wake them with the range button)...", file=sys.stderr)
    devices = await discover()
    saved = saved_device()
    if not devices:
        print("none found")
        return
    for name, addr, rssi in devices:
        state = "connected to this Mac" if rssi is None else f"{rssi} dBm"
        mark = "  (default)" if addr == saved.get("address") or name == saved.get("name") else ""
        print(f"{name:<14} {state:<22} {addr}{mark}")


async def cmd_use(ident: str):
    """Remember a device. Resolve name <-> address with a scan so it's found even
    when its advertised name changes (GPro<serial> vs HG-<mac>)."""
    print("Looking for it (wake the binoculars with the range button)...", file=sys.stderr)
    for name, addr, _ in await discover():
        if ident in (name, addr) or ident.upper() == addr.upper():
            save_device({"name": name, "address": addr})
            print(f"default device set to {name} ({addr})")
            return
    key = "address" if _looks_like_address(ident) else "name"
    save_device({key: ident})
    print(f"default device set to {ident} (not in range right now; saved by {key})")


def target(args) -> dict:
    if args.device:
        return ({"address": args.device} if _looks_like_address(args.device)
                else {"name": args.device})
    return saved_device()


async def cmd_once(dev: dict):
    g = Geovid(**dev)
    await g.connect(timeout=60)
    try:
        m = await g.measure(timeout=8)
    except asyncio.TimeoutError:
        raise RuntimeError("connected, but no shot came back - are the binoculars awake? "
                           "Press the range button once and try again")
    finally:
        await g.disconnect()
    print(json.dumps(asdict(m)))


class ShotLog:
    def __init__(self, path: str):
        new = not os.path.exists(path) or os.path.getsize(path) == 0
        self.f = open(path, "a", newline="", buffering=1)
        self.w = csv.writer(self.f)
        if new:
            self.w.writerow(CSV_HEADER)

    def write(self, m: Measurement, source: str):
        self.w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(m.t)),
                         *("" if v is None else v for v in (m.range_m, m.inclination_deg, m.azimuth_deg)),
                         source, m.raw])


async def cmd_live(args, dev: dict):
    sock = dest = None
    if args.udp:
        host, port = args.udp.rsplit(":", 1)
        dest = (host, int(port))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    log = ShotLog(args.log) if args.log else None

    keys: asyncio.Queue[str] = asyncio.Queue()
    if sys.stdin and sys.stdin.isatty():
        asyncio.get_running_loop().add_reader(
            sys.stdin, lambda: keys.put_nowait(sys.stdin.readline().strip().lower()))

    print("Leica Geovid live  |  press the range button, or ENTER here for a remote shot"
          "  |  q + ENTER to quit", file=sys.stderr)
    if dev:
        info(f"device: {dev.get('name') or ''} {dev.get('address') or ''}".rstrip())
    last_remote = 0.0

    while True:
        g = Geovid(**dev, on_line=(lambda l: info(f"raw {l}")) if args.raw else None)
        info("searching for the binoculars...")
        waited = 0
        while True:
            try:
                await g.connect(timeout=30)
                break
            except RuntimeError:
                waited += 30
                info(f"still searching ({waited}s) - press the range button to wake them; "
                     "check bt is On and the Leica app on your phone isn't connected")
            except Exception as e:
                info(f"connect failed: {e} - retrying")
                await asyncio.sleep(2)
        info(f"connected to {g.name} - ready")

        async def remote():
            nonlocal last_remote
            last_remote = time.time()
            await g.trigger()

        async def ticker():
            while True:
                await remote()
                await asyncio.sleep(args.every)

        async def keyloop():
            while True:
                if await keys.get() in ("q", "quit", "exit"):
                    raise KeyboardInterrupt
                await remote()

        async def shots():
            async for m in g.measurements():
                src = "remote" if time.time() - last_remote < 3.0 else "button"
                d = json.dumps(asdict(m))
                print(d if args.json else pretty(m, src), flush=True)
                if sock:
                    sock.sendto(d.encode(), dest)
                if log:
                    log.write(m, src)

        tasks = [asyncio.create_task(shots()), asyncio.create_task(keyloop())]
        if args.every:
            tasks.append(asyncio.create_task(ticker()))
        waiter = asyncio.create_task(g.disconnected.wait())
        done, _ = await asyncio.wait(tasks + [waiter], return_when=asyncio.FIRST_COMPLETED)
        for t in tasks + [waiter]:
            t.cancel()
        for t in done:
            if t is not waiter and not t.cancelled() and t.exception():
                await g.disconnect()
                raise t.exception()
        info("binoculars disconnected (asleep?) - reconnecting when they wake")
        await asyncio.sleep(1)


async def main():
    args = parse_args()
    if args.use:
        return await cmd_use(args.use)
    if args.forget:
        save_device(None)
        print("default device forgotten - will connect to the first Geovid found")
        return
    if args.list:
        return await cmd_list()
    dev = target(args)
    if args.once:
        return await cmd_once(dev)
    await cmd_live(args, dev)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nbye", file=sys.stderr)
    except RuntimeError as e:
        sys.exit(f"error: {e}")
