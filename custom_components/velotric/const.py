"""Constants for Velotric E-Bike integration."""

from datetime import datetime, timedelta
import json
import random

DOMAIN = "velotric"

# Configuration
CONF_MAC = "mac"
CONF_QR_CODE = "qr_code"
CONF_POLL_INTERVAL = "poll_interval"
CONF_VOLTAGE_SCALING = "voltage_scaling"
CONF_CHARGING_CURVE = "charging_curve"
CONF_IDLE_CURVE = "idle_curve"
CONF_CURVE_PRESET = "curve_preset"
CONF_OFFLINE_TIMEOUT = "offline_timeout"
CONF_BATTERY_DATA_SOURCE = "battery_data_source"
CONF_CHARGE_CURRENT_A = "charge_current_a"
CONF_SET_TIME = "set_time"
CONF_LOG_RAW_FRAMES = "log_raw_frames"

# Defaults
DEFAULT_POLL_INTERVAL = 60  # 1 minute
DEFAULT_VOLTAGE_SCALING = 1.0
DEFAULT_CURVE_PRESET = "velotric_default"
DEFAULT_OFFLINE_TIMEOUT = 300  # 5 minutes
DEFAULT_BATTERY_DATA_SOURCE = "reported"
DEFAULT_CHARGE_CURRENT_A = 2.17  # bike-reported max (2170 mA); overwritten from frame on setup/first poll
DEFAULT_SET_TIME = True  # Set bike time from HA on connection (verified)
DEFAULT_LOG_RAW_FRAMES = False  # Log raw BLE frames (TX/RX) at WARNING level

# Charge-time model — recalibrated 2026-12-23 to the top-end capture
# (captures/charge_curve_2.csv, 87%->100%, 63.2 min); R_cc from the cold
# 2026-12-19 session (charge_curve_1.csv). Rate-based model: constant rate
# below taper start, exponential CV taper above it:
#   rate(s) = rate_cc * exp(-K * (s - S0))   for s > S0
# curve_2 (warm pack) holds ~CC rate to ~91% then tapers sharply; the cold
# session tapered from ~80%. One (S0, K) cannot fit both — this favours
# curve_2, so a cold pack charges a little faster than predicted.
# See captures/charge_time_calibration.md.
CHARGE_MODEL_CC_RATE_PER_H = 20.36  # measured CC rate at calibration current (% SOC/h)
CHARGE_MODEL_TAPER_START_SOC = 91.5  # fitted taper onset (% SOC)
CHARGE_MODEL_TAPER_K = 0.15  # exponential taper decay constant (1/% SOC)
CHARGE_MODEL_CALIBRATION_CURRENT_A = 2.17  # charger current at calibration time
SERVICE_UUID = "000018e6-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "000039f5-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "000039f6-0000-1000-8000-00805f9b34fb"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

# Frame protocol
FRAME_HEADER = bytes([0xCA, 0x85])
FRAME_TERMINATOR = 0x0C

# Commands
CMD_AUTH_CHALLENGE = 0x10
CMD_AUTH_ACK = 0x11
CMD_CONFIG_1 = 0x14
CMD_CONFIG_2 = 0x18
CMD_CONFIG_3 = 0x82
CMD_QUERY = 0x72
CMD_RESPONSE = 0x73
CMD_FIRMWARE = 0x50
CMD_FIRMWARE_RESP = 0x51
CMD_CHARGE_STATUS = 0x04
CMD_HEARTBEAT_1 = 0x7C
CMD_HEARTBEAT_2 = 0x7D
CMD_STATUS = 0x70
CMD_STATUS_RESP = 0x71
# Riding-dashboard stream (verified on hardware 2026-12-27): 74 01 starts a
# push of 55-byte 0x76 frames ~2x/s (trip km, calories, battery %, speeds);
# 74 00 stops it. 0x75 is the start/stop ack.
CMD_RIDING_STREAM = 0x74
CMD_RIDING_STREAM_ACK = 0x75
CMD_RIDING_STREAM_DATA = 0x76
CMD_RIDE_TUNING = 0x80
CMD_RIDE_TUNING_RESP = 0x81
CMD_SETTING_PAGE_OPEN = 0xA0
CMD_SETTING_ASSIST = 0xA3
CMD_SETTING_WRITE = 0xA4
CMD_SETTING_WRITE_ACK = 0xA6
CMD_SETTING_CONFIRM = 0xA7
CMD_RIDE_TUNING_WRITE = 0xAC
CMD_RIDE_TUNING_ACK = 0xAD

