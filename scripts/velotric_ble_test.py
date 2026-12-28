#!/usr/bin/env python3
"""
Velotric BLE Protocol Test Script
Works with ESPHome BLE proxies / Home Assistant Bluetooth stack
Updated for: config change testing (assist, class mode) with btsnoop learning
"""
import os

# DBus system bus socket: use the first candidate that exists so the
# script works on the host and inside containers (standard BlueZ path,
# distrobox /mnt/pbt/bus mount, etc.). A preset valid env var wins.
def _dbus_socket_ok(addr: str) -> bool:
    if addr.startswith("unix:path="):
        return os.path.exists(addr[len("unix:path="):].split(",")[0])
    if addr.startswith("unix:abstract="):
        return True  # cannot stat abstract sockets; assume ok
    return False


_existing_bus = os.environ.get("DBUS_SYSTEM_BUS_ADDRESS", "")
for _cand in (
    _existing_bus,
    "unix:path=/run/dbus/system_bus_socket",
    "unix:path=/var/run/dbus/system_bus_socket",
    "unix:path=/mnt/pbt/bus",
):
    if _cand and _dbus_socket_ok(_cand):
        os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = _cand
        break
else:
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/run/dbus/system_bus_socket"
os.environ["DBUS_AUTH_UID"] = "-1"

import asyncio
import sys
import json
import time
import random
from datetime import datetime
from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from typing import Optional, Callable, Awaitable, List, Dict, Any

# ============================================================
# CONFIGURATION
# ============================================================
TARGET_NAME = "Vel R01"
TARGET_MAC = None  # Set to MAC if known

# QR Code parsing (for fresh pairing)
# Format: SERIAL##MAC##BINDING_KEY_HEX
QR_CODE = None  # Set to QR string to auto-extract MAC and binding key

# GATT UUIDs
SERVICE_UUID = "000018e6-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "000039f5-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "000039f6-0000-1000-8000-00805f9b34fb"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

# Pairing
PAIRING_PASSKEY = None

# ============================================================
# CONNECTION SPEED OPTIMIZATIONS
# ============================================================
CONNECT_TIMEOUT = 10.0
DISCONNECT_TIMEOUT = 5.0
NOTIFY_TIMEOUT = 0.5
AUTH_WAIT = 0.5

BLEAK_ADDRESS_TYPE = 'random'

# Diagnostic flags
DEBUG_FRAME_PARSE = True
DEBUG_NOTIFY_HEX = True
DEBUG_CONNECTION_TIMING = True
DEBUG_WATCH = True  # Enable detailed frame watching

# ============================================================
# CAPTURED FRAMES (known working from BTSnoop capture)
# Format: CA 85 <cmd> <seq> <payload> <checksum> 0C
# ============================================================

# Pre-captured frames that work (direction: 'w'=write to bike)
KNOWN_FRAMES = {
    # Auth challenge
    'auth_challenge': bytes.fromhex('CA 85 10 09 05 D9 05 05 20 4E 05 00 9B 85 0C'),
    # Config frames (sent after auth)
    'config_1': bytes.fromhex('CA 85 14 07 F7 1A 0A 18 0B 38 32 5D 0C'),
    'config_2': bytes.fromhex('CA 85 18 00 A8 0C'),
    'config_3': bytes.fromhex('CA 85 82 00 32 0C'),
    # Query battery (CMD 0x72 sub-cmd 0x02)
    'query_battery': bytes.fromhex('CA 85 72 01 02 C1 0C'),
    # Other sub-commands
    'query_01': bytes.fromhex('CA 85 72 01 01 C2 0C'),
    'query_03': bytes.fromhex('CA 85 72 01 03 C0 0C'),
    'query_04': bytes.fromhex('CA 85 72 01 04 C7 0C'),
    # Firmware
    'query_firmware': bytes.fromhex('CA 85 50 01 00 E1 0C'),
    # Keep-alive
    'heartbeat_7c': bytes.fromhex('CA 85 7C 00 CC 0C'),
    'heartbeat_7d': bytes.fromhex('CA 85 7D 00 CD 0C'),
    'heartbeat_18': bytes.fromhex('CA 85 18 00 A8 0C'),
    'heartbeat_82': bytes.fromhex('CA 85 82 00 32 0C'),
}

# All known CA 85 commands from btsnoop analysis
# Phone -> Bike (send): auth, config, mode, query
# Bike -> Phone (receive): heartbeat, battery, query response, firmware
CA85_COMMANDS = {
    0x10: 'AUTH_CHALLENGE',
    0x11: 'AUTH_RSP',
    0x14: 'CONFIG_1',
    0x18: 'CONFIG_2',
    0x19: 'CONFIG_3',
    0x5C: 'CONFIG_D',
    0x5D: 'CONFIG_E',
    0x80: 'MODE_80',
    0x81: 'MODE_81',
    0x82: 'CONFIG_82',
    0x83: 'MODE_83',
    0xA0: 'CONFIG_A0',
    0xA1: 'CONFIG_A1',
    0xA2: 'CONFIG_A2',
    0xA3: 'CONFIG_A3',
    0xA4: 'CONFIG_A4',
    0xA5: 'CONFIG_A5',
    0xA6: 'CONFIG_A6',
    0xA7: 'CONFIG_A7',
    0xAC: 'CONFIG_AC',
    0xAD: 'CONFIG_AD',
    0xAE: 'CONFIG_AE',
    0x50: 'QUERY_FIRMWARE',
    0x51: 'FIRMWARE_RESP',
    0x70: 'HEARTBEAT_70',
    0x71: 'HEARTBEAT_71',
    0x72: 'QUERY_CMD72',
    0x73: 'BATTERY_DATA',
    0x76: 'QUERY_076',
}

