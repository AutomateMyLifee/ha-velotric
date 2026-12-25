# Velotric BLE Protocol Frame Analysis

**Capture file:** `captures/btsnoop_hci_full.log`
**Procedures log:** `captures/btsnoop_hci_full-precedures.md`
**Capture window (anchored from time-set frames):** 2026-10-26 21:41:59 → 22:06:54 local
**Connections in capture:** 3 (aclh=3 main session + settings, aclh=4 reconnect + controller OTA, aclh=5 reconnect after OTA reboot)
**Parsed CA 85 frames:** 1,766 (825 phone→bike writes, 941 bike→phone)

---

## Frame Format

```
CA 85 <cmd> <seq> <payload> <checksum> 0C
```

| Byte | Description |
|------|-------------|
| 0–1 | `CA 85` frame header |
| 2 | Command |
| 3 | **Payload length** (called "seq" in older notes — it is not a sequence number in bike→phone frames) |
| 4.. | Payload |
| -2 | Checksum |
| -1 | `0C` terminator |

**Checksum (verified on 1765/1766 captured frames):**

```python
checksum = XOR(cmd, seq, *payload) ^ 0xB0
```

The single exception is one riding frame at capture t=1178.8 s, believed to be a capture/splice artifact.

**Parsing rule:** total frame length = `seq + 6`. Validate terminator + checksum at that length before accepting a frame; payloads routinely contain `0x0C` bytes, so scanning for the first `0x0C` truncates frames. One ATT notification can contain several concatenated frames (e.g. `a6`+`a5` replies). Exception: `0x54` OTA data frames do not use seq-as-length.

**Matching requests to responses:** match by command (+ sub-command byte), not by seq. The app pipelines requests without waiting for each response.

In the tables below, *payload* = frame bytes after `<seq>` (so payload[0] is the sub-command byte for 0x70/0x71/0x72/0x73 frames), and *data* = payload excluding that sub-command byte.

---

## GATT Layout (from discovery in capture)

| Handles | Service / Characteristic | Notes |
|---------|--------------------------|-------|
| 0x0001–0x0005 | `1800` Generic Access | |
| 0x0006–0x0010 | `180a` Device Information | |
| 0x0011–0x0014 | `180f` Battery | decl 0x12 props `0x12`, value **0x0013** = `2a19`; app does not use it for SOC |
| 0x0015–0x001a | **`18e6` Velotric service** | decl 0x16 props `0x0c` (write + write-no-response), value **0x0017** = `39F5` (phone writes here); decl 0x18 props `0x10` (notify), value **0x0019** = `39F6` (bike notifications); CCCD **0x001a** |
| 0x001b–0x0023 | `8ec90001-f315-4f60-9fb8-838830daea50` | DFU-like service; discovered but **never read/written** in this capture (OTA uses 39F5) |

MTU: phone requests 247, bike responds **517**.

---

## Connection / Init Sequence (same on all 3 connections)

1. LE connection + MTU exchange.
2. GATT discovery (~2.3 s; many `Attribute Not Found` probes from the Android stack).
3. CCCD write `01 00` to 0x001a to enable notifications (the only true ATT Write Request; all CA 85 sends use the write characteristic).
4. (aclh=3 and aclh=4 only) Pre-auth status query `0x70 sub=04`; bike answers before auth. aclh=5 goes straight to auth.
5. **Auth:** phone sends `0x10` **twice** (4–22 ms apart, without waiting in between). Payloads are randomized per connection (9 bytes, TLV-ish, e.g. `02 df 39 02 bb 4f 03 1f 9b`). Bike acks each with `0x11`, payload `00`, ~8 ms later.
6. **~5 ms after the second ack: `0x14` time-set** (see below), then `0x18` (empty), then `0x82` (empty payload; the `32` byte is its checksum).
7. Bike replies: `0x19` payload `02 06 af` (to 0x18), `0x83` payload `5a 6c 6c 7e 7e 90 90 a2 a2 b4` (to 0x82).
8. Data queries, pipelined: `0x72/01`, `0x50`, `0x72/02`, `0x72/03`, `0x72/04`, `0x70/04`, `0x80`, `0x5c`.
9. Bike-initiated `0x7c` event ~1 s in → phone acks `0x7d`. `0x15` ACK for the time-set arrives **~1.02 s after the `0x14`** on every connection.

Correction to earlier notes: `0x19`, `0x5D` and `0x7C` are **bike→phone** frames. The app never sends them.