# Assist modes in dropdown order (Off first). Status-frame byte (data[0])
# -> mode mapping verified on hardware: 0=Off, 1=Eco, 3=Trail, 4=Sport,
# 5=Sport. Byte 2 is unused (this bike has no Turbo mode).
ASSIST_MODE_LABELS = ["Off", "Eco", "Trail", "Sport", "Boost"]
ASSIST_MODE_BYTES = {"Off": 0, "Eco": 1, "Trail": 3, "Sport": 4, "Boost": 5}
ASSIST_LABEL_BY_BYTE = {byte: label for label, byte in ASSIST_MODE_BYTES.items()}

# Ride tuning entry ids by mode name (from 0x81 table)
RIDE_TUNING_MODES = {"eco": 1, "trail": 3, "sport": 4, "boost": 5}

# Menu-setting item ids for the a4/a6/a7 handshake ([item, sub, value]).
# 0x01/0x03/0x1A/0x21 are capture-verified; 0x20 (Pulse Mode) is from
# Android app disassembly: D2BleCommander.sendSettingCommand(item 0x20)
# in the pulseModeEnable setter — the same call shape the class setter
# uses for item 0x21. No status-frame readback byte is identified for
# Pulse yet, so its state is optimistic (last written value).
SETTING_ITEM_PULSE_MODE = 0x20

# Official Velotric error codes (Zendesk article 20284387185947,
# "Troubleshooting Error Codes"; includes the Tempo). Keyed by the raw
# fault/warning byte in hex (0x30 -> "E30"). 0xAF shows as "0XAF" on the
# display. "EAR" in the source article is a mangled code label mapped
# here under "AE" (definition text is unambiguous).
ERROR_CODE_MESSAGES = {
    0x02: "Display Communication Failure",
    0x03: "Display Communication Failure with Battery",
    0x04: "Display and Motor Controller Communication Failure",
    0x10: "Photosensitive Sensor Abnormality",
    0x11: "Abnormal 5V Voltage (Display)",
    0x12: "Excessive Power Supply to Front Light",
    0x13: "Front Light Power Supply Too Low",
    0x14: "Open Circuit in Front Light",
    0x16: "Overcurrent in Front Light",
    0x17: "Short Circuit in Front Light",
    0x18: "Display Bluetooth Malfunction",
    0x20: "Excessive Power Supply to Display",
    0x21: "Low Power Supply to Display",
    0x30: "Current Sensor Malfunction",
    0x31: "MOS Drive Voltage Too High",
    0x32: "MOS Drive Voltage Too Low",
    0x33: "MOS Short Circuit",
    0x34: "Abnormal 5V Voltage (Motor Controller)",
    0x35: "Throttle Open Circuit",
    0x36: "Throttle Overcurrent",
    0x37: "Throttle Ground Wire Protection",
    0x40: "Overcurrent Protection",
    0x41: "Throttle Not Reset",
    0x42: "Anti-flyaway Protection",
    0x43: "Low Voltage Protection",
    0x44: "Overvoltage Protection",
    0x45: "Motor Controller High-Temperature Protection",
    0x46: "Stall Protection",
    0x47: "Brake Sensor Abnormal",
    0x50: "5V Power Supply Overcurrent",
    0x51: "Motor Hall A Phase Damage",
    0x52: "Motor Hall B Phase Damage",
    0x53: "Motor Hall C Phase Damage",
    0x54: "Motor Phase Line Short Circuit",
    0x55: "Speed Sensor Malfunction",
    0x56: "Motor Temperature Sensor Malfunction",
    0x5A: "Motor Overheating",
    0x60: "Torque Sensor Open Circuit",
    0x61: "Torque Sensor Overcurrent",
    0x62: "Abnormal Output from Torque Sensor",
    0x63: "Abnormal Cadence Signal",
    0x64: "Sensor Zero Point Abnormality",
    0x70: "Tail Light Open Circuit",
    0x71: "Tail Light Overcurrent",
    0x73: "Front Light Overvoltage",
    0x74: "Front Light Undervoltage",
    0x75: "Front Light Open Circuit",
    0x76: "Front Light Overcurrent",
    0x77: "Front Light Short Circuit",
    0x90: "Battery Hardware Abnormal",
    0x91: "Battery Hardware Abnormal",
    0x92: "Battery Hardware Abnormal",
    0x93: "Battery Hardware Abnormal",
    0x94: "Battery Hardware Abnormal",
    0x95: "Battery Hardware Abnormal",
    0x96: "Battery Hardware Abnormal",
    0x97: "Battery Hardware Abnormal",
    0x98: "Battery Hardware Abnormal",
    0x9A: "Battery Hardware Abnormal",
    0x9E: "Battery Hardware Abnormal",
    0x9F: "Battery Hardware Abnormal",
    0xA0: "Battery Hardware Abnormal",
    0xA1: "Cell Low Temperature Charging Protection",
    0xA2: "Cell Low Temperature Discharge Protection",
    0xA3: "Cell High Temperature Charging Protection",
    0xA4: "Cell High Temperature Discharge Protection",
    0xA5: "MOS High Temperature Protection",
    0xA6: "Overcurrent Protection during Charging",
    0xA7: "First-level Overcurrent Protection during Discharge",
    0xA8: "Second-level Overcurrent Protection during Discharge",
    0xA9: "Discharge Short Circuit Protection",
    0xAA: "Abnormal Charging Protection of Charger",
    0xAB: "Loss of DET Present Signal",
    0xAD: "Battery State of Health (SOH) Abnormal",
    0xAE: "BUS Voltage Exceeds Standard Value",
    0xAF: "Battery Water Damage",
}


