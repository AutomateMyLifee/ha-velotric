# Velotric E-Bike Home Assistant Integration [beta]

Custom Home Assistant integration for Velotric e-bikes over Bluetooth LE (works via ESPHome BLE proxy).

**Beta status:** Reverse-engineered from BLE packet captures; only tested on one Velotric Tempo unit.

---

## Features

**Battery**
- Battery level (real value from the bike)
- Pack voltage and individual cell voltages
- Charging state and estimated charge time remaining
- Controller, motor, and battery temperatures

**Riding**
- Speed, cadence, and pedal power
- Trip distance, calories burned, and CO2 saved (as shown on the bike display)
- Odometer
- Remaining range per assist level

**Diagnostics**
- System error and warning codes with plain-language messages
- Firmware versions (display, motor controller, BMS, Bluetooth, UI, firmware manager)

**Controls**
- Assist level (including Pulse mode), class, auto power off, brightness, and sensor swap mode
- Auto light switch
- Reset trip button

**Settings**
- Ride tuning per mode (max torque, assistance, assisted start) under Options → Bike settings

---

## Installation

### HACS (Recommended)

1. Open HACS → Integrations → ⋮ → Custom repositories
2. Add repository: `https://github.com/AutomateMyLifee/ha-velotric` (category: Integration)
3. Install "Velotric E-Bike", restart Home Assistant

### Manual

1. Copy `custom_components/velotric` to `config/custom_components/`
2. Restart Home Assistant

Requires Home Assistant 2024.6 or newer.

---

## Setup

1. Settings → Devices & Services → Add Integration → "Velotric"
2. Enter your bike's **QR code** (from the bike display) or **BLE MAC address**

Notes:
- Bike must be **on or charging** to connect
- Only one BLE connection at a time — the phone app blocks Home Assistant

## Options

Settings → Devices & Services → Velotric → Configure

- **Poll interval** — seconds between updates (default 60)

## Services

- `velotric.force_update` — fetch fresh data immediately
- `velotric.send_query` — send a specific query (battery, riding, charge, firmware)

## Related

- [velotric-firmware](https://github.com/AutomateMyLifee/velotric-firmware) — firmware research for the same bike: the BLE OTA protocol, stock firmware binaries, and display modding notes

## License

GPL v3