---

## Pairing / Auth — What a New User Needs

- **BLE link layer is unencrypted** in the BTSnoop capture: the Encryption Change event for the bike connection (handle 3, t=646.864) returned status `0x06` with encryption enabled = 0, and there are **zero SMP packets** in the whole capture. No bonding/LTK is needed to connect and use the `18e6` service — HA connects by MAC via ESPHome proxy without pairing. (Earlier claims of SMP passkey/OOB pairing with the binding key are not supported by this capture.)
- **QR binding key is currently unused** by the integration and test script: the config flow extracts the MAC from the QR (or accepts a MAC directly) and stores the QR string, but auth uses one hardcoded generic `0x10` frame captured from a single bike.
- **`0x10` payload structure:** 9 bytes = 3 triples `[type 1–5][value BE u16]`. The app sends two such frames per connection with different values; the bike ACKs each with `0x11` payload `00`. One value (`02 bb4f`) repeated across two connections; no CRC16/CRC32/XOR relationship to serial, MAC, or binding key was found for the sampled values. Type bytes at offsets 0/3/6 are always 1–5 (plaintext TLV), values look random/session-based.
- **`0x83` response** (to `0x82`) is byte-identical on every connection: `5a 6c 6c 7e 7e 90 90 a2 a2 b4` (arithmetic pattern, step `0x12` every two bytes — likely a static device-family signature; the integration ignores it).
- **Pre-auth data:** the bike answers a `0x70/04` status query before any `0x10` auth (2 of 3 connections in capture).
- **Validation is a shared codebook — SOLVED.** Hardware experiments (test script `--auth-frame`): mutated, random, and valid-type/junk-value frames all got `0x11` **payload `01`** (invalid), while app frames and a captured frame for the author's bike got payload `00` (valid); after an invalid ack the bike disconnects on the next config write. Decompiling the app with blutter (`libapp.so`, Dart 3.4.4) showed `D2Ble.auth()`: payload = 3 random triples `[dict# 1–5, index 0–254, D2Data.dictN[index]]` drawn from five static 255-entry tables (`dict1..dict5`, values 1–255); bike firmware carries identical tables and validates each triple. Tables extracted from the app binary and verified against all 7 known-valid payloads (integration `const.AUTH_DICTS`); one index per dict could not be extracted reliably and is excluded from generation (the app's `nextInt(255)` never picks index 255 either).
- **Consequence:** auth is NOT per-bike keyed — the same tables work for every D2-series Tempo, so **MAC-only setup works for anyone** and the QR binding key is not used. The integration and test script generate fresh codebook frames per connection (two frames, like the app) and log the ack verdict (00=valid).

---

## Time Set (0x14) — Fully Decoded

Sent on every connection, right after auth, using the phone's local date-time.

Payload (7 bytes): `F7 | day | month | year%100 | hour | minute | second`

Example — 2026-10-26 21:52:50:

```
CA 85 14 07 F7 1A 0A 1A 15 34 32 4D 0C
```

| Captured frame | Decoded |
|---|---|
| `…14 07 f7 1a 0a 1a 15 34 32 4d 0c` (t=651.293) | 2026-10-26 21:52:50 |
| `…14 07 f7 1a 0a 1a 16 03 2f 64 0c` (t=1307.802) | 2026-10-26 22:03:47 |
| `…14 07 f7 1a 0a 1a 16 05 17 5a 0c` (t=1403.809) | 2026-10-26 22:05:23 |

Verification: capture-relative deltas between frames (656.5 s, 752.5 s) match the encoded wall-clock deltas (657 s, 753 s) to <0.5 s, and each frame lands ~5 s (auth) after its connection start. All three checksums match `XOR ^ 0xB0`.

- Byte 0 (`F7`) is constant across all three frames; meaning unknown (not UTC offset — phone was UTC−7). It may be flags/weekday/marker; needs a capture on another date to test.
- Bike ACK is `0x15` payload `01`, ~1.02 s after the `0x14` on all three connections.
- Supersedes the earlier "HH MM + fixed 0x32 + fixed checksum" interpretation.

---

## Query / Response Map (phone → bike → phone)

