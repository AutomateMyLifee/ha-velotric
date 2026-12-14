# Velotric BLE Pairing & Protocol Guide

## Overview
This document describes the complete BLE pairing process and communication protocol for Velotric e-bikes (Discover 2, Summit 1, etc.) to enable custom integrations (Home Assistant, ESPHome, etc.).

---

## QR Code Format

The bike displays a QR code containing:
```
VR01DP36B205DTV07FE280746##4C:E1:75:82:D9:DC##56dc0b97
```

| Field | Example | Description |
|-------|---------|-------------|
| **Serial** | `VR01DP36B205DTV07FE280746` | Unique device identifier |
| **MAC** | `4C:E1:75:82:D9:DC` | Bluetooth MAC address (may rotate) |
| **Binding Key** | `56dc0b97` | 4-byte hex key for pairing |

**Parsing:**
```python
serial, mac, bind_key_hex = qr.split("##")
bind_key = bytes.fromhex(bind_key_hex)  # b'V\xdc\x0b\x97'
```

---

## Pairing Process (corrected from BTSnoop analysis — see ble_frames.md)

### BLE link layer
- In the captured app session there is **no SMP pairing** and the Velotric link proceeds **unencrypted** (HCI Encryption Change on the bike connection returned status `0x06`, encryption enabled = 0; zero SMP packets in capture).
- No bonding/LTK is required to connect to the `18e6` service. The Home Assistant integration connects by MAC (via ESPHome BLE proxy) without any pairing step.
- The binding key's role in SMP passkey/OOB (as described in earlier drafts of this document) is **not supported by the capture** and should be treated as unproven. The binding key present in the QR code is currently **unused** by the integration and test script.

### App-level auth (0x10)
After connecting and enabling notifications, the app authenticates at the frame level:

```
App → Bike: CA 85 10 09 [9-byte payload] [checksum] 0C   (sent twice, different payloads)
Bike → App: CA 85 11 01 00 [checksum] 0C  (ACK, identical both times)
```

- Payload = 3 triples `[type 1–5][value BE u16]`; values look random/session-based. No simple CRC/hash/XOR relationship to serial, MAC, or binding key was found.
- **Open question:** whether the bike validates the payload content at all. Decisive test: `velotric_ble_test.py --auth-frame <hex>` with a mutated/random payload (valid XOR^0xB0 checksum — see ble_frames.md). If ACK + queries work, MAC-only setup works for any Tempo; if not, payload derivation from the binding key must be reversed from the app.
- The bike answers a `0x70/04` status query **before** auth in the capture, so some data flows pre-auth.
- The integration sends one generic captured `0x10` frame and treats a missing ACK as non-fatal.

Then config exchange:
```
App → Bike: CA 85 14 07 [config] [chk] 0C
App → Bike: CA 85 18 00 A8 [chk] 0C
App → Bike: CA 85 82 00 32 [chk] 0C
```

---

## GATT Structure

| UUID | Handle | Properties | Purpose |
|------|--------|------------|---------|
| `000018e6-...` | - | Service | Velotric proprietary |
| `000039f5-...` | 0x0016 | Write, WriteWoR | Commands (App→Bike) |
| `000039f6-...` | 0x0018 | Notify | Telemetry (Bike→App) |
| `00002902-...` | - | CCCD | Enable notifications |

**Standard services also present:**
- `0x180F` Battery Service (0x2A19)
- `0x180A` Device Info
- `0x1800` Generic Access
- `0xFE59` Unknown custom service

---

## Frame Protocol

All traffic on 0x39F5/0x39F6 uses framed protocol:

```
CA 85 <cmd> <seq> <payload> <checksum> 0C
```

| Byte | Description |
|------|-------------|
| `CA 85` | Frame header (constant) |
| `<cmd>` | Command byte |
| `<seq>` | Sequence number |
| `<payload>` | Variable length |
| `<checksum>` | 1-byte (algorithm TBD) |
| `0C` | Frame terminator |

### Key Commands

| Cmd | Direction | Purpose |
|-----|-----------|---------|
| `0x10` | App→Bike | Auth challenge |
| `0x11` | Bike→App | Auth ACK |
| `0x14` | App→Bike | Config |
| `0x18` | App→Bike | Keep-alive |
| `0x72` | App→Bike | Query selector (sub-cmd in payload[0]) |
| `0x73` | Bike→App | Telemetry response |
| `0x50` | App→Bike | Firmware query |
| `0x51` | Bike→App | Firmware versions |
| `0x7C`/`0x7D` | Bike→App | Heartbeat |

### Query Sub-commands (CMD 0x72)

| Sub-cmd | Description | Response (CMD 0x73) |
|---------|-------------|---------------------|
| `0x01` | Riding data | Speed, distance, etc. |
| `0x02` | **Battery main** | SOC%, cell voltages, pack voltage |
| `0x03` | Battery detail | Pack voltage (ASCII) |
| `0x04` | Charge status | Charging info |

---

## Battery Data Parsing (CMD 0x73, sub-cmd 0x02)

Response payload structure:
```
[0]=0x02, [1]=0xFF, [2:4]=?, [4:6]=?, [6:10]=?, [10]=SOC%, 
[11:14]=ASCII summary, [13:33]=10×cell_mV (big-endian), [33:]=0xFF...
```

