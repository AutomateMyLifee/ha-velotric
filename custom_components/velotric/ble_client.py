"""BLE client for Velotric E-Bike communication."""

import asyncio
import logging
from typing import Optional, Callable, Awaitable, List, Dict, Any

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    establish_connection,
    close_stale_connections_by_address,
)
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import (
    SERVICE_UUID, WRITE_UUID, NOTIFY_UUID, CCCD_UUID,
    FRAME_HEADER, FRAME_TERMINATOR,
    CMD_AUTH_CHALLENGE, CMD_AUTH_ACK, CMD_RESPONSE,
    CMD_QUERY, QUERY_BATTERY, QUERY_RIDING, QUERY_BATTERY_DETAIL, QUERY_CHARGE,
    CMD_FIRMWARE, CMD_FIRMWARE_RESP,
    AUTH_FRAMES_BASE, AUTH_FRAMES, QUERY_FRAMES,
)

_LOGGER = logging.getLogger(__name__)


class VelotricFrame:
    """Velotric BLE frame parser/builder."""

    HEADER = FRAME_HEADER
    TERMINATOR = 0x0C

    def __init__(self, cmd: int, seq: int, payload: bytes, checksum: int):
        self.cmd = cmd
        self.seq = seq
        self.payload = payload
        self.checksum = checksum

    @classmethod
    def parse(cls, data: bytes) -> List['VelotricFrame']:
        """Parse one or more frames from notification data.

        In bike->phone frames the seq byte is the payload length, so the
        total frame length is seq + 6. Frames are validated by terminator
        and checksum (XOR of cmd+seq+payload, XOR 0xB0); a scan fallback
        handles any frame that does not fit the length rule. This avoids
        truncating at 0x0C bytes that occur inside payloads.
        """
        frames = []
        i = 0
        n = len(data)
        while i + 3 < n:
            if data[i] != 0xCA or data[i + 1] != 0x85:
                i += 1
                continue
            cmd = data[i + 2]
            seq = data[i + 3]
            end = i + seq + 6
            frame = None
            if end <= n and data[end - 1] == 0x0C:
                payload = data[i + 4:i + 4 + seq]
                checksum = data[i + 4 + seq]
                x = 0xB0 ^ cmd ^ seq
                for b in payload:
                    x ^= b
                if x == checksum:
                    frame = cls(cmd, seq, payload, checksum)
            if frame is None:
                # Fallback: scan for a terminator followed by next header/end
                j = i + 4
                while j < n:
                    if data[j] == 0x0C and (j + 1 == n or data[j + 1] == 0xCA):
                        payload = data[i + 4:j - 1]
                        checksum = data[j - 1] if j - 1 >= i + 4 else 0
                        x = 0xB0 ^ cmd ^ seq
                        for b in payload:
                            x ^= b
                        if x == checksum:
                            frame = cls(cmd, seq, payload, checksum)
                            end = j + 1
                        break
                    j += 1
            if frame is None:
                i += 1
                continue
            frames.append(frame)
            i = end
        return frames

    def to_bytes(self) -> bytes:
        return self.HEADER + bytes([self.cmd, self.seq]) + self.payload + bytes([self.checksum, self.TERMINATOR])

    def __repr__(self):
        return f"Frame(cmd=0x{self.cmd:02X}, seq=0x{self.seq:02X}, payload={self.payload.hex()}, chk=0x{self.checksum:02X})"