| Query (payload) | Response | Cadence in capture | Notes |
|---|---|---|---|
| `0x72 01` | `0x73` sub 01 | 13× | Riding/trip data |
| `0x72 02` | `0x73` sub 02 | 8× | Battery main: cells, reported-SOC byte |
| `0x72 03` | `0x73` sub 03 | 8× | Battery detail |
| `0x72 04` | `0x73` sub 04 | 8× | Charge status |
| `0x70 02` | `0x71` sub 02 | 50×, every **13.0 s** | Short status/heartbeat (resp. seq 0x18) |
| `0x70 04` | `0x71` sub 04 | 64×, every **11.0 s** | Long status: real SOC, odometer, assist, class, limits (resp. seq 0x41) |
| `0x50 00` | `0x51` | 48× | Firmware version strings (SWDP/SWMC/SWBL/SWBE/SWUI/SWFM…) |
| `0x5c 00` | `0x5d` | 3× (init only) | HW firmware strings (incl. `SWBL-FM-…` battery component missing from 0x51 in some frames) |
| `0x80 00` | `0x81` | 32× | Ride-tuning table (below) |

Phone write census for full capture: `10`×6, `14`×3, `18`×3, `50`×48, `52`×1, `54`×435, `56`×1, `5b`×1, `5c`×3, `70/02`×50, `70/04`×64, `72/01`×13, `72/02`×8, `72/03`×8, `72/04`×8, `74`×2, `7d`×3, `80`×32, `82`×3, `a0`×24, `a3`×36, `a4`×23, `a7`×23, `ac`×27.

---

## Battery Frames (0x73)

**Sub 02 (battery main), 39-byte data** — decoded from app model `ReceiveWorkDataModel02` + validation on captured frames:

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0–1 | BE i16 | 主电电流 current (mA) | 0xFFEA = −22 mA trickle |
| 2–3 | BE u16 | 剩余容量 remaining capacity (mAh) | 7353 ≈ 72.5% of 10.14 Ah design |
| 4–5 | BE u16 | 最大允许放电电流 max discharge | 500 (units unconfirmed: 50.0 A or 500 W) |
| 6 | u8 | 预估剩余充电时长 charge time remaining (s) | 0 when not charging |
| 7–8 | u8 | (app: cycles / SOH) | 0, 0 — P1 tail is shifted vs app model, see note. v0.4.2 exposes d[7] as `battery_charge_cycles` (app model position); if stuck at 0 the real byte may be d[8] |
| 9 | u8 | **SOH (health %)** — this is the byte we used to call "reported SOC" | always 100 here |
| 10–12 | 3 bytes | battery temp as ASCII decimal, ×0.1 °C | user-confirmed Celsius (mislabelled °F before v0.4.2); e.g. `31 31 30` = "110" = 11.0 °C (pack sensor; consistent with the 71/04 battery-temp field being 0/unpopulated) |
| 13–32 | 10 × BE u16 | **cell voltages (mV)** | e.g. 0x0FA1 = 4001 mV; pack voltage = sum |
| 33–36 | 4 bytes | `FF FF FF FF` | reserved / unavailable |
| 37–38 | 2 bytes | 00 00 | unknown |

**The "reported-SOC byte is useless" mystery is solved:** payload[10] is **SOH (state of health, 100%)**, not SOC — that's why it never matched the displayed charge level. Real SOC is in `0x71` sub 04, data[18].

**D2-vs-P1 divergence:** the app's model_02 (0pb fields, posted to the cloud via `postElectricSystemData`) reads its tail fields one byte off from what P1 firmware actually sends (it expects cells at data[9+] and reads the cloud "cell" fields from overlapping byte windows). The P1 layout above is what the bike really sends — treat the app model's 0pb tail as unreliable for P1; the head fields (current/capacity/max-discharge/charge-time) match.

**Sub 03 (battery detail), 16-byte data** — fully decoded from app model `ReceiveWorkDataModel03`; all 16 bytes are single u8 fields and **P1 matches the app model exactly**:

| Offset | Field | Observed |
|---|---|---|
| 0 | 系统故障码 system fault code | 0; 4 at t=600 s |
| 1 | 系统告警码 system warning code | 0; 4 at t=600 s |
| 2 | **电机温度 motor temp (°F)** | 34 rest → 54 after riding |
| 3 | **控制器温度 controller temp (°F)** | 47 → 60 |
| 4 | 电池电芯1温度 battery cell-1 temp (°F) | 55–56 |
| 5 | 电池电芯2温度 battery cell-2 temp (°F) | 55 |
| 6 | 电池电芯3温度 battery cell-3 temp (°F) | 255 = N/A (sensor not populated) |
| 7 | 电池MOS温度 battery MOS temp (°F) | 56 |
| 8–14 | flags: 电池过压 overvolt, 电池低压 undervolt, 主电容量过低 main-capacity-low, 备电容量过低 backup-battery-low, 主电进水 water ingress, 车辆非法移动 illegal movement, 控制器低电电压保护 controller low-voltage protection | all 0 |
| 15 | (16th field, unlabeled in app) | constant 1 |