# Known config command payloads (from btsnoop capture)
KNOWN_CONFIG_PAYLOADS = {
    0x14: [bytes.fromhex('07f71a0a1a1534324d'), bytes.fromhex('07f71a0a1a16032f64'), bytes.fromhex('07f71a0a1a1605175a')],
    0x18: [bytes.fromhex('00a8')] * 3,
    0x19: [bytes.fromhex('020206af')] * 3,
    0x82: [bytes.fromhex('0032')] * 3,
}

# Mode change commands (to be determined from captures)
# These are guesses based on config frame patterns
MODE_COMMANDS = {
    'assist_off': bytes.fromhex('CA 85 82 00 32 0C'),  # 0x82 with mode off
    'assist_on': bytes.fromhex('CA 85 82 00 32 0C'),   # 0x82 with mode on
    'class_3': bytes.fromhex('CA 85 82 00 32 0C'),     # 0x82 class 3
    'class_2': bytes.fromhex('CA 85 82 00 32 0C'),     # 0x82 class 2
    'config_default': bytes.fromhex('CA 85 82 00 32 0C'),
}

# ============================================================
# FRAME PARSING
# ============================================================

class VelotricFrame:
    HEADER = bytes([0xCA, 0x85])
    TERMINATOR = 0x0C

    def __init__(self, cmd: int, seq: int, payload: bytes, checksum: int):
        self.cmd = cmd
        self.seq = seq
        self.payload = payload
        self.checksum = checksum

    @classmethod
    def parse(cls, data: bytes) -> list['VelotricFrame']:
        """Parse one or more frames from notification data"""
        frames = []
        i = 0
        while i < len(data):
            if i + 1 >= len(data):
                break
            if data[i] == 0xCA and data[i+1] == 0x85:
                j = i + 2
                while j < len(data) and data[j] != cls.TERMINATOR:
                    j += 1
                if j < len(data) and data[j] == cls.TERMINATOR:
                    frame_data = data[i:j+1]
                    if len(frame_data) >= 5:
                        cmd = frame_data[2]
                        seq = frame_data[3]
                        checksum = frame_data[-2]
                        payload = frame_data[4:-2]
                        frames.append(cls(cmd, seq, payload, checksum))
                    i = j + 1
                else:
                    break
            else:
                i += 1
        return frames

    def to_bytes(self) -> bytes:
        return self.HEADER + bytes([self.cmd, self.seq]) + self.payload + bytes([self.checksum, self.TERMINATOR])

    def __repr__(self):
        cmd_name = CA85_COMMANDS.get(self.cmd, f'0x{self.cmd:02X}')
        return f"Frame(cmd=0x{self.cmd:02X}, name={cmd_name}, seq=0x{self.seq:02X}, payload={self.payload.hex()}, chk=0x{self.checksum:02X})"


# ============================================================
# RESPONSE PARSING
# ============================================================

def estimate_soc_from_voltage(avg_cell_v: float, is_charging: bool) -> int:
    """Estimate SOC from average cell voltage"""
    if is_charging:
        if avg_cell_v >= 4.20: return 100
        elif avg_cell_v >= 4.18: return 98
        elif avg_cell_v >= 4.15: return 95
        elif avg_cell_v >= 4.12: return 93
        elif avg_cell_v >= 4.10: return 90
        elif avg_cell_v >= 4.08: return 87
        elif avg_cell_v >= 4.05: return 83
        elif avg_cell_v >= 4.02: return 78
        elif avg_cell_v >= 4.00: return 74
        elif avg_cell_v >= 3.98: return 70
        elif avg_cell_v >= 3.95: return 66
        elif avg_cell_v >= 3.92: return 62
        elif avg_cell_v >= 3.90: return 58
        elif avg_cell_v >= 3.88: return 54
        elif avg_cell_v >= 3.85: return 48
        elif avg_cell_v >= 3.82: return 44
        elif avg_cell_v >= 3.80: return 40
        elif avg_cell_v >= 3.78: return 36
        elif avg_cell_v >= 3.75: return 32
        elif avg_cell_v >= 3.72: return 27
        elif avg_cell_v >= 3.70: return 22
        elif avg_cell_v >= 3.68: return 18
        elif avg_cell_v >= 3.65: return 14
        elif avg_cell_v >= 3.62: return 10
        elif avg_cell_v >= 3.60: return 7
        elif avg_cell_v >= 3.58: return 5
        elif avg_cell_v >= 3.55: return 3
        elif avg_cell_v >= 3.50: return 2
        else: return 1
    else:
        if avg_cell_v >= 4.15: return 100
        elif avg_cell_v >= 4.12: return 97
        elif avg_cell_v >= 4.10: return 93
        elif avg_cell_v >= 4.07: return 89
        elif avg_cell_v >= 4.04: return 85
        elif avg_cell_v >= 4.00: return 78
        elif avg_cell_v >= 3.97: return 74
        elif avg_cell_v >= 3.94: return 70
        elif avg_cell_v >= 3.91: return 66
        elif avg_cell_v >= 3.88: return 61
        elif avg_cell_v >= 3.85: return 56
        elif avg_cell_v >= 3.82: return 50
        elif avg_cell_v >= 3.80: return 45
        elif avg_cell_v >= 3.78: return 41
        elif avg_cell_v >= 3.75: return 35
        elif avg_cell_v >= 3.72: return 30
        elif avg_cell_v >= 3.70: return 25
        elif avg_cell_v >= 3.68: return 21
        elif avg_cell_v >= 3.65: return 17
        elif avg_cell_v >= 3.62: return 13
        elif avg_cell_v >= 3.60: return 10
        elif avg_cell_v >= 3.58: return 7
        elif avg_cell_v >= 3.55: return 5
        elif avg_cell_v >= 3.50: return 3
        elif avg_cell_v >= 3.45: return 1
        else: return 1


