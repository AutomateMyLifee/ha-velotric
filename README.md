# Velotric E-Bike BLE Home Assistant Integration [beta]

Custom Home Assistant integration for Velotric e-bikes via Bluetooth LE proxy (ESPHome BLE proxy).

**Beta status:** Fully reverse-engineered from BLE packet captures, but only tested on one Velotric Tempo unit. Heavy use of coding agent.

---

## Features

**Battery**
- Pack voltage & average cell voltage (diagnostic sensors)
- Individual cell voltages (Pack Voltage attributes)
- Real battery level from the bike (default; selectable as "Reported Battery Level")
- Battery level estimated from cell voltage curve
- Cell voltage delta (battery health)

**Status**
- BLE connected
- Charging active
- Charge time remaining (estimated from SOC + reported 2.17 A max, with taper)
- Controller temperature
- Charge current: bike reports 2.17 A max only; live current is not transmitted

**Riding**
- Odometer (from bike status frame)

**Controls**
- Class, Assist Level, and Auto Power Off dropdowns (Device → Configuration); values are read from the bike and written back on change

**Bike Settings**
- Ride tuning (max torque, assistance, assisted start per mode) under Options → Bike settings

**Firmware Versions**
- Display
- Motor Controller
- Battery
- Bluetooth
- UI Display
- Firmware Manager

**Voltage Curve Calibration**
- Preset curve for Velotric Tempo
- Custom JSON curve editor
- Calibrate at current SOC button

---

## Installation

### HACS (Recommended)

1. Open HACS → Integrations → ⋮ → Custom repositories
2. Add repository: `https://github.com/AutomateMyLifee/ha-velotric` (category: Integration)
3. Install "Velotric E-Bike", restart Home Assistant

### Manual

1. Copy `custom_components/velotric` to `config/custom_components/`
2. Restart Home Assistant

---

## Configuration

### Via UI

1. Settings → Devices & Services → Add Integration → "Velotric"
2. Enter your bike's **QR code** (from bike display) or **BLE MAC address**
3. QR code format: `SERIAL##MAC##KEY`

### Notes

- Bike must be **on/charging** to connect
- Only 1 BLE connection at a time (phone app blocks HA)
- No Velotric app pairing required: enter the QR code or MAC from the bike display; the integration connects directly (unencrypted BLE link, generic app-level auth frame)

## Configuration Options

Settings → Devices & Services → Velotric → Configure

**Basic**
- **Poll Interval**: Seconds between polls (default: 60)
- **Battery Data Source**: "Reported Battery Level" (bike's actual SOC from its status frame, default) or "Tempo Voltage Curve" (estimated)
- **Voltage Curve Preset**: Tempo Voltage Curve (default)

**Advanced Calibration**
- **Custom Charging Curve**: JSON voltage-SOC pairs
- **Custom Idle Curve**: JSON voltage-SOC pairs

**Calibrate at Current SOC**
1. Bike on and connected
2. Options → Calibrate at Current SOC
3. Enter SOC from bike display/app, select charging state
4. Curves auto-adjust

## Services

- `velotric.force_update` — force immediate data update
- `velotric.send_query` — send a specific query (battery, riding, charge, firmware)

## Translations

The configuration UI, services, and entity names are translated into the languages below. English is the source language and fallback for any missing string.

- English (`en`)
- German (`de`)
- French (`fr`)
- Dutch (`nl`)
- Simplified Chinese (`zh-Hans`)
- Italian (`it`)
- Spanish (`es`)
- Polish (`pl`)
- Brazilian Portuguese (`pt-BR`)
- Swedish (`sv`)
- Russian (`ru`)

Product terms shown on the bike display (Velotric, Tempo, and the Eco / Trail / Sport / Boost ride modes) are intentionally left in English.

## License

GPL v3