def format_error_code(code: int) -> str:
    """Format a raw fault/warning byte the way the bike display does.

    0xAF renders as "0XAF" (per the official error table); every other
    code renders as "E" + two uppercase hex digits.
    """
    if code == 0:
        return "OK"
    if code == 0xAF:
        return "0XAF"
    return f"E{code:02X}"

# Query sub-commands
QUERY_BATTERY = 0x02
QUERY_RIDING = 0x01
QUERY_BATTERY_DETAIL = 0x03
QUERY_CHARGE = 0x04

# Auth frames
# Frame 2 (0x14) contains bike time setting at bytes 4-5 (hour, minute).
# Built dynamically in coordinator with current HA time to avoid resetting bike clock.
AUTH_FRAMES_BASE = [
    bytes.fromhex("CA 85 10 09 05 D9 05 05 20 4E 05 00 9B 85 0C"),  # Frame 1: challenge
    # Frame 2 (0x14) will be built dynamically with current time
    bytes.fromhex("CA 85 18 00 A8 0C"),  # Frame 3: config 2
    bytes.fromhex("CA 85 82 00 32 0C"),  # Frame 4: config C
    bytes.fromhex("CA 85 19 02 02 06 AF 0C"),  # Frame 5: config 3 (0x19 with payload 0x0206)
]

# Additional auth frames (sent after initial auth based on Android captures)
AUTH_FRAMES_EXTRA = [
    bytes.fromhex("CA 85 5C 01 00 ED 0C"),  # 0x5C HW firmware query
]

def frame_checksum(cmd: int, seq: int, payload: bytes) -> int:
    """Frame checksum: XOR of cmd, seq and payload, XORed with 0xB0.

    Verified against 1765/1766 frames in captures/btsnoop_hci_full.log.
    """
    result = 0xB0 ^ cmd ^ seq
    for b in payload:
        result ^= b
    return result


def build_frame(cmd: int, payload: bytes) -> bytes:
    """Build a complete frame. The seq byte is the payload length."""
    seq = len(payload) & 0xFF
    frame = bytearray([0xCA, 0x85, cmd, seq])
    frame.extend(payload)
    frame.append(frame_checksum(cmd, seq, payload))
    frame.append(0x0C)
    return bytes(frame)