**Sub 04 (controller/battery status), 38-byte data** — app model `ReceiveWorkDataModel04` labels: controller work state, fingerprint state, fault code, warning code, wheel diameter, **wheel circumference (2170 mm — this is the constant "2170" we previously mis-read as max charge current!)**, pedal counter, pedal revolution counter, wheel RPM, controller 13 V / 15 V rail voltages, torque current, taillight current, 5 V peripheral current, throttle supply current, design capacity, FCC, RM (remaining capacity — 0x1CB9 = 7353 mAh at data[23..24], matching sub-02 data[2..3]). Confirmed: data[2..3] = fault/warning codes (04 04 at t=600, same values as sub-03). The earlier "charge state 04 04 / max charge current 2170 mA" interpretation is superseded.

The pre-blutter "charge frame layout" for sub 04 (charge state at 3–4, max charge current 2170 mA at 6–7, controller temp at 16) is superseded by the model_04 mapping above — "2170" was wheel circumference, and the `04 04` bytes are fault/warning codes. **Actual (taper) charge current remains not exposed** in any frame found; time-to-full must still be estimated from SOC% and current.

---

## Status Frame (0x71 sub 04) — 64-byte data

Response to `0x70 04`. Frame is 71 bytes total, seq always `0x41`. Offsets below are into *data* (payload excluding the sub-command byte):

| Offset | Meaning | Evidence |
|---|---|---|
| 0 (and 5, always equal) | Assist mode byte: 0=Off, 1=Eco, 3=Trail, 4=Sport, 5=Boost (2 unused; no Turbo mode) | Hardware-verified Dec 2026 (Sport/Boost corrected from an earlier capture-based guess) |
| 12 | Timeout setting, values ∈ {0,5,10,30,60} | 60 matches raw-log `auto-power-off:60min` default; exact semantics (auto-off vs backlight) unconfirmed |
| 11 | Sensor swap mode: 0=torque, 1=cadence | Flips with a0 `[0F,00,x]` writes in capture (data[25] mirrors); write via sendControlCmd item 0x0F |
| 14 | Sensing (auto) light: 1=on, 0=off | Follows a4 `[03,00,val]` writes (sendSettingCmd item 3) |
| 47 / 48 | Experience riding / throttle: 1=slow, 2=smooth, 3=turbo (best-guess mapping, unverified) | Values cycle 1–3 during capture session |
| 24 / 28 | Throttle sync torque / cadence flags (best-guess, unverified) | Flip together twice in capture |
| 37 / 39 / 40 / 43 | Speed limits km/h: class1 pedal / class2 throttle / class2 pedal / class3 pedal | Track a4 `[1A,class,...]` write values exactly; c2 roles swapped in v0.4.2 (X→d[39]=throttle, Y→d[40]=pedal, d[13] tracks Y) |
| 6 | Brightness level 0–5 | Equals the a3 page-05 value after every write (5→4→3→2→1→0 sequence in capture) |
| 13 (and 31, always equal) | Speed limit km/h | 24/32/45 track class (15/20/28 mph) and max-speed changes; for class 2 this is the Y=pedal limit |
| **18** | **Real battery %** | 77 at connect → 76 at 21:58:52 → 77 after charging; matches procedures log exactly |
| **20–23** | **Odometer, BE u32, units of 100 m** | Constant 410 (=41.0 km = 25.48 mi → displays 25.5 mi) in all 62 responses; procedures log start odometer 25.5 mi |
| 37, 39, 40, 43 | Additional limit-like fields (values in km/h range, change with class/limit writes) | Mapped in v0.4.2 — see corrected table above (c1 pedal / c2 throttle / c2 pedal / c3 pedal) |
| 47, 48, 59 | Small enums; **59 = class (1/2/3)** | Byte 59 follows `a4 21 00 <class>` writes: 1→2→3→1… |

