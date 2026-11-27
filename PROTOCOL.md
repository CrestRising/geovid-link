# Leica Geovid Pro BLE protocol

Notes on the Bluetooth LE protocol spoken by the Leica Geovid Pro rangefinding
binoculars. Everything here was worked out from live captures and by reading the
official Leica Ballistics app, for interoperability purposes.

`geovid.py` implements everything below.

---

## Transport

| | |
|---|---|
| Radio | Bluetooth 5.0 Low Energy |
| Advertised name | `GPro<serial>` (e.g. `GPro123456`); after power-up sometimes `HG-<last 3 MAC bytes>` (e.g. `HG-A1B2C3`) |
| Data service | `49535343-fe7d-4ae5-8fa9-9fafd205e455` (Microchip transparent UART) |
| Host → device | characteristic `0000fff1-…` (write / write-without-response) |
| Device → host | characteristic `0000fff2-…` (notify) |
| Pairing / bonding | none |
| Connections | one central at a time; the device stops advertising while connected |

Notifications arrive in 20-byte chunks; reassemble them and split on `\r`.

On macOS, a Geovid that another app (e.g. Leica Ballistics) is already connected
to can be found with `retrieveConnectedPeripherals` on the GAP service `0x1800`
(the vendor service UUID returns nothing). Several apps can then share the link.

Bluetooth is enabled on the binoculars with: hold **menu** ≥ 3 s → **menu** ×2 (`bt`)
→ **main button** ×2 (`On`). `aOff` sets how long it stays awake (1/3/5 min).

---

## Session unlock

A freshly connected device is **locked**. It ignores every command and repeats
this HDLC-style frame roughly every 3 seconds:

```
7E | 00 00 | 06 00 | 5E 00 3A 41 2B 0D | 82 D7 | 7E
     type    len     payload ":A+\r"     CRC
```

- `type`, `len`: little-endian u16
- CRC: CRC-16/X-25 over type..payload, little-endian
- `0x7D` escaping for `0x7D`/`0x7E`

To unlock, send:

```
:DU,<code>,<ck>\r
```

where `code` is a 32-bit hash of the advertised name:

```python
def unlock_code(name):
    h = 0
    for c in name:                       # UTF-16 code units
        r = h - int(h / 34) * 34         # C-style signed remainder
        h = ((r * 11 + h + ord(c)) * 570 + h + 3990)   # wrapped to signed 32-bit at each step
    return abs(h * 3)                    # wrapped to signed 32-bit
```

`GPro123456` → `1436608522`. After this the device switches to the plain ASCII
protocol below.

The hash must be computed from the name the device is advertising **right now**.
The same unit may show up as `GPro<serial>` or as `HG-<mac>`, and a `:DU` computed
from the other name locks the session again.

---

## ASCII messages

```
:<TAG>,<field>,<field>,...,<CK>\r
```

`CK` is two upper-case hex digits: the XOR of every byte before `,CK`,
XORed with `0xA6`.

```
:MR             -> :MR,83\r
:LP,GET,BL,33   -> :LP,GET,BL,33,F4\r
```

(`:LG` status lines don't follow this rule. Treat their checksum as opaque.)

### Commands (host → device)

| Command | Meaning |
|---|---|
| `:DU,<code>` | Unlock session (see above) |
| `:MR` | **Measure range**: fires the laser, same as the range button |
| `:LP,GET,SN` | Serial number |
| `:LP,GET,FW` | Firmware version |
| `:LP,GET,HW` | Hardware version |
| `:LP,GET,BL` | Battery level (%) |
| `:LP,GET,MC` | Bluetooth MAC address |

Every `:LP,GET` is acknowledged with `:AK` followed by the answer.

### Measurement (device → host)

Each shot, whether from the button or from `:MR`, produces two lines about 1.2 s
after the trigger:

```
:LG,Target Range - 1222 cm / 13.3,FE
:SL,13.36,0,+0.00,+0.00,0.00,0,0,0,12.036,359.000,8D
```

**`:LG`**: exact range in centimetres, then in display units (truncated).
`0 cm` means no target. Treat this line as the authoritative range.

**`:SL`**

| Field | Example | Meaning |
|---|---|---|
| 0 | `13.36` | Range in display units. Can read `0.00` even on a hit in some device states, so use `:LG` |
| 1–7 | `0,+0.00,+0.00,0.00,0,0,0` | Ballistic solution (zero unless a ballistic profile is loaded) |
| 8 | `12.036` | Inclination, degrees (+ up). Valid even without a target |
| 9 | `359.000` | Azimuth / compass heading, degrees. Valid even without a target |
| 10 | `8D` | Checksum |

With a ballistic profile active, fields 1–7 are populated, e.g.
`:SL,312.00,1,-1.41,+0.27,0.40,1794,2149,1,3.000,2.000,84`.

### Other messages seen

| Message | Notes |
|---|---|
| `:AK` | Acknowledge |
| `:BS,1,16,2,5,300,120,12.997,71.600,0,90` | Device settings / state |
| `:GS,71.600,28.360,50.000,…` | Environment: temperature °F, pressure inHg, humidity %, … |
| `:GI,<32 hex>,2` | Device identifier |
| `:GK,<n>,<level>` | Current license key and level |
| `:SK,<n>,<level>` | Set license key (the official app fetches it from Leica's servers). Not required for ranging |
| `:VR,112,46` | Version info |
| `:LP,GET,BL,33` | Battery 33 % |

---

## Framed (binary) commands

The HDLC framing above is also used for firmware-update traffic. A few type-0
command ids from the app:

| id | Meaning |
|---|---|
| `0x0006` | Keep-alive |
| `0x1001` | Range (framed equivalent of `:MR`) |
| `0xA001` | **Starts a firmware update. Don't send this.** |

None of these are needed for normal use.

---

## Typical session

```
connect, subscribe to fff2
<- 7E … ":A+" … 7E               (locked beacon)
-> :DU,1436608522,xx\r           (unlock, code for "GPro123456")
<- :BS,… :GI,… :GK,… :VR,… :GS,…  (status burst)
-> :MR,83\r
<- :LG,Target Range - 1435 cm / 15.6,F2
<- :SL,15.69,0,+0.00,+0.00,0.00,0,0,0,10.856,81.000,BB
   (range button pressed on the binoculars)
<- :LG,…  :SL,…
```
