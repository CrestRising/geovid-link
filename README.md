# geovid-link

**Pull live range, inclination and compass heading off a Leica Geovid Pro, with no
Leica app in the loop.**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Bluetooth LE](https://img.shields.io/badge/Bluetooth-LE-0082FC?logo=bluetooth&logoColor=white)](PROTOCOL.md)
[![macOS](https://img.shields.io/badge/tested%20on-macOS-000000?logo=apple&logoColor=white)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

The Geovid Pro is a laser rangefinder with a compass and inclinometer built in, but
the only official way to get data out of it is a phone app. This project speaks its
Bluetooth protocol directly:

- Hit the range button on the binoculars and the shot lands on your screen.
- Or fire the laser from the computer: one keypress, a timer, or a line of Python.
- Every shot is logged to CSV and can be streamed as JSON over UDP into whatever
  you're building (camera control, mapping, data logging).

```
Leica Geovid live  |  press the range button, or ENTER here for a remote shot  |  q + ENTER to quit
22:07:58  connected to GPro123456 - ready
22:08:14  remote   12.74 m  (  13.9 yd)   incl   +8.6°   heading    12° NNE
22:08:20  button   14.35 m  (  15.7 yd)   incl  +10.9°   heading    81° E
22:08:25  button    --- no target ---      incl   -9.4°   heading    20° NNE
```

The full protocol write-up, including the session unlock and message formats, is in
[PROTOCOL.md](PROTOCOL.md).

---

## Install

```bash
git clone https://github.com/CrestRising/geovid-link.git
cd geovid-link
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

---

## Quick start

1. On the binoculars, turn Bluetooth on: hold **menu** for at least 3 s, press **menu** twice
   (`bt`), then press the **main button** twice (`On`).
2. Double-click **`Geovid.command`** (macOS), or run:

   ```bash
   .venv/bin/python geovid.py
   ```
3. Press the range button on the binoculars, or hit **ENTER** in the window.

| Key | Action |
|---|---|
| **ENTER** | Fire the rangefinder remotely |
| **q** then ENTER | Quit |
| **Ctrl-C** | Quit |

If the binoculars go to sleep, the app waits and reconnects when you wake them
(press the range button).

---

## Example commands

All commands are run from the project folder.

### Live view

```bash
# Live readable view (button presses + ENTER = remote range)
.venv/bin/python geovid.py

# Same thing, via the double-click launcher from Terminal
./Geovid.command
```

### Remote ranging from the computer

```bash
# Fire one range, print it as JSON, and exit
.venv/bin/python geovid.py --once

# Auto-range every 2 seconds
.venv/bin/python geovid.py --every 2

# Auto-range every half second (fast tracking)
.venv/bin/python geovid.py --every 0.5

# Launcher with options
./Geovid.command --every 1
```

### Machine-readable output

```bash
# JSON line per shot instead of the readable view
.venv/bin/python geovid.py --json

# Only the distance in meters (requires jq)
.venv/bin/python geovid.py --json | jq -r '.range_m // "miss"'

# Distance, inclination, heading as tab-separated columns
.venv/bin/python geovid.py --json | jq -r '[.range_m, .inclination_deg, .azimuth_deg] | @tsv'

# Single shot straight into a shell variable
DIST=$(.venv/bin/python geovid.py --once 2>/dev/null | jq -r .range_m); echo "Range: $DIST m"
```

### Stream to another program (UDP)

```bash
# Send each shot as JSON to port 9000 on this machine
.venv/bin/python geovid.py --udp 127.0.0.1:9000

# Send to another computer on the network, auto-ranging every second
.venv/bin/python geovid.py --udp 192.168.1.50:9000 --every 1

# In another terminal: watch what arrives
nc -ul 9000
```

### Logging

```bash
# Default: every shot is appended to shots.csv
.venv/bin/python geovid.py

# Log to a different file
.venv/bin/python geovid.py --log hunt_2026-11-27.csv

# Disable logging
.venv/bin/python geovid.py --log ''

# Look at the last 10 shots
tail -n 10 shots.csv

# Open the log in Numbers / Excel
open shots.csv
```

### Choosing a device (more than one Geovid)

```bash
# Which Geovids are in range? (wake them with the range button first)
.venv/bin/python geovid.py --list

# Always connect to this pair from now on (saved in geovid.json, by name + address)
.venv/bin/python geovid.py --use GPro123456

# ...or remember it by the address shown in --list
.venv/bin/python geovid.py --use 1A2B3C4D-0000-1111-2222-333344445555

# Use a different pair just this once
.venv/bin/python geovid.py --device GPro654321
.venv/bin/python geovid.py --device GPro654321 --once

# Go back to "connect to the first Geovid found"
.venv/bin/python geovid.py --forget
```

### Debugging

```bash
# Show every raw protocol line from the binoculars
.venv/bin/python geovid.py --raw

# Scan for all Bluetooth devices nearby
.venv/bin/python tools/scan.py

# Full GATT dump + raw traffic log for 60 s
.venv/bin/python tools/geovid_probe.py 60

# Same, but listen only (do not send anything)
.venv/bin/python tools/geovid_probe.py 60 --listen

# Help / all options
.venv/bin/python geovid.py --help
```

---

## Output format

### JSON (`--json`, `--once`, `--udp`)

```json
{
  "t": 1795752322.25,
  "range_m": 12.38,
  "range_display": 13.54,
  "inclination_deg": 4.602,
  "azimuth_deg": 359.0,
  "ballistic": ["0", "+0.00", "+0.00", "0.00", "0", "0", "0"],
  "raw": ":SL,13.54,0,+0.00,+0.00,0.00,0,0,0,4.602,359.000,BF"
}
```

| Field | Meaning |
|---|---|
| `t` | Unix timestamp of the shot |
| `range_m` | Distance in meters (exact, from the device's cm value). `null` = no target |
| `range_display` | Distance in the binoculars' display units (yards in the current setup) |
| `inclination_deg` | Angle up (+) / down (−) in degrees. Reported even on a miss; `null` if the device didn't send it |
| `azimuth_deg` | Compass heading in degrees (0 = N, 90 = E). Reported even on a miss; `null` if the device didn't send it |
| `ballistic` | Ballistic solution fields (all zero unless a ballistic profile is active) |
| `raw` | The raw `:SL` line from the device |

### CSV (`shots.csv`)

```
time,range_m,inclination_deg,azimuth_deg,source,raw
2026-11-26 22:08:14,12.74,8.614,12.0,remote,:SL,13.93,0,...
```

`source` is `button` (pressed on the binoculars) or `remote` (requested by the computer).

---

## Using it from Python

```python
import asyncio
from geovid import Geovid, discover

async def main():
    g = Geovid()
    await g.connect()                  # finds the binoculars, connects, unlocks

    m = await g.measure()              # fire remotely and wait for the result
    print(m.range_m, m.inclination_deg, m.azimuth_deg)

    async for m in g.measurements():   # every shot (button or remote)
        if m.valid:
            print(f"{m.range_m:.1f} m @ {m.azimuth_deg:.0f}°")

asyncio.run(main())
```

| API | Description |
|---|---|
| `Geovid(name="GPro123456")` / `Geovid(address=...)` | Pick a specific device (default: first Geovid found) |
| `await discover()` | List Geovids in range as `(name, address, rssi)` |
| `await g.connect()` | Find, connect, and unlock the binoculars |
| `await g.measure(timeout=5)` | Trigger a range and return the `Measurement` |
| `await g.trigger()` | Trigger a range without waiting (result arrives in `measurements()`) |
| `async for m in g.measurements()` | Stream of all shots |
| `await g.send(":LP,GET,BL")` | Send a raw command (checksum + CR added automatically) |
| `await g.disconnect()` | Disconnect |

---

## Pairing and multiple binoculars

**There is no Bluetooth pairing to manage.** The Geovid doesn't use OS-level pairing
or bonding. It never appears in macOS *System Settings → Bluetooth*, and there's
nothing to "forget" there. Each time the app connects:

1. It finds the binoculars by their Bluetooth name. Normally that's `GPro<serial>`
   (e.g. `GPro123456`), but right after they power up they can advertise as
   `HG-<last 6 hex digits of the MAC>` (e.g. `HG-A1B2C3`) for a while. Both are recognized.
2. It connects and sends an unlock code calculated from whatever name the binoculars
   are using at that moment (`:DU,<code>`). Nothing is stored on the Mac or the binoculars.

What that means in practice:

| Situation | What to do |
|---|---|
| **New / second pair of binoculars** | Nothing. Turn its `bt` on and run the app. The unlock code is worked out from the new name automatically. |
| **Two pairs on at the same time** | Pick one: `--device GPro654321` (once) or `--use GPro654321` (remember it). Without that, the app takes whichever it finds first. `--list` shows what's in range. |
| **Name keeps changing (`GPro…` / `HG-…`)** | Normal. `--use` remembers the device's Bluetooth address as well, so it's found under either name. You can also pass the address shown by `--list` to `--device` / `--use`. |
| **"Re-pair"** | Not needed. If it won't connect, turn `bt` off and on again on the binoculars and press the range button. |
| **"Delete" the current pair** | `--forget` clears the remembered device (deletes `geovid.json`). That's the only thing the app saves. |
| **Binoculars still connected to your phone** | The Geovid accepts **one** phone/computer at a time. Close the Leica app on the phone or turn the phone's Bluetooth off. |

> The unlock code comes from each unit's own name, so any Geovid Pro should work the
> same way. If yours connects but ignores remote shots, run with `--raw` and open an
> issue with the output.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Stuck on "searching" | Turn `bt` on and press the range button to wake them. Close the Leica app on your **phone**, because the binoculars accept only one phone/computer at a time. If you used `--use`, run `--list` to check, or `--forget`. The app prints a reminder every 30 s while it searches. |
| Only one program at a time | Don't run two copies of `geovid.py` against the same binoculars. Shots fired by both collide and come back slow or incomplete. |
| `error: GPro… not found` | Same as above. `--once` gives up after 60 s. The live view keeps waiting. |
| Disconnects after a few minutes | The binoculars sleep after the `aOff` time (1/3/5 min). The app reconnects automatically when you press the range button. |
| `--- no target ---` | Normal: the laser got no return (sky, too far, too close). Inclination and heading are still valid. |
| Range shows but incl/heading are `--` | The binoculars sometimes skip the angle data when they've been idle for a while. Pick them up, press the range button once to wake them fully, and shots come through complete again. |
| `connected, but no shot came back` | The binoculars are connected but dozing. Press the range button once and retry. |
| macOS asks for Bluetooth permission | Allow it for Terminal (System Settings → Privacy & Security → Bluetooth). |
| Linux / Windows | Untested, but the code only uses cross-platform `bleak` APIs; the "share a connection with the Leica app" trick is macOS-only. |
| Leica app is open on the Mac | That's fine. The script shares the connection with it. |

---

## Files

| File | Purpose |
|---|---|
| `Geovid.command` | Double-click launcher for the live view |
| `geovid.py` | Library + live app |
| `shots.csv` | Shot log (created automatically) |
| `geovid.json` | Remembered device (only exists after `--use`) |
| `PROTOCOL.md` | The Bluetooth protocol, documented |
| `tools/` | Low-level Bluetooth debug tools (`scan.py`, `explore.py`, `geovid_probe.py`) |

## Protocol in 30 seconds

Full details in [PROTOCOL.md](PROTOCOL.md).

- BLE service `49535343-fe7d-4ae5-8fa9-9fafd205e455`. Write to `fff1`, notifications on `fff2`.
- On connect the device is locked. Send `:DU,<code>`, where the code is a hash of the device name.
- `:MR` fires the laser. Each shot returns `:LG` (range in cm) and `:SL` (range, inclination, heading).
- Every command ends with `,<XOR checksum ^ 0xA6>\r`.
- Never send framed command id `0xA001`: it starts a firmware update.

---

## Disclaimer

Independent project, not affiliated with or endorsed by Leica Camera AG. "Leica" and
"Geovid" are trademarks of their respective owners. The protocol was documented for
interoperability with hardware you own. Use at your own risk.

## License

[MIT](LICENSE)