def parse_battery_response(frame: VelotricFrame) -> dict:
    """Parse battery telemetry from CMD 0x73 response"""
    if frame.cmd != 0x73:
        return {'raw': frame.payload.hex()}

    if len(frame.payload) < 1:
        return {}

    sub_cmd = frame.payload[0]
    data = frame.payload[1:]
    result = {'sub_cmd': sub_cmd}

    if sub_cmd == 0x01:  # Riding data
        result['type'] = 'riding_data'
        if len(data) >= 8:
            trip_m = (data[6] << 8) | data[7]
            result['trip_distance_m'] = trip_m
            result['trip_distance_km'] = trip_m / 1000.0
        if len(data) >= 10:
            speed_raw = (data[8] << 8) | data[9]
            result['speed_raw'] = speed_raw
        if len(data) >= 22:
            for i in range(5):
                offset = 20 + i * 2
                if offset + 1 < len(data):
                    result[f'metric_{offset}_{offset+1}'] = (data[offset] << 8) | data[offset + 1]
        result['raw'] = data.hex()

    elif sub_cmd == 0x02:  # Battery main info
        result['type'] = 'battery_main'
        if len(data) >= 14:
            result['soc_percent_reported'] = data[10]
            result['soc_percent_reported_alt'] = data[9]
            if len(data) >= 33:
                cell_mv = []
                for i in range(10):
                    offset = 13 + i * 2
                    if offset + 1 < len(data):
                        mv = (data[offset] << 8) | data[offset + 1]
                        cell_mv.append(mv)
                result['cell_voltages_mv'] = cell_mv
                result['cell_voltages'] = [mv / 1000.0 for mv in cell_mv]
                result['pack_voltage'] = sum(cell_mv) / 1000.0
                avg_cell_v = sum(cell_mv) / 10 / 1000.0
                result['soc_percent_estimated_resting'] = estimate_soc_from_voltage(avg_cell_v, False)
                result['soc_percent_estimated_charging'] = estimate_soc_from_voltage(avg_cell_v, True)
                result['avg_cell_voltage'] = avg_cell_v
            if len(data) >= 14:
                result['cell_voltages_str'] = data[11:14].decode('ascii', errors='ignore')
        result['raw'] = data.hex()

    elif sub_cmd == 0x03:  # Battery detail
        result['type'] = 'battery_detail'
        if len(data) >= 6:
            result['pack_voltage_str'] = data[2:6].decode('ascii', errors='ignore')
        result['raw'] = data.hex()

    elif sub_cmd == 0x04:  # Charge status
        result['type'] = 'charge_status'
        max_current_ma = 2170
        for i in range(len(data) - 1):
            if data[i] == 0x08 and data[i + 1] == 0x7a:
                max_current_ma = (data[i] << 8) | data[i + 1]
                break
        cable_connected = False
        charge_active = False
        if len(data) >= 3:
            cable_connected = data[1] == 0x01
            charge_active = data[2] == 0x04
        actual_current_raw = None
        if len(data) >= 15:
            actual_current_raw = data[14]
        elif len(data) >= 16:
            actual_current_raw = data[15]
        result['cable_connected'] = cable_connected
        result['is_charging'] = charge_active
        result['charge_current_max_ma'] = max_current_ma
        result['charge_current_actual_raw'] = actual_current_raw
        result['charge_state_raw'] = data[2] if len(data) > 2 else 0
        result['raw'] = data.hex()
    return result


def parse_firmware_response(frame: VelotricFrame) -> dict:
    """Parse firmware version response (CMD 0x51)"""
    if frame.cmd != 0x51:
        return {}
    try:
        text = frame.payload.decode('ascii', errors='ignore')
        import re
        parts = re.split(r'[\x01-\x08]', text)
        versions = [p for p in parts if p and any(c.isdigit() for c in p)]
        return {'firmware_strings': versions, 'raw': frame.payload.hex()}
    except:
        return {'raw': frame.payload.hex()}


# ============================================================
# MAIN TEST CLASS
# ============================================================