App model `ReceiveCollectionGaugeDataModel04` confirms the label for each mapped byte and adds the unmapped ones: d[0]=assist, d[1–2]=续航里程 range (BE u16), d[3]=lock 锁车, d[4]=headlight 大灯, d[5]=ride mode 骑行模式, d[6]=brightness 背光亮度, d[7]=cruise 巡航, d[8]=walk 推行, d[9]=turn control 转向, d[10]=Turbo, d[11]=power-control mode 动力控制方式 (= sensor swap), d[12]=auto-off time, d[13]=speed-limit value, d[14]=light-sensor enable, d[15]=display unit, d[16]=password enable, d[17]=acceleration mode, **d[18]=电量百分比 battery %**, **d[19]=电池温度 battery temp — always 0 (unpopulated on P1)**, d[20–23]=总里程 odometer (BE u32 ×100 m). Bytes 24+ (one byte each, model reads to [39]+): throttle enable, sensor enable, rookie mode, turn-signal mode, torque-limit switch, cadence-limit switch, throttle limit, pedal limit, horn switch, hunting mode, front/rear light enable, limit levels 1–3 (limit + throttle + pedal each), custom limit/throttle/pedal, riding style, throttle sensitivity, NFC card 1–4 bind state, obligate, NFC-card enable, custom mode, HR zone, HR mode, current limit class.

Note the app polls this frame every 11 s, so several user taps can fall between snapshots — per-write attribution from this capture alone is smeared.

**0x71 sub 02 short status** (response to `0x70 02`, every 13 s, 23-byte data) — parsed by app model `ReceiveCollectionGaugeDataModel02`; fields (one byte each): lock state, headlight, ride mode, assist level, brightness, cruise, walk mode, turn control, Turbo, power-control mode, throttle, sensor, rookie mode, turn-signal mode. Empirically: data[2] and data[3] track the assist level (they mirror each other), data[4] tracks ride-mode changes, and data[11]/data[14] flip alongside the same flips seen in 71/04 (e.g. at t≈132 s). Full byte↔field order for P1 still to be pinned from a one-change-at-a-time capture.

---

## Riding Frame (0x73 sub 01) — FULLY DECODED (blutter model `ReceiveWorkDataModel01` + numeric validation)

Response to `0x72 01`, 32 data bytes (data = payload minus sub-cmd). Field list comes from the app's own model (`0pa1`–`0pa22`, Chinese labels in `toString`); offsets validated against captured frames (e.g. t=0.446: batt current −22 mA, batt voltage 40.01 V, speed limit 24 km/h, lights on).

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | u8 | 车速 speed (km/h) | |
| 1–2 | BE u16 | 力矩基准值 torque reference | ~829 at rest |
| 3–4 | BE u16 | 力矩实时值 torque realtime | ~819 at rest |
| 5 | u8 | 踩踏频率 cadence (rpm) | |
| 6 | u8 | **控制器温度 controller temp (°F)** | 47→60 across session; matches 73/03 data[3] |
| 7 | u8 | **电机温度 motor temp (°F)** | 34 at rest → 54 after riding; matches 73/03 data[2] |
| 8 | u8 | 限速 speed limit (km/h) | 24 = class 1 |
| 9 | u8 | 灯光 lights on/off | 1 = on |
| 10 | u8 | 动力输出方式 power output mode | 3 at rest |
| 11 | u8 | 助力档位 assist level | 0 = off |
| 12–13 | BE u16 | 骑行踩踏功率 pedal power (W) | 0 at rest |
| 14 | u8 | 系统功率源 power source | 1 = battery |
| 15–16 | BE u16 | 转把值 throttle (raw ADC) | ~844 baseline |
| 17 | u8 | 刹把值 brake (0/1) | |
| 18–19 | BE i16 | **电池总线电流 battery bus current (mA)** | 0xFFEA = −22 mA at trickle; matches 73/02 current |
| 20–21 | BE u16 | **电池总线电压 battery bus voltage (mV)** | 0x0FA1 = 40.01 V |
| 22–23 | BE i16 | 控制器总线电流 controller bus current (mA) | 0 at rest |
| 24–25 | BE u16 | 控制器总线电压 controller bus voltage (mV) | 39.70 V (slight sag vs battery) |
| 26–27 | BE u16 | 控制器输出功率 controller output power (W) | 0 at rest |
| 28–29 | BE u16 | 仪表总线电压 display bus voltage (mV) | 39.77 V |
| 30, 31 | u8 | 0pa21 / 0pa22 (unlabeled) | only present if len > 30 |