# --- 0x10 auth codebook tables (D2Data.dict1..dict5 from the Velotric
# app, extracted via blutter; 255 entries each, values are the exact
# bytes sent on the wire). The app builds each challenge payload as 3
# random triples [dict# 1-5, index, dict[index]]; every D2-series bike
# firmware carries identical tables and validates triples against
# them (0x11 ack payload 00 = valid, 01 = invalid). Same tables for
# all bikes => MAC-only setup works, no per-bike key involved.
_AUTH_DICT_HEX = {
    1: "ff6ce923bb796b291d08e33ec4dbdd20ebcecdcd1e0be7a85b9393b1218366ba3dcb4c60536214c02c2a0ad61f2e69093f557c4449fb28c2114b575292127691e2188b3bc6b734ffea746ff7dc9e9ccc6a96eee69a47f594d2898c4e817a9b822dc810711368351925597b5a4fa558de38f8395e2b2424ab32dfb4976354c564c1c1d4f0ca7586e8a25dec72b69dfd908f5faed3a0e0d1afc97f513ae56d40e1f365a39505a18a301b430c06b5fcbc8d377d4273efd0b28e8ef6a4f11aad78b3bfd92f80c350f233884516f4f9b884fe4da7b998d5cf777ebd1c46613c87fa070d5641996722155c480f9fbe0e4a85edd8e436266e7017c727a631acd7b0daaa",
    2: "fff7c38c1caa0bbb7f7f0e94fd846a76118052df1b4e7d8b13f9d2d90a43b37e14eceb74a472671d4005e6d3ee2465550db42f3e988f690f54d09d3319becc0796b864e85775a021283cad2e18db9e4b49926b5cb0b1c61223ac299ab2b6f69bc2177061593f5b716eb54c3bce81958df1edc8bd9997af2a79f33090c508f2a96682276d2b8932d78693733a5046d6de2dcfddddff85a2e05aca4d31aba57a7adce435563d87371e5fc9c160fc06d851682ca8ea1663c4ba6c099f4ff4426f0ce5aeda5325f8484ae215f0479c22b9bf1036f5f5a71aef5da383d5d17ccb4439fec0e9e991a6e3d4fbbc587745e1cdc788fa8a7826e741b720345ea18e1f3862",
    3: "ff36ca44c6d634eb1f7ac5ea71287d3ba4a286fb1be6b35bd0ce552f8e11639b4198de479d20cd256d0ffe1852c71287e8c39f7eb42c46ffbb1d1c45b0b86c670d5d84665e1a3232abbffaae9a568db1afc06405830cef356940542ee21e164b7b7bf6157fb672ed8cadba78134295b7a83990be85a610237929828b8b1770265ac8dd2a14b5e1e937cfacd13061e70a3ac2cba5f14aa9d96a4e583c68e3d58a2be5dcecdadafc5193a1d2f48f81229c3fd874a3273ef57607cc575f49592d6eb9b9e0f7db4d77e4603108c1c43d2480c90b48064ff3219e89d76ffdbda0a7f97338aa5c7c4c43b2ee5009d39699f05365d491886b0ebc97339492dff27519f8",
    4: "ff784d79d7d7e3ef1c2736ba5b5b35db93cbdf46583357e760661477e9da8baa98060c979c73aec2bda4864e17fd9a0ac93415c08ac3a681e5af28a19d6b89e85572c48c5f1b90cdd8f2204aed37b8ffd36968a8cf6396f1d130848fd238187fd9ee11c7162da5c8b0923cb4b46f2225ca746467618388a97dabdefb243b136dddf308291245504c42ceb9822cf95a3ee6b2620e26090bd52e2fc1a0760f076e489b1fe4231ea7705dd6391d3af0dcb6ea80f854bcccfa3f9feb916a85c6bf757b7cb7b3c5f741198eecbe8d0d94f55c71bb565e407ed087a3e2321a2b3199514fb13d3dac49fe652a4b21529e537af4e144fce0a205054795594310f6b56cd4",
    5: "9b4f5cb2f178b3c3389f3c5614e5968568dcca6d5bd41c90e65024c7ecd0dea34e3383924c08c8c887d7d63f310b9aa0c20eef584d4deacdb6bf976375e9c16c495425138252a440b98b81354a4a5f158e416a8f996f3b101911ad061f7bf4772c17534b67fdf089d879590a60cfdbaa7de8077ed9f61220b418ddffacb8d5c0a2e43295469d39f7fbbe932884a621162a2e4422f2bac4fc27e223c9c6feeea8518d5e917230ab26f3eb09edf886cb94da65453a48b062f5b5cc9e8c98808a36aee33e0f2f2d29bd34a1d11d69476b0d37e0737f61c53d435a05d20ce157576e5d1ab7719c88bcfadfa71b64bbe77cb174421ea5f9552b7666a9ce7a7a70d3af",
}
AUTH_DICTS: dict[int, bytes] = {
    _n: bytes.fromhex(_h) for _n, _h in _AUTH_DICT_HEX.items()
}
# Indices excluded when generating: 255 (the app's nextInt(255) never
# picks it) plus one index per dict that could not be extracted
# reliably from the app binary (values unverified; never generated).
AUTH_DICT_EXCLUDE: dict[int, set[int]] = {1: [183, 255], 2: [146, 255], 3: [192, 255], 4: [4, 255], 5: [52, 255]}