class VelotricBLEClient:
    """BLE client for Velotric E-Bike using HA Bluetooth integration."""

    def __init__(
        self,
        hass: HomeAssistant,
        mac: str,
        auth_frames: list[bytes] | None = None,
        query_frames: dict[str, bytes] | None = None,
    ):
        self.hass = hass
        self.mac = mac.upper()
        self.client: Optional[BleakClientWithServiceCache] = None
        self.write_char: Optional[BleakGATTCharacteristic] = None
        self.notify_char: Optional[BleakGATTCharacteristic] = None
        self.cccd_char: Optional[BleakGATTCharacteristic] = None
        self._notification_callback: Optional[Callable[[VelotricFrame], Awaitable[None]]] = None
        self._response_queue: asyncio.Queue = asyncio.Queue()
        # Keep strong references to notification-callback tasks so they are
        # not garbage-collected mid-flight and their exceptions surface.
        self._background_tasks: set = set()
        # Serialize all frame traffic: without this, a poll query can
        # drain the response queue while a write handshake is in
        # flight and eat its ack (setting applied but reported failed).
        self._io_lock = asyncio.Lock()
        self._seq = 1
        self._connected = False
        self._auth_frames = auth_frames if auth_frames is not None else AUTH_FRAMES
        self._query_frames = query_frames if query_frames is not None else QUERY_FRAMES

    def set_notification_callback(self, callback: Callable[[VelotricFrame], Awaitable[None]]):
        self._notification_callback = callback

    async def connect(self) -> bool:
        """Connect to the bike using HA's Bluetooth integration."""
        try:
            # Close any stale connections first
            await close_stale_connections_by_address(self.mac)

            # Resolve device through HA Bluetooth (works with ESPHome proxies)
            device = bluetooth.async_ble_device_from_address(
                self.hass, self.mac, connectable=True
            )
            if device is None:
                _LOGGER.debug("Device %s not found in HA Bluetooth cache, will retry connection", self.mac)
                return False

            # Establish connection with retry logic
            self.client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                self.mac,
                timeout=10.0,
                use_services_cache=False,
            )

            # Find our characteristics
            for service in self.client.services:
                for char in service.characteristics:
                    uuid_lower = char.uuid.lower()
                    if uuid_lower == WRITE_UUID.lower():
                        self.write_char = char
                    elif uuid_lower == NOTIFY_UUID.lower():
                        self.notify_char = char
                    elif uuid_lower == CCCD_UUID.lower():
                        self.cccd_char = char

            if not self.write_char or not self.notify_char:
                _LOGGER.info("Required characteristics not found")
                await self.disconnect()
                return False

            # Enable notifications via CCCD
            if self.cccd_char:
                await self.client.write_gatt_char(self.cccd_char, b'\x01\x00', response=True)

            await self.client.start_notify(self.notify_char, self._handle_notification)
            self._connected = True
            _LOGGER.debug("Connected to Velotric bike %s", self.mac)
            return True

        except Exception as e:
            _LOGGER.info("Connection failed: %s", e)
            await self.disconnect()
            return False

    def _handle_notification(self, sender: BleakGATTCharacteristic, data: bytearray):
        """Handle incoming notifications."""
        frames = VelotricFrame.parse(bytes(data))
        for frame in frames:
            if self._notification_callback:
                task = asyncio.create_task(self._notification_callback(frame))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
            if frame.cmd in (CMD_AUTH_ACK, CMD_RESPONSE, 0x19, 0x83, 0x73, 0x51, 0x81, 0x15, 0x71, 0xA1, 0xA2, 0xA5, 0xA6, 0xAD, 0x7C, 0x7D):
                try:
                    self._response_queue.put_nowait(frame)
                except asyncio.QueueFull:
                    pass

    async def send_frame(
        self,
        frame_bytes: bytes,
        wait_for_response: float = 2.0,
        stop_on_cmd: int | None = None,
    ) -> List[VelotricFrame]:
        """Send a frame and collect responses, serialized with all
        other BLE traffic (polls and writes share one connection)."""
        async with self._io_lock:
            return await self._send_frame_inner(
                frame_bytes, wait_for_response, stop_on_cmd
            )

    async def _send_frame_inner(
        self,
        frame_bytes: bytes,
        wait_for_response: float = 2.0,
        stop_on_cmd: int | None = None,
    ) -> List[VelotricFrame]:
        """Send a frame and collect responses (caller holds _io_lock)."""
        if not self._connected or not self.client or not self.client.is_connected:
            _LOGGER.debug("Not connected, skipping frame send")
            return []

        # Discard stale responses from previous polls/connections so a late
        # frame cannot masquerade as a response to this query.
        while not self._response_queue.empty():
            try:
                self._response_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        _LOGGER.debug("WRITE: %s", frame_bytes.hex())
        try:
            await self.client.write_gatt_char(self.write_char, frame_bytes, response=True)
        except Exception as e:
            _LOGGER.info("Write failed: %s", e)
            self._connected = False
            return []

        responses = []
        deadline = asyncio.get_event_loop().time() + wait_for_response
        while asyncio.get_event_loop().time() < deadline:
            try:
                timeout = deadline - asyncio.get_event_loop().time()
                frame = await asyncio.wait_for(self._response_queue.get(), timeout=timeout)
                responses.append(frame)
                # Early exit when the expected ack arrives: handshake
                # confirms (a7) must follow a6/a2 immediately, as in the
                # app capture (~11 ms), not after the full timeout.
                if stop_on_cmd is not None and frame.cmd == stop_on_cmd:
                    break
            except asyncio.TimeoutError:
                break
        return responses

    def _next_seq(self) -> int:
        seq = self._seq
        self._seq = (self._seq + 1) & 0xFF
        return seq

    async def run_auth_sequence(self) -> bool:
        """Run the authentication sequence."""
        for i, frame in enumerate(self._auth_frames):
            _LOGGER.debug("Auth frame %d: %s", i, frame.hex())
            stop = CMD_AUTH_ACK if i < 2 else None
            responses = await self.send_frame(
                frame, wait_for_response=2.0, stop_on_cmd=stop
            )
            _LOGGER.debug("Auth frame %d responses: %d frames", i, len(responses))
            for r in responses:
                _LOGGER.debug("  Response: %s", r)
            ack_frames = [f for f in responses if f.cmd == CMD_AUTH_ACK]
            if ack_frames and i < 2:
                verdict = ack_frames[0].payload[0] if ack_frames[0].payload else None
                _LOGGER.info(
                    "Auth challenge %d verdict payload=%s (00=valid, 01=invalid)",
                    i,
                    verdict,
                )
                if verdict == 0x01:
                    # Bike explicitly rejected the binding key; further frames
                    # are pointless and the failure would only surface later
                    # as a confusing "no valid responses this poll".
                    _LOGGER.warning(
                        "Auth challenge %d rejected by bike (binding key invalid); aborting auth",
                        i,
                    )
                    return False
            elif not ack_frames:
                _LOGGER.info("Auth frame %d ACK not received, continuing", i)
            await asyncio.sleep(0.3)
        return True

    async def query(self, query_name: str) -> List[VelotricFrame]:
        """Send a query and return responses."""
        frame = self._query_frames.get(query_name)
        if not frame:
            return []
        return await self.send_frame(frame, wait_for_response=3.0)

    async def disconnect(self):
        if self.client and self.client.is_connected:
            try:
                if self.notify_char:
                    await self.client.stop_notify(self.notify_char)
            except Exception:
                pass
            await self.client.disconnect()
            self._connected = False
        self._connected = False
        # Drop queued responses from this connection so they cannot be
        # mistaken for responses on the next connection/poll.
        while not self._response_queue.empty():
            try:
                self._response_queue.get_nowait()
            except asyncio.QueueEmpty:
                break


