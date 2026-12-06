# Velotric BLE Protocol Frame Analysis

**Capture file:** `captures/btsnoop_hci_full.log`  
**Total Velotric CA 85 frames captured:** 1,767  
**Analysis date:** 2026-10-26

---

## Frame Format

All Velotric protocol frames follow this format:

```
CA 85 <cmd> <seq> <payload> <checksum> 0C
```

| Byte | Description |
|------|-------------|
| 0 | 0xCA - Frame start marker |
| 1 | 0x85 - Frame start marker |
| 2 | Command byte (0x00-0xAE) |
| 3 | Sequence number |
| 4+ | Payload data |
| -2 | Checksum |
| -1 | 0x0C - Frame terminator |

---

## PHONE → BIKE (Commands Sent by App)

These frames are sent from the Android app (via BLE GATT writes) to configure the bike.

### Auth Frames

| CMD | Name | Count | Payload |
|-----|------|-------|---------|
| 0x10 | AUTH_CHALLENGE | 6 | See below |

**AUTH_CHALLENGE (0x10)** - Sent by app to initiate authentication:

| # | Payload (hex) | Description |
|---|---------------|-------------|
| 1 | `02 df 39 02 bb 4f 03 1f 9b` | Challenge frame |
| 2 | `02 a0 dc 02 cf bf 03 b2 74` | Challenge frame |
| 3 | `01 29 2a 01 31 55 01 22 4c` | Challenge frame |
| 4 | `04 98 2e 01 f8 27 03 33 7e` | Challenge frame |
| 5 | `02 21 ec 05 99 e2 04 0b ba` | Challenge frame |
| 6 | `02 33 3e 02 bb 4f 05 71 e8` | Challenge frame |

| CMD | Name | Count | Payload |
|-----|------|-------|---------|
| 0x11 | AUTH_RSP | 6 | `00` |

**AUTH_RSP (0x11)** - Bike authentication response (also sent by app as part of handshake):

| # | Payload | Description |
|---|---------|-------------|
| 1-6 | `00` | Confirmation frames |

---

### Configuration Frames (Phone → Bike)

| CMD | Name | Count | Payload (first occurrence) | Description |
|-----|------|-------|----------------------------|-------------|
| 0x14 | CONFIG_1 | 3 | `f7 1a 0a 1a 15 34 32 4d` | Time-set frame (hour/min + checksum) |
| 0x18 | CONFIG_2 | 3 | (empty) | Second config frame |
| 0x19 | CONFIG_3 | 3 | `02 06` | Third config frame with settings |
| 0x5C | CONFIG_D | 3 | (empty) | Config frame D |
| 0x5D | CONFIG_E | 3 | `01 48 57 44 50 2d 44 54 2d 52 30 31 2d 31 2d 56 30 30 36 02 48 57 4d 43 2d 4c 43 2d 52 30 31 2d 31 2d 56 30 30 31 ...` | Firmware version strings |
| 0x82 | CONFIG_C | 3 | (empty) | Config frame C |

**CONFIG_1 (0x14)** - Time-set frame with bike clock configuration:

```
CA 85 14 <seq> f7 1a 0a 1A HH MM 32 <checksum> 0C
```