def build_auth_challenge_frame() -> bytes:
    """Build a valid 0x10 auth challenge frame from the codebook tables."""
    payload = bytearray()
    for _ in range(3):
        while True:
            dict_no = random.randrange(1, 6)
            index = random.randrange(255)
            if index not in AUTH_DICT_EXCLUDE[dict_no]:
                break
        payload += bytes([dict_no, index, AUTH_DICTS[dict_no][index]])
    return build_frame(0x10, bytes(payload))


def build_auth_frame_time_set(when: datetime) -> bytes:
    """Build auth frame 2 (0x14) setting the bike RTC from a datetime.

    Payload: F7, day, month, year%100, hour, minute, second.
    Decoded from captures/btsnoop_hci_full.log: one frame per connection,
    sent right after auth; capture-relative timing matches the encoded
    wall-clock times to <0.5s. The first byte 0xF7 is constant in the
    captures (meaning still unknown).
    """
    payload = bytes([
        0xF7,
        when.day & 0xFF,
        when.month & 0xFF,
        (when.year % 100) & 0xFF,
        when.hour & 0xFF,
        when.minute & 0xFF,
        when.second & 0xFF,
    ])
    return build_frame(CMD_CONFIG_1, payload)


# Complete auth frames with default time (12:00) for fallback use
AUTH_FRAMES = [
    AUTH_FRAMES_BASE[0],  # Frame 1: challenge
    build_auth_frame_time_set(datetime(2026, 1, 1, 12, 0, 0)),  # Frame 2: default time
    AUTH_FRAMES_BASE[1],  # Frame 3: config
    AUTH_FRAMES_BASE[2],  # Frame 4: config
]

QUERY_FRAMES = {
    "battery": bytes.fromhex("CA 85 72 01 02 C1 0C"),
    "riding": bytes.fromhex("CA 85 72 01 01 C2 0C"),
    "battery_detail": bytes.fromhex("CA 85 72 01 03 C0 0C"),
    "charge": bytes.fromhex("CA 85 72 01 04 C7 0C"),
    "firmware": bytes.fromhex("CA 85 50 01 00 E1 0C"),
}
# Status (0x70 sub=04) and ride-tuning (0x80) queries via generic builder
QUERY_FRAMES["status"] = build_frame(CMD_STATUS, bytes([0x04]))
QUERY_FRAMES["ride_tuning"] = build_frame(CMD_RIDE_TUNING, bytes([0x00]))
# Riding stream start/stop (0x74 sub 01/00); bike answers 0x75 ack and,
# while started, pushes 0x76 frames ~2x/s
QUERY_FRAMES["riding_stream_start"] = build_frame(CMD_RIDING_STREAM, bytes([0x01]))
QUERY_FRAMES["riding_stream_stop"] = build_frame(CMD_RIDING_STREAM, bytes([0x00]))

# Battery chemistry: 10S Li-ion NMC (36V nominal, 10.14Ah, 374Wh)
# Per-cell voltage vs SOC reference (room temp, 25C):
#   100%: ~4.10V | 90%: 4.06V | 80%: 3.98V | 70%: 3.92V | 60%: 3.87V
#   50%: 3.82V | 40%: 3.79V | 30%: 3.77V | 20%: 3.74V | 10%: 3.68V | 5%: 3.60V
# Pack-level: 100%=42.0V | 75%=39.5V | 50%=38.2V | 25%=37.5V | 0%=30.0V
# Cold temperature effects: higher IR lowers voltage ~+5% at 0°C vs 25°C;
#   charging voltage is elevated ~+5-8mV per cell. Curves below are adjusted
#   for the user's ~cold-weather readings (evidenced in soc_capture files).
#   Note: temp coefficient is nonlinear; these curves are approximations.