# Voltage curves (fallback defaults, overridden by coordinator options)
CHARGING_CURVE = [
    (4.20, 100), (4.18, 98), (4.15, 95), (4.12, 93), (4.10, 90),
    (4.08, 87), (4.05, 83), (4.02, 78), (4.00, 74), (3.98, 70),
    (3.95, 66), (3.92, 62), (3.90, 58), (3.88, 54), (3.85, 48),
    (3.82, 44), (3.80, 40), (3.78, 36), (3.75, 32), (3.72, 27),
    (3.70, 22), (3.68, 18), (3.65, 14), (3.62, 10), (3.60, 7),
    (3.58, 5), (3.55, 3), (3.50, 2),
]

RESTING_CURVE = [
    (4.15, 100), (4.12, 97), (4.10, 93), (4.07, 89), (4.04, 85),
    (4.00, 78), (3.97, 74), (3.94, 70), (3.91, 66), (3.88, 61),
    (3.85, 56), (3.82, 50), (3.80, 45), (3.78, 41), (3.75, 35),
    (3.72, 30), (3.70, 25), (3.68, 21), (3.65, 17), (3.62, 13),
    (3.60, 10), (3.58, 7), (3.55, 5), (3.50, 3), (3.45, 1),
]


def estimate_soc_from_voltage(avg_cell_v: float, is_charging: bool) -> int:
    """Estimate SOC from average cell voltage using calibrated curves."""
    curve = CHARGING_CURVE if is_charging else RESTING_CURVE
    for voltage, soc in curve:
        if avg_cell_v >= voltage:
            return soc
    return 1