# --- 0x10 auth codebook tables (see integration const.py / ble_frames.md) ---
_AUTH_DICT_HEX = {
    1: "ff6ce923bb796b291d08e33ec4dbdd20ebcecdcd1e0be7a85b9393b1218366ba3dcb4c60536214c02c2a0ad61f2e69093f557c4449fb28c2114b575292127691e2188b3bc6b734ffea746ff7dc9e9ccc6a96eee69a47f594d2898c4e817a9b822dc810711368351925597b5a4fa558de38f8395e2b2424ab32dfb4976354c564c1c1d4f0ca7586e8a25dec72b69dfd908f5faed3a0e0d1afc97f513ae56d40e1f365a39505a18a301b430c06b5fcbc8d377d4273efd0b28e8ef6a4f11aad78b3bfd92f80c350f233884516f4f9b884fe4da7b998d5cf777ebd1c46613c87fa070d5641996722155c480f9fbe0e4a85edd8e436266e7017c727a631acd7b0daaa",
    2: "fff7c38c1caa0bbb7f7f0e94fd846a76118052df1b4e7d8b13f9d2d90a43b37e14eceb74a472671d4005e6d3ee2465550db42f3e988f690f54d09d3319becc0796b864e85775a021283cad2e18db9e4b49926b5cb0b1c61223ac299ab2b6f69bc2177061593f5b716eb54c3bce81958df1edc8bd9997af2a79f33090c508f2a96682276d2b8932d78693733a5046d6de2dcfddddff85a2e05aca4d31aba57a7adce435563d87371e5fc9c160fc06d851682ca8ea1663c4ba6c099f4ff4426f0ce5aeda5325f8484ae215f0479c22b9bf1036f5f5a71aef5da383d5d17ccb4439fec0e9e991a6e3d4fbbc587745e1cdc788fa8a7826e741b720345ea18e1f3862",
    3: "ff36ca44c6d634eb1f7ac5ea71287d3ba4a286fb1be6b35bd0ce552f8e11639b4198de479d20cd256d0ffe1852c71287e8c39f7eb42c46ffbb1d1c45b0b86c670d5d84665e1a3232abbffaae9a568db1afc06405830cef356940542ee21e164b7b7bf6157fb672ed8cadba78134295b7a83990be85a610237929828b8b1770265ac8dd2a14b5e1e937cfacd13061e70a3ac2cba5f14aa9d96a4e583c68e3d58a2be5dcecdadafc5193a1d2f48f81229c3fd874a3273ef57607cc575f49592d6eb9b9e0f7db4d77e4603108c1c43d2480c90b48064ff3219e89d76ffdbda0a7f97338aa5c7c4c43b2ee5009d39699f05365d491886b0ebc97339492dff27519f8",
    4: "ff784d79d7d7e3ef1c2736ba5b5b35db93cbdf46583357e760661477e9da8baa98060c979c73aec2bda4864e17fd9a0ac93415c08ac3a681e5af28a19d6b89e85572c48c5f1b90cdd8f2204aed37b8ffd36968a8cf6396f1d130848fd238187fd9ee11c7162da5c8b0923cb4b46f2225ca746467618388a97dabdefb243b136dddf308291245504c42ceb9822cf95a3ee6b2620e26090bd52e2fc1a0760f076e489b1fe4231ea7705dd6391d3af0dcb6ea80f854bcccfa3f9feb916a85c6bf757b7cb7b3c5f741198eecbe8d0d94f55c71bb565e407ed087a3e2321a2b3199514fb13d3dac49fe652a4b21529e537af4e144fce0a205054795594310f6b56cd4",
    5: "9b4f5cb2f178b3c3389f3c5614e5968568dcca6d5bd41c90e65024c7ecd0dea34e3383924c08c8c887d7d63f310b9aa0c20eef584d4deacdb6bf976375e9c16c495425138252a440b98b81354a4a5f158e416a8f996f3b101911ad061f7bf4772c17534b67fdf089d879590a60cfdbaa7de8077ed9f61220b418ddffacb8d5c0a2e43295469d39f7fbbe932884a621162a2e4422f2bac4fc27e223c9c6feeea8518d5e917230ab26f3eb09edf886cb94da65453a48b062f5b5cc9e8c98808a36aee33e0f2f2d29bd34a1d11d69476b0d37e0737f61c53d435a05d20ce157576e5d1ab7719c88bcfadfa71b64bbe77cb174421ea5f9552b7666a9ce7a7a70d3af",
}
AUTH_DICTS = {_n: bytes.fromhex(_h) for _n, _h in _AUTH_DICT_HEX.items()}
AUTH_DICT_EXCLUDE = {1: [183, 255], 2: [146, 255], 3: [192, 255], 4: [4, 255], 5: [52, 255]}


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
    return _build_frame_bytes(0x10, bytes(payload))


def _build_frame_bytes(cmd: int, payload: bytes) -> bytes:
    return bytes([0xCA, 0x85, cmd, len(payload)]) + payload + bytes([_frame_checksum(cmd, len(payload), payload), 0x0C])


def _frame_checksum(cmd: int, seq: int, payload: bytes) -> int:
    x = 0xB0 ^ cmd ^ seq
    for b in payload:
        x ^= b
    return x


def build_time_frame() -> bytes:
    """Correct 0x14 time-set frame with current local date-time."""
    now = datetime.now()
    payload = bytes([0xF7, now.day, now.month, now.year % 100, now.hour, now.minute, now.second])
    return bytes([0xCA, 0x85, 0x14, len(payload)]) + payload + bytes([_frame_checksum(0x14, len(payload), payload), 0x0C])