# Charging curve - voltage elevated during charge, adjusted for cold temp
DEFAULT_CHARGING_CURVE = [
    [4.20, 100], [4.18, 98], [4.16, 95], [4.14, 93], [4.12, 90],
    [4.10, 88], [4.08, 85], [4.06, 82], [4.04, 79], [4.02, 76],
    [4.00, 73], [3.98, 70], [3.96, 66], [3.94, 62], [3.92, 58],
    [3.90, 54], [3.88, 50], [3.86, 47], [3.84, 44], [3.82, 41],
    [3.80, 38], [3.78, 35], [3.76, 32], [3.74, 28], [3.72, 25],
    [3.70, 22], [3.68, 19], [3.66, 16], [3.64, 13], [3.62, 10],
    [3.60, 7], [3.58, 5], [3.54, 3], [3.50, 2],
]

# Idle curve (lower voltage for same SOC) - adjusted for cold
DEFAULT_IDLE_CURVE = [
    [4.15, 100], [4.12, 98], [4.10, 96], [4.08, 80],
    [4.06, 76], [4.03, 72], [4.00, 68],
    [3.98, 64], [3.95, 60], [3.92, 56], [3.89, 52], [3.86, 48],
    [3.82, 44], [3.79, 40], [3.75, 36], [3.72, 32], [3.68, 28],
    [3.64, 24], [3.60, 20], [3.55, 16], [3.50, 12], [3.45, 8],
    [3.40, 5], [3.35, 3], [3.30, 1],
]

# Curve presets for different bike models
CURVE_PRESETS = {
    "velotric_default": {
        "name": "Tempo Voltage Curve",
        "charging": DEFAULT_CHARGING_CURVE,
        "idle": DEFAULT_IDLE_CURVE,
    },
}

# Battery data source options
BATTERY_DATA_SOURCES = {
    "curve": "Tempo Voltage Curve",
    "reported": "Reported Battery Level",
}