def parse_battery_response(frame: VelotricFrame) -> Dict[str, Any]:
    """Parse battery telemetry from CMD 0x73 response."""
    if frame.cmd != 0x73:
        return {"raw": frame.payload.hex()}

    sub_cmd = frame.payload[0]
    data = frame.payload[1:]
    result = {"sub_cmd": sub_cmd}

    if sub_cmd == 0x01:  # Riding data
        result['type'] = 'riding_data'
        if len(data) >= 8:
            trip_m = (data[6] << 8) | data[7]
            result['trip_distance_m'] = trip_m
            result['trip_distance_km'] = trip_m / 1000.0
        result['raw'] = data.hex()

    elif sub_cmd == 0x02:  # Battery main info
        result['type'] = 'battery_main'
        if len(data) >= 14:
            result['soc_percent_reported'] = data[9]
            result['soc_percent_reported_alt'] = data[10]

            if len(data) >= 33:
                cell_mv = []
                for i in range(10):
                    offset = 13 + i * 2
                    if offset + 1 < len(data):
                        # BIG-endian: high byte first; data is big-endian (confirmed from capture)
                        mv = (data[offset] << 8) | data[offset + 1]
                        cell_mv.append(mv)
                result['cell_voltages_mv'] = cell_mv
                result['cell_voltages'] = [mv / 1000.0 for mv in cell_mv]
                result['pack_voltage'] = sum(cell_mv) / 1000.0
                avg_cell_v = sum(cell_mv) / 10 / 1000.0
                result['avg_cell_voltage'] = avg_cell_v

                # Validate readings: skip 0V, high/low outliers, and implausible avg/pack
                # Cell voltage must be > 2V and < 5V; pack must be > 20V and < 50V
                valid_cells = [v for v in cell_mv if 2000.0 <= v <= 5000.0]
                if len(valid_cells) >= 10:
                    valid_avg_mv = sum(valid_cells) / 10.0
                    valid_pack_mv = sum(valid_cells)
                    if 2000.0 < valid_avg_mv < 5000.0 and 20000.0 < valid_pack_mv < 50000.0:
                        result['valid_battery_reading'] = True
                    else:
                        result['valid_battery_reading'] = False
                else:
                    result['valid_battery_reading'] = False

                # Only estimate SOC when the reading is valid
                if result.get('valid_battery_reading'):
                    result['soc_percent_estimated_resting'] = estimate_soc_from_voltage(avg_cell_v, False)
                    result['soc_percent_estimated_charging'] = estimate_soc_from_voltage(avg_cell_v, True)

            if len(data) >= 14:
                result['cell_voltages_str'] = data[11:14].decode('ascii', errors='ignore')
        result['raw'] = data.hex()

    elif sub_cmd == 0x03:  # Battery detail
        result['type'] = 'battery_detail'
        if len(data) >= 6:
            result['pack_voltage_str'] = data[2:6].decode('ascii', errors='ignore')
        result['raw'] = data.hex()

    elif sub_cmd == 0x04:  # Charge status
        # Charger max current: every capture (0x73 sub 04) reports the stock
        # charger's 2170 mA and no other charger has been observed; until a
        # capture shows the real field offset, report the stock value rather
        # than run a scan that can only ever find 2170.
        max_current_ma = 2170

        cable_connected = False
        charge_active = False
        if len(data) >= 3:
            cable_connected = data[1] == 0x01
            charge_active = data[2] == 0x04

        actual_current_raw = None
        if len(data) >= 15:
            actual_current_raw = data[14]

        # Controller temperature (deg F): payload[16] (triplicated at
        # 16/18/19 in captures; matches decoded control-temp snapshots)
        temp_f = data[15] if len(data) > 15 else None
        result['controller_temp_f'] = temp_f if temp_f and 0 < temp_f <= 150 else None

        result['type'] = 'charge_status'
        result['cable_connected'] = cable_connected
        result['is_charging'] = charge_active
        result['charge_current_max_ma'] = max_current_ma
        result['charge_current_actual_raw'] = actual_current_raw
        result['charge_state_raw'] = data[2] if len(data) > 2 else 0
        result['raw'] = data.hex()

    return result


