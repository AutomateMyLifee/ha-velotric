# Velotric BLE OTA / Firmware Update — Research Notes (2026-12-27)

Sources: decompiled Android app (`captures/blutter_out/asm/`), live API probing,
S3 bucket listing. Firmware archive: `firmware/bin/` (25 binaries + `manifest.json` with sha256).

## 1. Firmware distribution

API base: `http://app.velotricbike.com:7002` (plain HTTP). Endpoints (all require
`Authorization: Bearer <token>`; live but 401 without it):

- `GET /v1/api/firmwares/latest` (params include `bindId`)
- `GET /v1/api/firmwares/links/latest?sn=<SN>` — download links
- `GET /v1/api/firmwares/upgrades` / `POST /v1/api/firmwares/upgrades` (params: `matchMqttServer`, `vcuBeV019`)
- `GET /v1/api/firmwares/firmwareUpdateHistory`
- `POST /v1/api/firmwares/pushUpgradeInfo`

Version metadata model (`latest_firmware_version_response_data.dart`): fields
`version`, `upgradeWay`, `containsBms`, `descEn/Es/Fr`, `id`, `remarks`.
`upgradeWay` + `containsBms` confirm the app itself expects per-component
variants and packages that bundle a BMS image.

**The binaries are on a public S3 bucket** (no auth): `velotric-oms.s3.amazonaws.com/vehicle/firmware/`.
Listable via `?list-type=2&prefix=vehicle/firmware/`. 25 .bin files (~5.9 MB
total), all dated 2023-06-14. Prefixes:

| Prefix | Component (guess) | Note |
|---|---|---|
| `SWT01-1-V*` | Display/UI **package** (container) | V00001 … V80000, 96 KB–594 KB |
| `SWMC-SZ-T01-1-V*` | Motor Controller (SZ = Shenzhen vendor) | 86,100 B, V048–V053 |
| `SWVC-BJ-T01-0-V*` / `VCU_FW_*` | VCU (BJ = Beijing vendor) | 267,520 B, V053/V056 |
| `SWBL-FM-T01-0-V*` | BMS ("Battery Logic", FM vendor?) | 96 KB, V020/V043 |
| `SWFG-WK-T01-0-V*` | "FG" — likely Firmware Manager/Gateway (WK vendor) | 57 KB, V043, "BOOT-V030" |

## 2. Container format ("BSJ FPK")

`SWT01-1-V*.bin` files are multi-part packages: header magic
`1D 42 53 4A` (`\x1D BSJ`) + `46 50 4B` ("FPK"), then package version string
(`SWT01-1-V80000`), then a sub-image table and embedded per-component images,
each starting with its own ASCII product header (e.g. `SWVC-BJ-T01-0-V056`).
The display/VBM redistributes sub-images over the internal bus (matches
`containsBms`). Padding `0xFF` at the tail; no signature trailer observed.
Inside the VCU sub-image there is a nested `BSJFPK` container (with `SWBL-TK`,
`SWMC`, `SWDP` entries) — chained/compound update path.
Interesting: display binaries contain strings like `cent_parse_url` —
evidence of an embedded JS engine in the display firmware.

Single-component files (SWMC/SWVC/SWBL/SWFG): ASCII name (e.g.
`SWMC-SZ-T01-1-V048`), second ASCII header (`HWMC-SZ-T01-1-V010BTSZMC000100`),
then payload; entropy ~6.9.

## 3. D2 BLE update protocol (our Tempo's generation)

From `bycicle_ble/d2/d2_ble.dart` + `d2_ble_controller.dart` +
`modules/d2/firmware_update/firmware_update_controller.dart`:

- `sendRequestUpdateFirmware` — CMD **0x52** → reply **0x53**
  (payload = file-size bytes + CRC8 of the whole file; reply carries status:
  OK / "update in progress" / "not enough storage" / busy)
- data chunks — CMD **0x54** (via `D2BleController.wirteData` → `sendCommandWord`), per-chunk ack
- finish — CMD **0x56** (`sendDataWrite`/`sendDataWriteFinish`), then bike
  says "please restart the display"
- Chunking: MTU 244, **package size 236** (`Uint8ListExtension.chunked(236)`);
  progress reported as 包编号/总包数 (package number / total packages)