class VelotricBLE:
    def __init__(self, mac: str, bind_key: bytes = None):
        self.mac = mac
        self.bind_key = bind_key  # 4-byte binding key from QR
        self.client: Optional[BleakClient] = None
        self.notification_queue: asyncio.Queue = asyncio.Queue()
        self.response_frames: list[VelotricFrame] = []
        self.write_char: Optional[BleakGATTCharacteristic] = None
        self.notify_char: Optional[BleakGATTCharacteristic] = None
        self.cccd_char: Optional[BleakGATTCharacteristic] = None
        self.watch_config = False  # Enable config frame watching

    async def connect(self) -> bool:
        print(f"Connecting to {self.mac}...")
        kwargs = {'timeout': CONNECT_TIMEOUT, 'disconnected_callback': self._on_disconnect}
        if BLEAK_ADDRESS_TYPE == 'random':
            kwargs['address_type'] = 'random'
        self.client = BleakClient(self.mac, **kwargs)
        try:
            await self.client.connect()
            print("Connected!")
            services = self.client.services
            for service in services:
                print(f"  Service: {service.uuid}")
                for char in service.characteristics:
                    print(f"    Char: {char.uuid} (handle={char.handle}, props={char.properties})")
            self.write_char = self._find_char(WRITE_UUID, "write")
            self.notify_char = self._find_char(NOTIFY_UUID, "notify")
            self.cccd_char = self._find_char(CCCD_UUID, "cccd")
            if not self.write_char or not self.notify_char:
                print("ERROR: Required characteristics not found!")
                return False
            return True
        except Exception as e:
            print(f"Connection failed: {e}")
            print("Retrying with address_type='random'...")

            try:
                self.client = BleakClient(self.mac, timeout=CONNECT_TIMEOUT,
                                          disconnected_callback=self._on_disconnect,
                                          address_type='random')
                await self.client.connect()
                print("Connected on retry!")
                services = self.client.services
                self.write_char = self._find_char(WRITE_UUID, "write")
                self.notify_char = self._find_char(NOTIFY_UUID, "notify")
                self.cccd_char = self._find_char(CCCD_UUID, "cccd")
                if not self.write_char or not self.notify_char:
                    print("ERROR: Required characteristics not found on retry!")
                    return False
                return True
            except Exception as e2:
                print(f"Retry failed: {e2}")
                return False

    def _find_char(self, uuid: str, name: str) -> Optional[BleakGATTCharacteristic]:
        if not self.client:
            return None
        for service in self.client.services:
            for char in service.characteristics:
                if char.uuid.lower() == uuid.lower():
                    print(f"  Found {name}: {char.uuid} (handle=0x{char.handle:04X})")
                    return char
        print(f"  WARNING: {name} characteristic {uuid} not found!")
        return None

    def _on_disconnect(self, client):
        print(f"Disconnected unexpectedly: {client.address}")

    async def disconnect(self):
        if self.client and self.client.is_connected:
            await self.client.disconnect()
            print("Disconnected")

    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray):
        """Handle incoming notifications - may contain multiple frames"""
        frames = VelotricFrame.parse(bytes(data))
        for frame in frames:
            if DEBUG_NOTIFY_HEX:
                print(f"  <<< NOTIFY RAW HEX: {bytes(data).hex()}")
            print(f"  <<< NOTIFY: {frame}")
            self.response_frames.append(frame)
            self.notification_queue.put_nowait(frame)
            # Log to config_watch if enabled
            if hasattr(self, 'watch_config') and self.watch_config:
                self._log_config_frame(frame)

    def _log_config_frame(self, frame: VelotricFrame):
        """Log config-related frames for analysis"""
        cmd_name = CA85_COMMANDS.get(frame.cmd, f'0x{frame.cmd:02X}')
        print(f"    [CONFIG_WATCH] {cmd_name} from bike: payload={frame.payload.hex()}")

    async def enable_notifications(self):
        """Enable notifications on the notify characteristic"""
        print("Enabling notifications...")
        if self.cccd_char:
            await self.client.write_gatt_char(self.cccd_char, b'\x01\x00', response=True)
            print("  CCCD written")
        await self.client.start_notify(self.notify_char, self._notification_handler)
        print("Notifications enabled")
        await asyncio.sleep(NOTIFY_TIMEOUT)
        self.standard_battery_soc = None

    async def send_frame(self, frame_bytes: bytes, wait_for_response: float = NOTIFY_TIMEOUT) -> list[VelotricFrame]:
        """Send a frame and collect responses"""
        print(f"  >>> WRITE: {frame_bytes.hex()}")
        await self.client.write_gatt_char(self.write_char, frame_bytes, response=True)

        responses = []
        deadline = asyncio.get_event_loop().time() + wait_for_response
        while asyncio.get_event_loop().time() < deadline:
            try:
                timeout = deadline - asyncio.get_event_loop().time()
                frame = await asyncio.wait_for(self.notification_queue.get(), timeout=timeout)
                responses.append(frame)
            except asyncio.TimeoutError:
                break
        return responses

    async def run_auth_sequence(self) -> bool:
        """Run the authentication sequence from capture"""
        print("\n=== AUTH SEQUENCE ===")
        override = getattr(self, 'auth_override_frame', None)
        auth_frames = [override] if override else [build_auth_challenge_frame(), build_auth_challenge_frame()]
        for af in auth_frames:
            responses = await self.send_frame(af, wait_for_response=2.0)
            auth_resp = [f for f in responses if f.cmd == 0x11]
            if auth_resp:
                status = auth_resp[0].payload[0] if auth_resp[0].payload else None
                verdict = (
                    'VALID (00)' if status == 0
                    else f'INVALID (payload={status:02x})' if status is not None
                    else 'unknown'
                )
                print(f"  Auth response (CMD 0x11): {verdict}")
            else:
                print("  No auth ACK, continuing anyway...")
            await asyncio.sleep(AUTH_WAIT)

        for name in ['config_1', 'config_2', 'config_3']:
            frame = build_time_frame() if name == 'config_1' else KNOWN_FRAMES[name]
            try:
                await self.send_frame(frame, wait_for_response=1.0)
            except Exception as e:
                print(f"  {name} send failed ({e}); continuing to queries")
                break
            await asyncio.sleep(AUTH_WAIT)
        return True

    async def query_battery(self) -> dict:
        """Query battery using CMD 0x72 sub-cmd 0x02"""
        print("\n=== QUERY BATTERY ===")
        responses = await self.send_frame(KNOWN_FRAMES['query_battery'], wait_for_response=3.0)
        battery_data = {}
        for frame in responses:
            if frame.cmd == 0x73:
                parsed = parse_battery_response(frame)
                battery_data.update(parsed)
                print(f"  RAW: {frame.to_bytes().hex()}")
                print(f"  Parsed: {parsed}")
        return battery_data

    async def query_all_subcmds(self) -> dict:
        """Query all CMD 0x72 sub-commands"""
        print("\n=== QUERY ALL SUB-COMMANDS ===")
        all_data = {}
        for subcmd in [0x01, 0x02, 0x03, 0x04]:
            frame_key = f'query_{subcmd:02X}'
            if frame_key in KNOWN_FRAMES:
                responses = await self.send_frame(KNOWN_FRAMES[frame_key], wait_for_response=2.0)
                for frame in responses:
                    if frame.cmd == 0x73:
                        parsed = parse_battery_response(frame)
                        all_data[f'subcmd_{subcmd:02X}'] = parsed
                        print(f"  RAW [{frame_key}]: {frame.to_bytes().hex()}")
                        print(f"  Parsed: {parsed}")
                        await asyncio.sleep(0.3)
        return all_data

    async def query_firmware(self) -> dict:
        """Query firmware versions"""
        print("\n=== QUERY FIRMWARE ===")
        responses = await self.send_frame(KNOWN_FRAMES['query_firmware'], wait_for_response=3.0)
        for frame in responses:
            if frame.cmd == 0x51:
                parsed = parse_firmware_response(frame)
                print(f"  RAW: {frame.to_bytes().hex()}")
                print(f"  Parsed: {parsed}")
                return parsed
        return {}

    async def monitor_battery_realtime(self, duration: int = 60, interval: float = 1.0):
        """Monitor battery in real-time"""
        print(f"\n=== REAL-TIME BATTERY MONITOR ({duration}s, every {interval}s) ===")
        print("Press Ctrl+C to stop\n")
        start_time = asyncio.get_event_loop().time()
        readings = []
        try:
            while asyncio.get_event_loop().time() - start_time < duration:
                responses = await self.send_frame(KNOWN_FRAMES['query_battery'], wait_for_response=2.0)
                for frame in responses:
                    if frame.cmd == 0x73:
                        parsed = parse_battery_response(frame)
                        soc_reported = parsed.get('soc_percent_reported', 'N/A')
                        soc_resting = parsed.get('soc_percent_estimated_resting', 'N/A')
                        soc_charging = parsed.get('soc_percent_estimated_charging', 'N/A')
                        pack_v = parsed.get('pack_voltage', 'N/A')
                        cells = parsed.get('cell_voltages', 'N/A')
                        avg_cell = parsed.get('avg_cell_voltage', 'N/A')
                        is_charging = parsed.get('is_charging', False)
                        cable_connected = parsed.get('cable_connected', False)
                        actual_current_raw = parsed.get('charge_current_actual_raw', 'N/A')
                        reading = {
                            'timestamp': asyncio.get_event_loop().time(),
                            'soc_reported': soc_reported,
                            'soc_resting': soc_resting,
                            'soc_charging': soc_charging,
                            'pack_v': pack_v,
                            'avg_cell': avg_cell,
                            'charging': is_charging,
                            'cable_connected': cable_connected,
                            'current_raw': actual_current_raw
                        }
                        readings.append(reading)
                        charge_str = "⚡ CHARGING" if is_charging else "🔋 RESTING"
                        print(f"[{asyncio.get_event_loop().time():.1f}] {charge_str} | "
                              f"Reported: {soc_reported}% | "
                              f"Est.Rest: {soc_resting}% | Est.Chg: {soc_charging}% | "
                              f"Pack: {pack_v}V | AvgCell: {avg_cell:.3f}V | "
                              f"Cable: {cable_connected} | CurrRaw: {actual_current_raw}")
                        print(f"  RAW: {frame.to_bytes().hex()}")
                if len(readings) > 0:
                    responses = await self.send_frame(KNOWN_FRAMES['query_04'], wait_for_response=1.0)
                    for frame in responses:
                        if frame.cmd == 0x73:
                            parsed = parse_battery_response(frame)
                            charge_raw = parsed.get('charge_current_actual_raw', 'N/A')
                            cable = parsed.get('cable_connected', False)
                            charging = parsed.get('is_charging', False)
                            print(f"  Charge: cable={cable} active={charging} current_raw={charge_raw}")
                await asyncio.sleep(interval)
        except KeyboardInterrupt:
            print("\n\nMonitoring stopped by user")
        if readings:
            print("\n=== SUMMARY ===")
            for r in readings:
                print(f"  {r['timestamp']:.1f}: Reported={r['soc_reported']}% "
                      f"Rest={r['soc_resting']}% Chg={r['soc_charging']}% "
                      f"Pack={r['pack_v']}V Cell={r['avg_cell']:.3f}V")
        return readings

    async def watch_config_frames(self, duration: int = 30):
        """
        Watch for config frames from the bike (0x10, 0x11, 0x14, 0x18, 0x19, 0x82, etc.)
        Useful for learning what the bike sends during mode changes.
        """
        print(f"\n=== CONFIG FRAME WATCHER ({duration}s) ===")
        print("Watching for incoming config frames from bike...")
        print("Tip: Change a setting on the bike display (assist, class, etc.)")
        print("      and watch what frames the bike sends in response.\n")
        print(f"Press Ctrl+C to stop\n")
        start_time = asyncio.get_event_loop().time()
        try:
            while asyncio.get_event_loop().time() - start_time < duration:
                # Wait for next frame with timeout
                try:
                    frame = await asyncio.wait_for(self.notification_queue.get(), timeout=0.5)
                    cmd_name = CA85_COMMANDS.get(frame.cmd, f'0x{frame.cmd:02X}')
                    payload = frame.payload.hex()
                    print(f"[{asyncio.get_event_loop().time():.2f}] SCREEN: {cmd_name} payload={payload}")
                except asyncio.TimeoutError:
                    # No frame yet, just show elapsed time
                    elapsed = asyncio.get_event_loop().time() - start_time
                    if elapsed % 5 < 0.5:
                        print(f"[{elapsed:.0f}s] Waiting for config frames...")
        except KeyboardInterrupt:
            print("\n\nWatch stopped by user")
        return self.response_frames

    async def send_config(self, config_name: str) -> list[VelotricFrame]:
        """
        Send a config frame to the bike (phone -> bike)
        Use KNOWN_FRAMES for pre-captured frames, or build custom ones.
        """
        if config_name not in KNOWN_FRAMES:
            print(f"  ERROR: Unknown config frame: {config_name}")
            print(f"  Available: {list(KNOWN_FRAMES.keys())}")
            return []

        frame_bytes = KNOWN_FRAMES[config_name]
        print(f"\n=== SEND CONFIG: {config_name} ===")
        print(f"  Payload: {frame_bytes.hex()}")
        responses = await self.send_frame(frame_bytes, wait_for_response=2.0)
        return responses

    async def send_mode_command(self, mode_name: str) -> list[VelotricFrame]:
        """
        Send a mode change command to the bike.
        These are guesses based on btsnoop analysis - may need adjustment.
        """
        print(f"\n=== SEND MODE: {mode_name} ===")
        for payload_hex, frame_bytes in [
            ('8200320c', bytes.fromhex('CA 85 82 00 32 0C')),
        ]:
            print(f"  Sending: {frame_bytes.hex()}")
            responses = await self.send_frame(frame_bytes, wait_for_response=2.0)
            for frame in responses:
                cmd_name = CA85_COMMANDS.get(frame.cmd, f'0x{frame.cmd:02X}')
                print(f"  Bike response: {cmd_name} payload={frame.payload.hex()}")
            return responses
        return []

    async def send_custom_frame(self, frame_bytes: bytes) -> list[VelotricFrame]:
        """Send a custom frame (user builds it from btsnoop analysis)"""
        print(f"\n=== SEND CUSTOM FRAME: {frame_bytes.hex()} ===")
        return await self.send_frame(frame_bytes, wait_for_response=2.0)