def parse_firmware_response(frame: VelotricFrame) -> Dict[str, Any]:
    """Parse firmware version response (CMD 0x51)."""
    if frame.cmd != 0x51:
        return {}
    try:
        text = frame.payload.decode('ascii', errors='ignore')
        import re
        parts = re.split(r'[\x01-\x08]', text)
        versions = [p for p in parts if p and any(c.isdigit() for c in p)]
        return {'firmware_strings': versions, 'raw': frame.payload.hex()}
    except Exception:  # pylint: disable=broad-except
        return {'raw': frame.payload.hex()}

def parse_status_response(frame: VelotricFrame) -> Dict[str, Any]:
    """Parse CMD 0x71 status response (sub 04 = long status frame).

    From captures/btsnoop_hci_full.log: data[18] is the real battery SOC %
    (tracks the bike display; the 0x73 sub02 SOC byte is always 100),
    data[20:24] is the odometer as big-endian u32 in 100 m units,
    data[0] is the assist mode index, data[59] is the class (1-3),
    data[13] is the current speed limit in km/h, data[12] is the
    auto-power-off timeout in minutes.
    """
    if frame.cmd != 0x71 or not frame.payload:
        return {}
    sub_cmd = frame.payload[0]
    data = frame.payload[1:]
    result = {"sub_cmd": sub_cmd, "raw": data.hex()}
    if sub_cmd == 0x04 and len(data) >= 24:
        soc = data[18]
        result['soc_actual'] = soc if 0 <= soc <= 100 else None
        result['odometer_km'] = round(int.from_bytes(data[20:24], 'big') / 10.0, 1)
        result['assist_mode'] = data[0]
        result['timeout_minutes'] = data[12]
        result['speed_limit_kmh'] = data[13]
        cls = data[59] if len(data) > 59 else None
        result['class_mode'] = cls if cls in (1, 2, 3) else None
        # Sensor swap mode: data[11] flips with a0 [0F,00,x] writes in
        # the capture (0=torque initial, 1=cadence); data[25] mirrors it.
        # (data[14] is the sensing/auto light — see below.)
        sensor_byte = data[11] if len(data) > 11 else None
        result['sensor_mode'] = {0: 'torque', 1: 'cadence'}.get(sensor_byte)
        # Sensing (auto) light: data[14] follows a4 [03,00,val] writes
        result['auto_light'] = (
            bool(data[14]) if len(data) > 14 and data[14] in (0, 1) else None
        )
        # Experience modes (1=slow, 2=smooth, 3=turbo) and throttle-sync
        # flags: best-correlated status bytes (hardware verification
        # pending — change on the bike display and compare).
        result['experience_riding'] = data[47] if len(data) > 47 else None
        result['experience_throttle'] = data[48] if len(data) > 48 else None
        result['throttle_sync_torque'] = (
            bool(data[24]) if len(data) > 24 and data[24] in (0, 1) else None
        )
        result['throttle_sync_cadence'] = (
            bool(data[28]) if len(data) > 28 and data[28] in (0, 1) else None
        )
        # Speed limits (km/h): class1 pedal, class2 pedal/throttle,
        # class3 pedal — correlated exactly with a4 [1A,class,...] writes.
        result['speed_class1_pedal_kmh'] = data[37] if len(data) > 37 else None
        result['speed_class2_pedal_kmh'] = data[39] if len(data) > 39 else None
        result['speed_class2_throttle_kmh'] = data[40] if len(data) > 40 else None
        result['speed_class3_pedal_kmh'] = data[43] if len(data) > 43 else None
        brightness = data[6] if len(data) > 6 else None
        result['brightness_level'] = (
            brightness if brightness is not None and 0 <= brightness <= 5 else None
        )
    return result


def parse_ride_tuning_response(frame: VelotricFrame) -> Dict[str, Any]:
    """Parse CMD 0x81 ride-tuning response.

    Payload is 5 entries x 6 bytes:
    [id][max_torque%][assistance%][assisted_start][00][p3]
    """
    if frame.cmd != 0x81:
        return {}
    entries = []
    p = frame.payload
    for i in range(0, len(p) - 5, 6):
        entries.append({
            "id": p[i],
            "max_torque": p[i + 1],
            "assistance": p[i + 2],
            "assisted_start": p[i + 3],
            "p3": p[i + 5],
        })
    return {"entries": entries, "raw": p.hex()}