- Integrity: **CRC-8 over the entire file** (`Crc8().convert(...)` from the
  `crclib` package, sent in the 0x52 request), per-frame checksum as usual,
  and per-chunk/bike-side CRC ("固件包 CRC 校验失败" = package CRC check failed)
- **No cryptographic signature verification found anywhere in the app's
  update path** (only email-verification endpoints match "verify"). Integrity
  appears to be CRC-only. The bike could still enforce more internally —
  unverified.

Older generation (P1/"mine" module, IoT-module bikes): version-check only in
the app; actual flashing is delegated to `AppUserModel.setFirmWareUpdate` /
native side — different mechanism, not BLE framing. Our Tempo uses the D2 path.

## 4. Feasibility

**Modifying binaries:** no signature in app code → plausibly possible if all
CRC fields (file CRC8 in the 0x52 request, any container-internal CRCs) are
fixed up. Untested end-to-end; the bike is the final arbiter.

**HA integration sending firmware:** mechanically possible — it's the same
CA85 framing we already speak. Biggest package = 594 KB ≈ 2,517 chunks of
236 B; with per-chunk acks over an ESPHome proxy expect several minutes.
Needs MTU ≥ 247. Risks: brick, app race (only one BLE connection), the bike
must be idle ("please stop recording rides"). Recommended path: standalone
laptop script (`bleak`, direct connection) first, integration service later.

*Binaries + sha256 manifest: `firmware/bin/manifest.json`*


---

# R01 (our bike) firmware + display analysis — 2026-12-28 follow-up

## Real R01 firmware location (newer than the T01-era `vehicle/firmware/`)

`prod/firmware/<date>/` in the same public bucket. Confirmed R01 set:

| File | Size | Notes |
|---|---|---|
| `SWDP-DT-R01-1-V040.bin` | 252,388 | **Display head unit**, newest (2026-11-27) |
| `SWUI-DT-R01-1-V011.bin` | 3,441,212 | **UI resource pack** (bitmaps/glyphs) |
| `SWMC-LC-R01-1-V013_20260730.bin` | 102,460 | Motor controller — **byte-exact the file the app pushed in our captured OTA** (CRC8 match) |
| `SWBL-FM-R01-0-V006-UP.bin` | 120,640 | BMS |
| + SWDP V027/V037, SWMC V009/V011/V012 | | older |

Bike component names from `0x51`: SWDP (Display), SWMC (Controller), SWBL (Battery),
SWBE (Bluetooth), SWUI (UI Display), SWFM (Firmware Manager).

## SWDP = raw ARM Cortex-M image → Ghidra-decompilable

- 60-byte ASCII header (`SWDP-DT-R01-1-V040,HWDP-DT-R01-1-V003,BTDTDP0M01V03V003…`),
  then vector table at file offset 60: SP=0x2000E938, reset=0x08008149 (Thumb).
  Load at flash base 0x08000000 (header at base, vectab at +0x3C).
- **Complete UI string table in plaintext ASCII** (≈0x113C0–0x16C00 & 0x3D000+):
  "Est. Updating Time", "Est. ChargingTime", "ADVANCED SETTINGS", "SCREEN BRIGHTNESS",
  "CLEAR TRIP DATA", "CRUISE CONTROL", "RIDE TUNING", "SENSORSWAP", "NFC CARD",
  "CONNECT TO APP", "VERSION INFO", "REAR LIGHT MODE", "HEART RATE CONNECT",
  "Display Mismatch / Display not recognized", help texts, `TTM:` BLE-module AT cmds,
  `SWFM-LZ-XXX-0-V%03d` firmware-manager string, build stamps 202509221521/202510131441.
- Editing text = same-length in-place byte patch (strings referenced by address).
- Header bytes 53–59: V027/V037 `00 00 00 03 xx xx 00`, V040 `00 5A 00 03 D9 C8 00`
  — function unknown (u24-BE near file size; V040 has extra 0x5A flag). If the
  bootloader verifies this field it must be understood before flashing patched files.

## SWUI = graphics resource pack

3.4 MB: 53-byte ASCII header + ~45 data regions (20 KB–900 KB) separated by 0xFF gaps;
repeating ~21–22 KB blocks look like glyph/font pages, 900 KB tail block like a bitmap
bank. No PNG/JPEG/BMP containers; likely raw indexed bitmaps. Editing graphics = needs
format RE; editing text doesn't touch this file.