# ============================================================
# SCANNER
# ============================================================

async def find_device() -> Optional[str]:
    """Find Velotric device by name or MAC"""
    if TARGET_MAC:
        return TARGET_MAC

    print(f"Scanning for '{TARGET_NAME}'...")
    devices = await BleakScanner.discover(timeout=10.0, return_adv=True)
    for d, adv in devices.values():
        if d.name and TARGET_NAME in d.name:
            print(f"Found: {d.name} [{d.address}]")
            print(f"  RSSI: {adv.rssi}")
            return d.address
    print("Device not found!")
    return None


# ============================================================
# MAIN
# ============================================================

async def main():
    global TARGET_MAC, PAIRING_PASSKEY

    # Parse arguments
    args = sys.argv[1:]

    # Check for special arguments
    mode = 'normal'  # normal, watch, send, custom, poweroff
    poweroff_full = False
    target_mac = None
    qr_code = None
    watch_duration = 30
    send_config = None
    send_mode = None
    send_custom = None
    auth_override = None

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == '--watch':
            mode = 'watch'
            if i + 1 < len(args) and args[i+1].isdigit():
                watch_duration = int(args[i+1])
            i += 1
        elif arg == '--send':
            mode = 'send'
            if i + 1 < len(args):
                send_config = args[i+1]
            i += 1
        elif arg.startswith('--send-'):
            mode = 'send'
            send_config = arg
            send_config = send_config.replace('--send-', '').lower()
        elif arg.startswith('--mode-'):
            mode = 'send'
            send_mode = arg.replace('--mode-', '').lower()
        elif arg == '--auth-frame':
            if i + 1 < len(args):
                auth_override = args[i+1]
            i += 1
        elif arg == '--power-off':
            # Probe: 0x5b is the command the app sends to end an OTA
            # (responseUpdateResult, empty payload) — the bike then powers
            # down/reboots. Test whether it works standalone.
            mode = 'poweroff'
            if i + 1 < len(args) and args[i+1] == 'full':
                poweroff_full = True  # also send 0x56 finish first, like the app
                i += 1
        elif arg == '--custom':
            mode = 'custom'
            if i + 1 < len(args):
                send_custom = args[i+1]
            i += 1
        elif arg == '--qr':
            mode = 'normal'
            if i + 1 < len(args):
                qr_code = args[i+1]
            i += 1
        elif arg == '--mac':
            mode = 'normal'
            if i + 1 < len(args):
                target_mac = args[i+1]
            i += 1
        elif arg.startswith('--custom-'):
            mode = 'custom'
            send_custom = arg.replace('--custom-', '', 1)
        elif not arg.startswith('-'):
            target_mac = arg
        i += 1

    # Resolve target (explicit --mac / positional wins over QR)
    if target_mac:
        TARGET_MAC = target_mac.upper()
    elif qr_code:
        parts = qr_code.split("##")
        if len(parts) == 3:
            serial, mac, bind_key_hex = parts
            bind_key = bytes.fromhex(bind_key_hex)
            TARGET_MAC = mac.upper()
            print(f"QR Serial: {serial}")
            print(f"QR MAC: {mac}")
            print(f"QR Binding key: {bind_key.hex()}")

    mac = TARGET_MAC or await find_device()
    if not mac:
        print("ERROR: Could not find device")
        return 1

    ble = VelotricBLE(mac, bind_key if 'bind_key' in dir() else None)
    if auth_override:
        try:
            KNOWN_FRAMES['auth_challenge'] = bytes.fromhex(auth_override.replace(' ', ''))
            ble.auth_override_frame = KNOWN_FRAMES['auth_challenge']
            print(f"Using custom auth frame: {KNOWN_FRAMES['auth_challenge'].hex()}")
        except ValueError:
            print(f"ERROR: --auth-frame requires valid hex, got: {auth_override}")
            return 1

    try:
        if not await ble.connect():
            return 1

        await ble.enable_notifications()

        if mode == 'watch':
            await ble.watch_config_frames(watch_duration)
        elif mode == 'send':
            if send_config and send_config in KNOWN_FRAMES:
                await ble.send_config(send_config)
            elif send_mode:
                await ble.send_mode_command(send_mode)
            else:
                print("ERROR: --send requires a config name or mode")
        elif mode == 'custom':
            if send_custom:
                # User provides raw frame
                frame_bytes = bytes.fromhex(send_custom)
                await ble.send_custom_frame(frame_bytes)
            else:
                print("ERROR: --custom requires raw frame hex")
        elif mode == 'poweroff':
            await ble.run_auth_sequence()
            print("\n=== POWER-OFF PROBE: 0x5b (empty payload, app OTA-end cmd) ===")
            frame5b = _build_frame_bytes(0x5b, b'')
            print(f">>> {frame5b.hex()}")
            if poweroff_full:
                frame56 = _build_frame_bytes(0x56, bytes([174]))  # duration seconds, app sends 174
                print(f">>> 0x56 finish first (duration=174): {frame56.hex()}")
                await ble.send_frame(frame56, wait_for_response=20.0)
            await ble.send_frame(frame5b, wait_for_response=8.0)
            print("Sent. Watching notifications for 15s for last frames before power-off...")
            import time as _t
            await ble.watch_config_frames(15) if hasattr(ble, 'watch_config_frames') else await asyncio.sleep(15)
        else:
            # Normal mode
            await ble.run_auth_sequence()
            battery = await ble.query_battery()
            all_data = await ble.query_all_subcmds()
            firmware = await ble.query_firmware()

            print("\n=== BATTERY RESULT ===")
            soc_reported = battery.get('soc_percent_reported', 'unknown')
            soc_est_resting = battery.get('soc_percent_estimated_resting', 'unknown')
            soc_est_charging = battery.get('soc_percent_estimated_charging', 'unknown')
            avg_v = battery.get('avg_cell_voltage', 'unknown')
            print(f"Battery (reported): {soc_reported}%")
            print(f"Battery (estimated resting): {soc_est_resting}%")
            print(f"Battery (estimated charging): {soc_est_charging}%")
            print(f"Avg cell voltage: {avg_v:.3f}V")
            print(f"Pack voltage: {battery.get('pack_voltage', 'unknown')}V")
            print(f"Cell voltages: {battery.get('cell_voltages', 'unknown')}")

            charge = all_data.get('subcmd_04', {})
            if charge:
                if charge.get('is_charging'):
                    print(f"Charging: YES (cable connected)")
                    print(f"  Max current: {charge.get('charge_current_max_ma', 'unknown')} mA")
                    print(f"  Actual current raw: {charge.get('charge_current_actual_raw', 'unknown')}")
                else:
                    cable = charge.get('cable_connected', False)
                    print(f"Charging: NO (cable connected: {cable})")
                    print(f"  Max current capacity: {charge.get('charge_current_max_ma', 'unknown')} mA")

            ride = all_data.get('subcmd_01', {})
            if ride:
                print(f"Trip distance (trip meter): {ride.get('trip_distance_km', 'unknown'):.3f} km")

            fw = firmware.get('firmware_strings', [])
            if fw:
                print("Firmware:")
                fw_map = {
                    'SWDP': 'Display',
                    'SWMC': 'Motor Controller',
                    'SWBL': 'Battery (BMS)',
                    'SWBE': 'Bluetooth',
                    'SWUI': 'UI Display',
                    'SWFM': 'Firmware Manager',
                }
                for f in fw:
                    for prefix, label in fw_map.items():
                        if prefix in f:
                            version = f.split('V')[-1] if 'V' in f else 'unknown'
                            print(f"  {label}: V{version}")
                            break
                    else:
                        clean = f.replace('\x01', '').replace('\x02', ' | ').replace('\x03', ' | ')
                        print(f"  {clean}")

    finally:
        await ble.disconnect()

    return 0


if __name__ == '__main__':
    try:
        exit_code = asyncio.run(main())
        sys.exit(exit_code)
    except KeyboardInterrupt:
        print("\nInterrupted")
        sys.exit(130)