The earlier "trip distance at payload[8..9]" reading is superseded — that region is motor temp + speed limit. Trip/odometer totals are not in this frame (odometer total is in `0x71` sub 04).

---

## Ride Tuning (0x80 / 0x81 / 0xac / 0xad)

**Read:** `0x80` → `0x81` returns 5 entries × 6 bytes: `[id][max_torque%][assistance%][assisted_start][00][p3]`, ids 01–05 (id 02 is all zeros/unused). Verified against the decoded settings snapshot in `captures/velotric_raw_capture.log`:

- eco: `01 32 0f 02 00 50` (50% / 15% / start 2)
- trail: `03 46 28 02 00 2d` (70% / 40% / start 2)
- sport: `04 50 46 02 00 25` (80% / 70% / start 2)
- boost: `05 5f 5f 03 00 22` (95% / 95% / start 3)

`p3` meaning unknown (changes with tuning writes; possibly derived).

**Write:** `ac [id][max_torque%][assistance%][assisted_start]` → bike acks `ad` (empty payload). No page-open handshake for this protocol.

---

## Menu Settings Protocol (0xa0–0xa7)

Used for display/menu settings during 21:53–22:02 in this capture. Three-step handshake:

1. **Open page:** phone `a0 [page][00][item]` → bike replies `a2 [page][00][item]` (echo) + `a1 [page]` in one notification → phone `a3 [page][00][item]`. **Important:** `a3` carries a *value* for the page's primary setting — it is not a harmless confirm. Verified: `a3 [03,00,x]` sets assist byte x (21:55:10 → assist 5→0; 21:59:31 → 0→1; 22:01 burst → 1→0), and `a3 [05,00,5]` sets brightness to level 5 (hardware-verified side effect). Page-open preambles must therefore use `a0` only, or `a3` with the current value preserved.
   Pages seen: `03, 05, 0f, 13, 14, 17, 18`; items `00`–`05`.
2. **Write value:** phone `a4 [id][sub][value…]` → bike replies `a6` (exact echo) + `a5 [id]` in one notification.
3. **Confirm:** phone `a7` with the identical payload as the `a4`.

Mapped writes:

- **Class:** `a4 21 00 <01|02|03>` (page `(03,01)` opened first). Status byte 59 and limit bytes 13/31 follow (class 1→24 km/h, 2→32, 3→45).
- **Speed limits:** `1a`-prefixed a4 writes, e.g. `1a 02 20 1f`, `1a 03 ff 28`, `1a 01 ff 1a` — byte roles isolated (v0.4.2): `[1A, class, X, Y]` km/h — class2 X=throttle→status d[39], Y=pedal→d[40] (d[13] tracks Y; `1a 02 20 1f` gave d[39]=32, d[40]=31); class1/3 X=0xFF unused, Y=pedal→d[37]/d[43].
- **Sensor swap (current app, blutter-verified):** `sendControlCmd(item=0x0F, value)` = a0 frame `[0F, 00, value]` (BE16 via `decimalToUint8List` + `reversed()`; 1=cadence, 0=torque per capture correlation with status data[11]), expecting a2 reply; the app's receive handler auto-echoes the a2 payload back as a3 (`replyMsg`). Capture-era app used page-14 a0/a3 + a4 `[03 00 val]` (that a4 item 3 is actually the sensing light). Other sendControlCmd items: experience riding 0x17, experience throttle 0x18, throttle-sync torque 0x13, throttle-sync cadence 0x14 (values 1/2/3 = slow/smooth/turbo for experience, 0/1 off/on for sync). Speed limits via sendClassLimitSetting: a4 `[1A, class, X, Y]` — class2: X=throttle km/h, Y=pedal km/h (capture-verified swap, v0.4.2); class1/3: X=0xFF, Y=pedal km/h.
- **Write path (app code):** settings writes are a single a4 frame via `sendSettingCmdValues(item, values)` — **no page-open preamble**. `a0` also carries values (hardware-verified: `a0 [03,00,x]` sets assist instantly, `a0 [05,00,5]` sets brightness 5), so preambles silently change those settings. Receive handler auto-replies: a2→a3 echo, a6→a7 echo (`replyMsg`); a5 status 200 (0xC8) = success.
- **Brightness:** page 05 primary setting via `a3 [05,00,<level 0-5>]` (a0+a3 pair as captured); status data[6] reads back the level (0 = Auto).
- Other a4 ids seen: `01`, `03`, `21` (3-byte payloads, seq=03) and `1a` (4-byte payloads, seq=04) — `01` is the auto-off timeout (values track status data[12] exactly), `21` is class, `03` is sensor swap; remaining ids (brightness etc.) need a one-change-at-a-time capture.