## OTA frame format — CONFIRMED empirically from our own HCI capture

- Start: `CA 85 52 06 02 57 00 01 90 3C 1C 0C` — payload `[target_id=02(SWMC?)] [CRC8] [u32-BE size]`
  - **CRC8 = CRC-8 poly 0x07 (init 0, no reflect) over the whole file** — verified:
    computed 0x57 over the S3 `SWMC-LC-R01-1-V013` file = byte in captured frame.
- Data: `CA 85 54 <len> <file bytes>` — seq byte = payload length (238 B in capture,
  app code says 236); **first chunk = the file's own ASCII header**, then raw bytes.
  Bike acks each chunk with `0x55 00 00`.
- End/progress: `0x56`, `0x5b`; bike reboots.
- 435 chunks observed for the 102,460-byte controller file.
- Sender controls CRC8 + target version string + size → **no server-side or
  app-side signing at any point**. Unknown: receiver-side header checksum /
  monotonic version enforcement.

## Feasibility verdict

- **Text edits: feasible** once the update script exists; only sender-side CRC8 must
  be recomputed. Test path: patch one benign string (e.g. "ADVANCED SETTINGS" → same
  length), push, observe.
- **Display flash risk**: bootloader presumably separate (SWFG file carries BOOT in
  its name for the T01 family), so a failed app-image flash likely falls back to the
  bootloader's recovery/OTA — but unverified.
- `SWMC-LC-R01-1-V013` S3 file + capture = ground-truth reference pair for building
  and testing the update script offline.


## Target IDs (from app const map, blutter `pp+0x18210`) — 2026-12-28

`Map<int, String>(8)`: **1=DP** (Display), **2=MC** (Motor Controller),
**3=BL** (BMS), 4=PB, 5=LK (unknown — lock?), **6=BE** (Bluetooth),
**7=UI** (UI Display), **8=FM** (Firmware Manager).
Empirically confirmed: our captured 0x52 used id 2 = MC for the controller
update. The 0x51 version-string parser uses the same map to name components.

## Tools (gitignored `firmware/scripts/`)

- `firmware/scripts/velotric_fw_update.py` — full BLE OTA flasher: auth → `0x52 [id][CRC8][size BE32]`
  → wait 0x53 → `0x54 [chunk# BE16][236 B]` × N (wait 0x55 per chunk, 3 retries)
  → `0x56` → `0x5b`. Auto-derives target id from the file's `SWxx` header.
  `--dry-run` prints frames without BLE.
- `firmware/scripts/velotric_fw_patch.py` — same-length ASCII string patcher for the SWDP UI
  text (zero-pads shorter replacements, never touches the 60-byte image header),
  reports new CRC8.

**Validation against ground truth (offline):** regenerating the entire captured
session from the S3 `SWMC-LC-R01-1-V013` file yields byte-identical frames —
0x52 start, 434/434 full 0x54 chunks, 1/1 partial last chunk, 0x56 and 0x5b.
Checksum formula `0xB0 ^ cmd ^ seq ^ payload…` verified on every frame type.


## Model-code mapping + folder layout (2026-12-28)

File naming: `SW<component>-<vendor>-<MODEL>-<ver>`. The app contains no
marketing names (they come from the cloud API); codes identified from app
constants (bike_setting R01/C01 branches, `isThunderOne`/`ThunderOneBle`,
Discover refs in bledata.proto) plus our own bike:

| Code | Model | Confidence |
|---|---|---|
| **R01** | **Tempo** — our bike | confirmed: BLE advertises "Vel R01", 0x51 reports SWDP-DT-R01-* |
| T01 | Thunder 1 | very likely (app: ThunderOneBle, onTapThunder1; 2023 file era) |
| D02 | Discover 2 | likely (referenced in SWDP V040 strings + app connect guide) |
| C01 | unknown D2-gen model | app bike-setting branches |

`firmware/bin/tempo_r01/` — 9 files, **the only ones for our bike**:
SWDP display V027/V037/V040, SWUI resource pack V011, SWMC controller
V009–V013, SWBL BMS V006.
`firmware/bin/t01_thunder1/` — 26 files (old generation: standalone SW*-T01-*
images + SWT01-1-V* packages + VCU_FW_V053). **Do not flash these.**
`firmware/bin/manifest.json` — per-file sha256 with model grouping.