```python
# Parse battery response
soc = payload[10]                    # 0-100%
cell_mv = []
for i in range(10):
    offset = 13 + i * 2
    mv = (payload[offset] << 8) | payload[offset + 1]  # Big-endian mV
    cell_mv.append(mv)
cell_v = [mv / 1000.0 for mv in cell_mv]
pack_v = sum(cell_mv) / 1000.0       # ~36-42V for 10S pack
```

**Example (57% SOC):**
- Cells: `[3815, 3816, 3817, 3814, 3815, 3814, 3817, 3818, 3815, 3819]` mV
- Pack: **38.15V** ✓ (matches 36V/10.14Ah spec at 57%)

---

## Firmware Query

```
App → Bike: CA 85 50 01 00 E1 0C
Bike → App: CA 85 51 72 [ASCII strings] 81 0C
```

Returns null-delimited strings:
- `SWDP-DT-R01-1-V037` (Display)
- `SWMC-LC-R01-1-V010` (Motor Controller)
- `SWBL-FM-R01-0-V006` (BMS)
- `SWBE-DT-C01-1-V010` (Bluetooth)
- `SWUI-DT-R01-1-V011` (UI)
- `SWFM-LZ-XXX-0-V173` (Firmware Manager)

---

## Quick Start for Integration

### 1. Test Script (Python/Bleak)
```bash
# With QR code (auto-extracts MAC + binding key)
python3 velotric_ble_test.py "VR01DP36B205DTV07FE280746##4C:E1:75:82:D9:DC##56dc0b97"

# Or just MAC (if already paired)
python3 velotric_ble_test.py 4C:E1:75:82:D9:DC
```

### 2. ESPHome Component
Create `esphome/components/velotric/velotric.h`:
```cpp
// Key frames (from capture)
static const uint8_t AUTH_CHALLENGE[] = {0xCA,0x85,0x10,0x09,0x05,0xD9,0x05,0x05,0x20,0x4E,0x05,0x00,0x9B,0x85,0x0C};
static const uint8_t QUERY_BATTERY[]  = {0xCA,0x85,0x72,0x01,0x02,0xC1,0x0C};
static const uint8_t CONFIG_1[] = {0xCA,0x85,0x14,0x07,0xF7,0x1A,0x0A,0x18,0x0B,0x38,0x32,0x5D,0x0C};
static const uint8_t CONFIG_2[] = {0xCA,0x85,0x18,0x00,0xA8,0x0C};
static const uint8_t CONFIG_3[] = {0xCA,0x85,0x82,0x00,0x32,0x0C};
```

In `on_connect`:
```cpp
// Enable notify
write_char(0x0014, {0x01,0x00});
// Auth sequence
write_char(0x0017, AUTH_CHALLENGE); delay(500);
write_char(0x0017, CONFIG_1); delay(500);
write_char(0x0017, CONFIG_2); delay(500);
write_char(0x0017, CONFIG_3); delay(1000);
// Periodic battery query
write_char(0x0017, QUERY_BATTERY);
```

Parse notification (handle 0x0018, CMD 0x73 sub-cmd 0x02):
```cpp
if (cmd == 0x73 && payload[0] == 0x02 && len >= 33) {
    uint8_t soc = payload[10];
    float pack_v = 0;
    for (int i=0; i<10; i++) {
        uint16_t mv = (payload[13+i*2] << 8) | payload[13+i*2+1];
        pack_v += mv / 1000.0f;
    }
    battery_soc_sensor->publish_state(soc);
    battery_voltage_sensor->publish_state(pack_v);
}
```

---

## Pairing for New Users

> Note (corrected): no SMP pairing/bonding was observed in the BTSnoop capture — the link is unencrypted and the integration connects by MAC without pairing (see "Pairing Process" above). The options below reflect earlier assumptions; Option A (app first) also works but is not required for the integration.

### Option A: Use Velotric App First (Easiest)
1. Install Velotric app
2. Scan bike QR code
3. Complete pairing in app
4. Then use custom integration (bonding already done)

### Option B: Custom Pairing (Advanced)
1. Parse QR for MAC + binding key
2. Connect via BLE
3. Initiate SMP pairing with passkey `571754` (from `56dc0b97`)
4. Complete bonding
5. Run auth sequence (0x10 challenge)

### Option C: ESPHome with Pairing Support
```yaml
ble_client:
  - mac_address: "4C:E1:75:82:D9:DC"
    id: velotric
    # Pairing handled by ESPHome Bluetooth stack
    on_connect:
      - lambda: |
          // Check if bonded, if not initiate pairing with passkey
          // Then run auth sequence
```

---

## Troubleshooting

| Issue | Solution |
|-------|----------|
| "Characteristic not found" | Use UUIDs not handles; handles vary |
| Disconnects after connect | Pairing required; bond first |
| Encryption errors | Delete bond, re-pair with app |
| MAC rotation | Always extract MAC from QR |
| No notifications | Write CCCD 0x2902 = 0x0001 |
| Checksum errors | Use pre-captured frames; algorithm is command-specific |

---

## Files in This Project

| File | Purpose |
|------|---------|
| `velotric_ble_test.py` | Working Python test (Bleak) |
| `velotric_esphome_reference.py` | ESPHome C++ template + frames |
| `PAIRING.md` | This guide |

---

## License
MIT - Free for personal/commercial use. Velotric® is a trademark of Velotric Bike.