Open questions: whether the bike requires the a0/a3 page-open before accepting a4, and `a5` status semantics (its payload is just the setting id).

---

## OTA Firmware Update (0x52 / 0x54 / 0x55 / 0x56 / 0x5b)

On aclh=4 from 22:03:43 (controller update V010→V013 per procedures log):

- `0x52` — start OTA (payload contains target version string `SWMC-LC-R01-1-V013` and size fields)
- `0x54` ×435 — data blocks (binary chunks; seq is a chunk counter here, **not** payload length)
- `0x55` — per-block ack, payload `00 00`
- `0x56`, `0x5b` — progress/end commands
- Bike then reboots; app reconnects (aclh=5) and repeats the normal init + time-set.

---

## Bike-Initiated Events

- `0x7c` (empty payload) sent by the bike ~1 s after init (and presumably on events) → phone acks `0x7d`.
- `0x74` sent by the phone twice at 22:01:18 (`01`) and 22:01:56 (`00`) near the end of the settings session; purpose unknown (possibly settings save/exit or a toggle). Bike response, if any, not yet identified.

---

## Corrections to Earlier Analysis

- **Checksum is `XOR ^ 0xB0`**, not 2's-complement sum.
- **Seq byte is payload length** in bike→phone frames (and most phone frames), not a sequence counter.
- **Time payload is a full date-time** `F7 DD MM YY HH MM SS`, not HH:MM + fixed bytes.
- **`0x19`, `0x5D`, `0x7C` are bike→phone.** `0x11` is the bike's auth ACK. The app sends `0x10` twice per connection.
- **Odometer IS transmitted** — in `0x71` sub 04 (BE u32 × 100 m), not in riding frames.
- **Assist mode, class and speed limits ARE transmitted** — in `0x71` sub 04 fields (see above), and writable via the `0xa0–0xa7` protocol.
- **Real SOC IS transmitted** — `0x71` sub 04 data[18]. The `0x73` sub 02 SOC byte (always 100 here) remains unreliable.

---

## Still Unknown

- Meaning of the `F7` prefix byte in the time frame (constant in this capture).
- `0x81` entry byte `p3`; `a5` status semantics; full `a4` setting-id/page map.
- 0x73 sub-02: units of the 500 "max discharge" field; meaning of bytes 7–8 and 37–38; what fault/warning code 4 at t=600 s means (appeared during charging).
- 0x73 sub-04: exact byte offsets for the wheel-RPM/13 V/15 V/torque-current/taillight/5 V/throttle-current/design-capacity/FCC fields (labels known from model_04; offsets not yet traced).
- 0x71 sub-02: exact byte↔field order for P1.
- `0x74` purpose; actual charge current (still not identified in any frame).
- Why the `0x15` time ACK is consistently delayed ~1.02 s.

## App-Code Reference (blutter decompile, app 4.5.6, Dart 3.4.4)

Decompiled output: `captures/blutter_out/asm/` (also `pp.txt`, `blutter_frida.js`). Key classes: `bycicle_ble/d2/models/receive_work_data_model_0{1..4}.dart` (73/01–04), `receive_collection_gauge_data_model_0{2,4}.dart` (71/02, 71/04), `receive_riding_data_model.dart` (0x76 live stream — real-time power/heart-rate model, not yet mapped), `d2_ble.dart` (all send* command builders), `uint8list_extension.dart` (`toInt` = big-endian hex-concat of a byte window, radix 16).

- The four work models' `toCodeMap`s are combined and POSTed to the cloud (`AccountRespository.postElectricSystemData`) — they are telemetry, not the app's display path for P1 (and model_02's tail offsets don't match P1 firmware — see D2-vs-P1 divergence note).
- The app queries 73/0N via `sendWorkDataCollection(N)` = `0x72 [N]` and strips the sub-command byte before the model's `fromData`.
- Auth codebook tables, `0x14` time format and command builders confirmed earlier are all visible in the decompile and match the working integration.

*Generated from `captures/btsnoop_hci_full.log` + `btsnoop_hci_full-precedures.md` + `velotric_raw_capture.log` analysis.*