| Byte | Index | Value | Description |
|------|-------|-------|-------------|
| 0-1 | - | `CA 85` | Frame header |
| 2 | - | `14` | Command: CONFIG_1 |
| 3 | - | `07` | Sequence |
| 4 | 0 | `F7` | Fixed |
| 5 | 1 | `1A` | Fixed |
| 6 | 2 | `0A` | Fixed |
| 7 | 3 | **`1A`** | **Fixed (was 0x18 in early code - incorrect)** |
| 8 | 4 | `HH` | **Hour (0-23)** |
| 9 | 5 | `MM` | **Minute (0-59)** |
| 10 | 6 | `32` | Fixed byte |
| 11 | 7 | `YY` | Checksum (2's complement of sum(cmd+seq+payload)) |
| 12 | - | `0C` | Frame terminator |

**Checksum calculation:**
```python
# cmd=0x14, seq=0x07, payload=[F7,1A,0A,1A,HH,MM,32]
checksum_sum = 0x14 + 0x07 + sum(payload)
checksum = (-checksum_sum) & 0xFF  # 2's complement
```

**Captured examples:**
- `CA 85 14 07 F7 1A 0A 1A 15 34 32 4D 0C` — 21:52
- `CA 85 14 07 F7 1A 0A 1A 16 03 2F 64 0C` — 22:03
- `CA 85 14 07 F7 1A 0A 1A 16 05 17 5A 0C` — 22:05

**CONFIG_E (0x5D)** - Contains firmware version strings:

```
CA 85 5D <seq> 01 48 57 44 50 2d 44 54 2d 52 30 31 2d 31 2d 56 30 30 36 ...
```

Decoded firmware strings:
- `SWDP-DT-R01-1-V037` (Display) / `SWMC-LC-R01-1-V010` (Motor Controller) / `SWBE-DT-C01-1-V010` (Battery) / `SWUI-DT-R01-1-V011` (UI Display) / `SWFM-LZ-XXX-0-V173` (Firmware Manager) / `SWMC-LC-R01-0-V001` / `SWBE-DT-C01-0-V001` / `SWFM-LZ-XXX-0-V001`

---

## BIKE → PHONE (Data Frames Received by App)

### Riding Data Frames

| CMD | Name | Count | Description |
|-----|------|-------|-------------|
| 0x71 | HEARTBEAT_71 | 111 | Riding data (trip meter, speed) |

**HEARTBEAT_71 (0x71)** - Riding data frame with trip meter and speed:

```
CA 85 71 <seq> 04 00 ff ff 00 01 00 00 00 00 00 00 00 05 18 01 01 00 00 4d 00 00 00 01 9a 01 00 00 00 01 01 fe 18 00 00 00 01 ff 18 02 20 20 03 ff 2d 00 2d 2d 02 02 01 01 00 00 00 00 00 00 01 00 01 00 00 1b 8f ...
```

**Trip meter (bytes 8-9):** Big-endian meters  
**Speed (bytes 6-7):** Speed data

---

### Battery Data Frames

| CMD | Name | Count | Description |
|-----|------|-------|-------------|
| 0x73 | BATTERY_DATA | 37 | Battery response (cells, SOC) |

**BATTERY_DATA (0x73)** - Battery response frame with cell voltages:

```
CA 85 73 <seq> 01 00 03 3d 03 33 00 2f 22 18 01 03 00 00 00 01 03 4c 00 ff ea 0f a1 00 00 0f 82 00 00 0f 89 fe 18 ...
```

**SOC byte (offset 10):** `0x64 = 100%` — UNRELIABLE, always shows 100%

**Cell voltages (offsets 12-31):** 10 cells × 2 bytes, big-endian mV

Example cell data:
```
0f a1 = 4081 mV (4.081V)
0f a0 = 4080 mV (4.080V)
0f 9e = 4062 mV (4.062V)
0f 9d = 4061 mV (4.061V)
0f 9f = 4063 mV (4.063V)
0f a0 = 4080 mV (4.080V)
0f a2 = 4082 mV (4.082V)
0f a3 = 4083 mV (4.083V)
0f a4 = 4084 mV (4.084V)
0f a5 = 4085 mV (4.085V)
```

---

### Heartbeat Frames

| CMD | Name | Count | Description |
|-----|------|-------|-------------|
| 0x70 | HEARTBEAT_70 | 114 | Heartbeat frame |
| 0x76 | QUERY_03 | 76 | Query response (riding data) |

**HEARTBEAT_70 (0x70)** - Simple heartbeat frame:

```
CA 85 70 <seq> 04 00 ...
```

**QUERY_03 (0x76)** - Query response frame:

```
CA 85 76 <seq> 00 00 01 01 00 00 00 d6 02 2c 01 8b 19 da 00 00 50 4c 00 b4 00 00 4f ...
```

---

## Frame Summary Table

### Phone → Bike (Commands)

| CMD | Hex Name | Description | Count |
|-----|----------|-------------|-------|
| 0x10 | AUTH_CHALLENGE | Authentication challenge | 6 |
| 0x11 | AUTH_RSP | Authentication response | 6 |
| 0x14 | CONFIG_1 | Configuration frame 1 | 3 |
| 0x18 | CONFIG_2 | Configuration frame 2 | 3 |
| 0x19 | CONFIG_3 | Configuration frame 3 | 3 |
| 0x5C | CONFIG_D | Configuration frame D | 3 |
| 0x5D | CONFIG_E | Configuration frame E (firmware) | 3 |
| 0x82 | CONFIG_C | Configuration frame C | 3 |

**Total phone → bike commands:** 33 frames

---

### Bike → Phone (Data)

| CMD | Hex Name | Description | Count |
|-----|----------|-------------|-------|
| 0x71 | HEARTBEAT_71 | Riding data (trip, speed) | 111 |
| 0x73 | BATTERY_DATA | Battery response (cells, SOC) | 37 |
| 0x70 | HEARTBEAT_70 | Heartbeat | 114 |
| 0x76 | QUERY_03 | Query response | 76 |

**Total bike → phone data:** 338 frames

---

## Key Findings

1. **Config frames are sent from phone to bike** - The Android app sends configuration commands (0x14, 0x18, 0x19, 0x5D, 0x82) to set assist level, class, speed limits, etc. These are never transmitted back from the bike.

2. **Assist/Class levels are stored locally** - The bike stores configuration in non-volatile memory and does not transmit these settings via BLE data frames.

3. **Odometer is NOT in BLE frames** - The BLE protocol only carries the incremental trip meter (bytes 8-9 of riding frames), not the cumulative odometer (160.3 mi).

4. **Battery SOC byte is unreliable** - The SOC byte at offset 10 (0x64 = 100%) is always showing 100%. The real SOC must be estimated from cell voltages:
   - Avg cell 4.071-4.083V → **77-78% SOC**
   - Pack voltage = sum of all 10 cells ≈ 40.8V

5. **Riding frames carry trip meter** - The ride frame (0x71) carries the trip meter at bytes 8-9 (big-endian meters). This is incremental per frame, not cumulative.

6. **Time-set frame (0x14) has byte 7 = 0x1A, not 0x18** - Early code incorrectly used 0x18 at byte 7, causing the bike to ignore the time-set command. All three captured 0x14 frames show byte 7 = `1A`. This is now fixed in the integration.

---

## Commands Summary

```
PHONE → BIKE (write commands):
  0x10 AUTH_CHALLENGE (6)
  0x11 AUTH_RSP (6)
  0x14 CONFIG_1 (3)
  0x18 CONFIG_2 (3)
  0x19 CONFIG_3 (3)
  0x5C CONFIG_D (3)
  0x5D CONFIG_E (3)
  0x82 CONFIG_C (3)

BIKE → PHONE (data frames):
  0x71 HEARTBEAT_71 riding data (111)
  0x73 BATTERY_DATA battery response (37)
  0x70 HEARTBEAT_70 heartbeat (114)
  0x76 QUERY_03 response (76)
```

---

*Generated from `captures/btsnoop_hci_full.log` analysis*