# Sensor names - SINGLE DEFINITION
SENSOR_TYPES = {
    "battery": {
        "name": "Battery",
        "unit": "%",
        "icon": "mdi:battery",
        "device_class": "battery",
    },
    "battery_estimated": {
        "name": "Battery Level (Estimated)",
        "unit": "%",
        "icon": "mdi:battery",
        "device_class": "battery",
    },
    "battery_reported": {
        "name": "Battery Level (Reported)",
        "unit": "%",
        "icon": "mdi:battery-outline",
        "device_class": "battery",
    },
    "pack_voltage": {
        "name": "Pack Voltage",
        "unit": "V",
        "icon": "mdi:flash",
        "device_class": "voltage",
    },
    "avg_cell_voltage": {
        "name": "Average Cell Voltage",
        "unit": "V",
        "icon": "mdi:flash",
        "device_class": "voltage",
        "entity_category": "diagnostic",
    },
    "delta_voltage": {
        "name": "Cell Voltage Delta",
        "unit": "mV",
        "icon": "mdi:flash-triangle",
        "device_class": "voltage",
    },
    "charge_current_raw": {
        "name": "Charge Current (Raw)",
        "unit": "raw",
        "icon": "mdi:current-dc",
    },
    "trip_distance": {
        # v0.4.8: bike-reported trip (0x76 stream u16@6, integer km) —
        # matches the display's TRIP value; falls back to the odometer
        # delta derivation when the stream is unavailable.
        "name": "Trip Distance",
        "unit": "km",
        "icon": "mdi:road",
        "device_class": "distance",
        "state_class": "total_increasing",
    },
    "calories": {
        # v0.4.8: bike-reported calories (0x76 stream u16@18, kcal) —
        # verified: display 2936 == frame 0x0B78.
        "name": "Calories",
        "unit": "kcal",
        "icon": "mdi:fire",
        "state_class": "total_increasing",
    },
    "co2_saved": {
        # v0.4.11: bike-reported CO2 saved (0x76 stream u16@21, 0.1 kg
        # units) — verified: display 71.1 kg == frame 0x02C7 (711).
        "name": "CO2 Saved",
        "unit": "kg",
        "icon": "mdi:molecule-co2",
        "state_class": "total_increasing",
    },
    "odometer": {
        "name": "Odometer",
        "unit": "km",
        "icon": "mdi:counter",
        "device_class": "distance",
        "state_class": "total_increasing",
    },
    "controller_temp": {
        "name": "Controller Temperature",
        "unit": "°F",
        "icon": "mdi:thermometer",
        "device_class": "temperature",
    },
    "speed_limit": {
        "name": "Speed Limit",
        "unit": "km/h",
        "icon": "mdi:speedometer",
        "device_class": "speed",
    },
    "charge_time_to_full": {
        "name": "Time to Full Charge",
        "unit": "min",
        "icon": "mdi:timer-outline",
        "device_class": "duration",
    },
    "charge_time_complete": {
        "name": "Charge Complete At",
        "icon": "mdi:timer-check",
        "device_class": "timestamp",
    },
    "firmware_display": {
        "name": "Firmware Version Display",
        "icon": "mdi:monitor",
    },
    "firmware_motor": {
        "name": "Firmware Version Motor Controller",
        "icon": "mdi:engine",
    },
    "firmware_bms": {
        "name": "Firmware Version Battery",
        "icon": "mdi:battery-heart",
    },
    "firmware_bluetooth": {
        "name": "Firmware Version Bluetooth",
        "icon": "mdi:bluetooth",
    },
    "firmware_ui": {
        "name": "Firmware Version UI Display",
        "icon": "mdi:tablet-dashboard",
    },
    "firmware_manager": {
        "name": "Firmware Version Other",
        "icon": "mdi:cog",
    },
    # v0.4.0 diagnostic sensors from newly discovered telemetry
    "motor_temp": {
        "name": "Motor Temperature",
        "unit": "°F",
        "icon": "mdi:thermometer",
        "device_class": "temperature",
        "entity_category": "diagnostic",
    },
    "battery_temp": {
        "name": "Battery Temperature",
        "unit": "°C",
        "icon": "mdi:thermometer",
        "device_class": "temperature",
        "entity_category": "diagnostic",
    },
    "mos_temp": {
        "name": "MOS Temperature",
        "unit": "°F",
        "icon": "mdi:thermometer",
        "device_class": "temperature",
        "entity_category": "diagnostic",
    },
    "battery_health": {
        "name": "Battery Capacity",
        "unit": "%",
        "icon": "mdi:battery-heart",
        "entity_category": "diagnostic",
    },
    "charge_time_remaining": {
        "name": "Charge Time Remaining (Bike)",
        "unit": "min",
        "icon": "mdi:timer-sand",
        "device_class": "duration",
        "entity_category": "diagnostic",
    },
    "battery_power": {
        "name": "Battery Power",
        "unit": "W",
        "icon": "mdi:flash",
        "device_class": "power",
        "entity_category": "diagnostic",
    },
    "cadence": {
        "name": "Cadence",
        "unit": "RPM",
        "icon": "mdi:bike",
        "entity_category": "diagnostic",
    },
    "speed": {
        "name": "Speed",
        "unit": "km/h",
        "icon": "mdi:speedometer",
        "device_class": "speed",
        "entity_category": "diagnostic",
    },
    "pedal_power": {
        "name": "Pedal Power",
        "unit": "W",
        "icon": "mdi:foot-print",
        "device_class": "power",
        "entity_category": "diagnostic",
    },

    "fault_code": {
        "name": "System Fault Code",
        "unit": "raw",
        "icon": "mdi:alert-octagram",
        "entity_category": "diagnostic",
    },
    "warning_code": {
        "name": "System Warning Code",
        "unit": "raw",
        "icon": "mdi:alert-outline",
        "entity_category": "diagnostic",
    },
    # v0.4.5: decoded error message + range estimate
    "error_message": {
        "name": "System Error Message",
        "icon": "mdi:alert-circle-check",
        "entity_category": "diagnostic",
        "state_class": "none",
    },
    "range": {
        "name": "Estimated Range",
        "unit": "km",
        "icon": "mdi:map-marker-distance",
        "device_class": "distance",
        "entity_category": "diagnostic",
    },
}
