"""Constants for Velotric E-Bike integration."""

from datetime import datetime, timedelta
import json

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

# Defaults
DEFAULT_POLL_INTERVAL = 60  # 1 minute
DEFAULT_VOLTAGE_SCALING = 1.0
DEFAULT_CURVE_PRESET = "velotric_default"
DEFAULT_OFFLINE_TIMEOUT = 300  # 5 minutes
DEFAULT_BATTERY_DATA_SOURCE = "reported"
DEFAULT_CHARGE_CURRENT_A = 2.17  # bike-reported max (2170 mA); overwritten from frame on setup/first poll
DEFAULT_SET_TIME = True  # Set bike time from HA on connection (verified)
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
# -> mode mapping verified on hardware: 0=Off, 1=Eco, 3=Trail, 4=Boost,
# 5=Sport. Byte 2 is unused (this bike has no Turbo mode).
ASSIST_MODE_LABELS = ["Off", "Eco", "Trail", "Sport", "Boost"]
ASSIST_MODE_BYTES = {"Off": 0, "Eco": 1, "Trail": 3, "Sport": 5, "Boost": 4}
ASSIST_LABEL_BY_BYTE = {byte: label for label, byte in ASSIST_MODE_BYTES.items()}

# Ride tuning entry ids by mode name (from 0x81 table)
RIDE_TUNING_MODES = {"eco": 1, "trail": 3, "sport": 4, "boost": 5}

# Query sub-commands
QUERY_BATTERY = 0x02
QUERY_RIDING = 0x01
QUERY_BATTERY_DETAIL = 0x03
QUERY_CHARGE = 0x04

# Offline detection
CONF_OFFLINE_TIMEOUT = "offline_timeout"
DEFAULT_OFFLINE_TIMEOUT = 300  # 5 minutes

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
        "name": "Trip Distance",
        "unit": "km",
        "icon": "mdi:road",
        "device_class": "distance",
    },
    "odometer": {
        "name": "Odometer",
        "unit": "km",
        "icon": "mdi:counter",
        "device_class": "distance",
    },
    "controller_temp": {
        "name": "Controller Temperature",
        "unit": "°F",
        "icon": "mdi:thermometer",
        "device_class": "temperature",
    },
    "speed_limit": {
        "name": "Speed Limit",
        "unit": "kmh",
        "icon": "mdi:speedometer",
        "device_class": "speed",
    },
    "charge_time_to_full": {
        "name": "Time to Full Charge",
        "unit": "min",
        "icon": "mdi:timer-outline",
        "device_class": "duration",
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
}

# Configuration keys for options flow
CONF_MAC = "mac"
CONF_QR_CODE = "qr_code"
CONF_POLL_INTERVAL = "poll_interval"
CONF_VOLTAGE_SCALING = "voltage_scaling"
CONF_CHARGING_CURVE = "charging_curve"
CONF_IDLE_CURVE = "idle_curve"
CONF_CURVE_PRESET = "curve_preset"
CONF_OFFLINE_TIMEOUT = "offline_timeout"
CONF_BATTERY_DATA_SOURCE = "battery_data_source"

# Defaults
DEFAULT_POLL_INTERVAL = 60  # 1 minute
DEFAULT_VOLTAGE_SCALING = 1.0
DEFAULT_CURVE_PRESET = "velotric_default"
DEFAULT_OFFLINE_TIMEOUT = 300  # 5 minutes
DEFAULT_BATTERY_DATA_SOURCE = "reported"

# Configuration keys for options flow
CONFIG_KEYS = [
    CONF_POLL_INTERVAL,
    CONF_VOLTAGE_SCALING,
    CONF_CURVE_PRESET,
    CONF_CHARGING_CURVE,
    CONF_IDLE_CURVE,
]
