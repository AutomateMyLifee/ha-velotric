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
    build_auth_challenge_frame,
    CMD_QUERY, QUERY_BATTERY, QUERY_RIDING, QUERY_BATTERY_DETAIL, QUERY_CHARGE,
    CMD_FIRMWARE, CMD_FIRMWARE_RESP,
    CMD_RIDING_STREAM_ACK, CMD_RIDING_STREAM_DATA,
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
        # v0.4.0: raw BLE frame logging toggle (mirrors the config option)
        self.log_raw_frames = False
        # v0.4.4: one-shot diagnostic proving notifications reach this handler
        self._first_notification_seen = False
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
        if not self._first_notification_seen:
            self._first_notification_seen = True
            _LOGGER.info(
                "First BLE notification received; raw frame logging is %s",
                "ON" if self.log_raw_frames else "OFF",
            )
        if self.log_raw_frames:
            # WARNING level: custom integrations log at INFO by default,
            # but the HA default logger config hides INFO unless the
            # integration logger is raised. WARNING always shows.
            _LOGGER.warning("RX frame: %s", bytes(data).hex().upper())
        frames = VelotricFrame.parse(bytes(data))
        for frame in frames:
            if self._notification_callback:
                task = asyncio.create_task(self._notification_callback(frame))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
            # v0.4.9: 0x75/0x76 must be queued too — the riding stream
            # (trip/calories) collects them via send_frame like any query.
            if frame.cmd in (CMD_AUTH_ACK, CMD_RESPONSE, 0x19, 0x83, 0x73, 0x51, 0x81, 0x15, 0x71, 0xA1, 0xA2, 0xA5, 0xA6, 0xAD, 0x7C, 0x7D, CMD_RIDING_STREAM_ACK, CMD_RIDING_STREAM_DATA):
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

        if self.log_raw_frames:
            _LOGGER.warning("TX frame: %s", frame_bytes.hex().upper())
        else:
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
        """Run the authentication sequence.

        Every frame waits only for its expected reply (auth ACK for the
        0x10 challenges, 0x15 for the time frame, 0x19/0x83 for the
        config frames) instead of burning the full response timeout on
        each frame. A challenge the bike rejects (ACK payload 01 = the
        codebook table entry was not recognised) is regenerated and
        retried; after repeated invalid ACKs the bike drops the
        connection on the next config write, so give up by then instead
        of failing later with a confusing "no valid responses".
        """
        expected_ack = {
            CMD_AUTH_CHALLENGE: CMD_AUTH_ACK,  # 0x10 -> 0x11
            0x14: 0x15,  # time set -> time ACK
            0x18: 0x19,  # config1 -> bike status
            0x82: 0x83,  # config3 -> bike status
        }
        for i, frame in enumerate(self._auth_frames):
            _LOGGER.debug("Auth frame %d: %s", i, frame.hex())
            cmd = frame[2] if len(frame) > 2 else None
            stop = expected_ack.get(cmd)
            attempt = 0
            while True:
                responses = await self.send_frame(
                    frame, wait_for_response=2.0, stop_on_cmd=stop
                )
                _LOGGER.debug("Auth frame %d responses: %d frames", i, len(responses))
                for r in responses:
                    _LOGGER.debug("  Response: %s", r)
                ack_frames = [f for f in responses if f.cmd == CMD_AUTH_ACK]
                if not ack_frames:
                    _LOGGER.info("Auth frame %d ACK not received, continuing", i)
                    break
                if cmd != CMD_AUTH_CHALLENGE:
                    break
                verdict = ack_frames[0].payload[0] if ack_frames[0].payload else None
                _LOGGER.info(
                    "Auth challenge %d verdict payload=%s (00=valid, 01=invalid)",
                    i,
                    verdict,
                )
                if verdict != 0x01:
                    break
                attempt += 1
                if attempt > 2:
                    _LOGGER.warning(
                        "Auth challenge %d rejected by bike 3 times (codebook "
                        "table entry not recognised); aborting auth",
                        i,
                    )
                    return False
                _LOGGER.info(
                    "Regenerating auth challenge %d and retrying (%d/2)", i, attempt
                )
                frame = build_auth_challenge_frame()
                self._auth_frames[i] = frame
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.3)
        return True

    async def query(self, query_name: str) -> List[VelotricFrame]:
        """Send a query and return responses."""
        frame = self._query_frames.get(query_name)
        if not frame:
            return []
        return await self.send_frame(frame, wait_for_response=3.0)

    async def riding_stream(self, listen: float = 1.5) -> List[VelotricFrame]:
        """Burst-collect the 0x76 riding-dashboard stream.

        Sends 74 01 (bike starts pushing 55-byte 0x76 frames ~2x/s),
        listens briefly, then sends 74 00 to stop the stream. Returns
        only the collected 0x76 frames.
        """
        start = self._query_frames.get("riding_stream_start")
        stop = self._query_frames.get("riding_stream_stop")
        if not start or not stop:
            return []
        frames = await self.send_frame(start, wait_for_response=listen)
        try:
            await self.send_frame(stop, wait_for_response=0.3)
        except Exception:  # noqa: BLE002 - stop is best-effort
            pass
        return [f for f in frames if f.cmd == 0x76]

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
        if len(data) >= 30:
            # v0.4.0: fully decoded riding frame (ble_frames.md lines 198-228)
            result['speed_kmh'] = data[0]
            result['cadence_rpm'] = data[5]
            result['controller_temp_f'] = data[6]
            result['motor_temp_f'] = data[7]
            result['speed_limit_kmh'] = data[8]
            result['lights_on'] = data[9]
            result['power_output_mode'] = data[10]
            result['assist_level'] = data[11]
            # Pedal power (W) at 12-13, power source at 14, throttle at 15-16, brake at 17
            result['pedal_power_w'] = (data[12] << 8) | data[13]
            result['power_source'] = data[14]
            result['throttle_raw'] = (data[15] << 8) | data[16]
            result['brake'] = data[17]
            # Battery bus current (mA, signed) at 18-19, voltage (mV) at 20-21
            batt_current_raw = (data[18] << 8) | data[19]
            if batt_current_raw >= 0x8000:
                batt_current_raw -= 0x10000  # convert to signed
            result['battery_bus_current_ma'] = batt_current_raw
            result['battery_bus_voltage_mv'] = (data[20] << 8) | data[21]
            # Controller bus current (mA, signed) at 22-23, voltage (mV) at 24-25, power (W) at 26-27
            ctrl_current_raw = (data[22] << 8) | data[23]
            if ctrl_current_raw >= 0x8000:
                ctrl_current_raw -= 0x10000
            result['controller_bus_current_ma'] = ctrl_current_raw
            result['controller_bus_voltage_mv'] = (data[24] << 8) | data[25]
            result['controller_power_w'] = (data[26] << 8) | data[27]
            result['display_bus_voltage_mv'] = (data[28] << 8) | data[29]
        result['raw'] = data.hex()

    elif sub_cmd == 0x02:  # Battery main info
        result['type'] = 'battery_main'
        if len(data) >= 14:
            # v0.4.0: d[9] is SOH (health %), not reported SOC (ble_frames.md line 145)
            result['soh_percent'] = data[9]
            # Battery temp: ASCII decimal ×0.1 °C at d[10-12] (e.g. "778" =
            # 77.8 °C; raw value is Celsius — user-confirmed, was mislabelled °F)
            if len(data) >= 13:
                try:
                    temp_str = data[10:13].decode('ascii', errors='ignore')
                    result['battery_temp_c'] = float(temp_str) / 10.0
                except (ValueError, UnicodeDecodeError):
                    pass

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

        # v0.4.0: additional fields from ble_frames.md lines 134-143
        if len(data) >= 10:
            # Remaining capacity (mAh) at d[2-3], big-endian u16
            result['remaining_capacity_mah'] = (data[2] << 8) | data[3]
            # Max discharge current: d[4-5] BE u16, units unconfirmed (500 → 50.0 A or 500 W?)
            max_discharge_raw = (data[4] << 8) | data[5]
            # Assume 500 = 50.0 A (divide by 10)
            result['max_discharge_current_a'] = max_discharge_raw / 10.0 if max_discharge_raw > 0 else None
            # Charge time remaining (seconds) at d[6], 0 when not charging
            result['charge_time_remaining_s'] = data[6] if data[6] > 0 else None
            # Charge cycles (u8) at d[7] — app model ReceiveWorkDataModel02
            # ("主电循环次数") reads data[7]; P1 capture had d[7]=d[8]=0 with
            # SOH at d[9] (tail shifted +1 vs the app's expectation). If this
            # reads stuck at 0 the real byte may be d[8].
            # Battery current (mA, signed) at d[0-1], big-endian i16
            batt_current_raw = (data[0] << 8) | data[1]
            if batt_current_raw >= 0x8000:
                batt_current_raw -= 0x10000
            result['battery_current_ma'] = batt_current_raw
        result['raw'] = data.hex()

    elif sub_cmd == 0x03:  # Battery detail
        result['type'] = 'battery_detail'
        # v0.4.0: fully decoded from ble_frames.md lines 149-162 (all u8 fields, P1 matches app model exactly)
        if len(data) >= 16:
            result['system_fault_code'] = data[0]
            result['system_warning_code'] = data[1]
            result['motor_temp_f'] = data[2]
            result['controller_temp_f'] = data[3]
            result['cell_temp_1_f'] = data[4]
            result['cell_temp_2_f'] = data[5]
            result['cell_temp_3_f'] = data[6] if data[6] != 255 else None  # 255 = N/A
            result['mos_temp_f'] = data[7]
            # Flags at d[8-14]: overvolt, undervolt, main-capacity-low, backup-battery-low, water-ingress, illegal-movement, controller-low-volt-protection
            # All observed as 0 in captures; parse but don't expose as sensors yet
            # d[15] is constant 1, unlabeled
        result['raw'] = data.hex()

    elif sub_cmd == 0x04:  # Charge status
        # v0.4.0: reinterpretation from ble_frames.md line 164-166:
        # - data[2..3] = fault/warning codes (not charge state)
        # - data[14] = actual charge current (raw, not confirmed units)
        # - data[15] = controller temp °F
        # - "2170" constant was wheel circumference (mm), not max charge current
        # - Actual taper charge current remains not exposed in any frame

        cable_connected = False
        charge_active = False
        if len(data) >= 3:
            # Keep existing logic for regression safety (data[1]=0x01, data[2]=0x04)
            cable_connected = data[1] == 0x01
            charge_active = data[2] == 0x04
            # New: parse fault/warning codes (supersedes charge_state_raw interpretation)
            result['fault_code'] = data[2]
            result['warning_code'] = data[3] if len(data) > 3 else 0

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
        # Keep existing max_current_ma for backward compat (charge time model uses it)
        # but note: this was wheel circumference, not actual charge current
        result['charge_current_max_ma'] = 2170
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

def parse_riding_stream_frame(frame: VelotricFrame) -> Dict[str, Any]:
    """Parse a 0x76 riding-dashboard frame (55-byte payload).

    Offsets verified on hardware 2026-12-27 against the bike display:
    payload u16@6 = trip distance in whole km (display TRIP 221.1 -> 221;
    the frame carries no decimal), byte 17 = battery %, u16@18 = calories
    in kcal (display 2936 -> 0x0B78). The Android app parses the same
    frame in ReceiveRidingDataModel (当次里程/卡路里 fields). Remaining
    offsets (speeds, trip time, HR) are not yet confirmed.
    """
    if frame.cmd != 0x76 or len(frame.payload) < 23:
        return {}
    d = frame.payload
    return {
        "trip_km": int.from_bytes(d[6:8], "big"),
        "battery_pct": d[17],
        "calories": int.from_bytes(d[18:20], "big"),
        # u16@21 in 0.1 kg units (display 71.1 kg -> 0x02C7 = 711);
        # the app's ReceiveRidingDataModel carries the same field (二氧化碳).
        "co2_saved_kg": round(int.from_bytes(d[21:23], "big") / 10.0, 1),
        "raw": d.hex(),
    }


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
        # Estimated range for the CURRENT assist mode (BE u16 km,
        # data[1:3]); 65535 = no estimate. The bike only reports range
        # for the active mode — it updates after an assist change.
        range_raw = int.from_bytes(data[1:3], 'big')
        result['range_km'] = range_raw if 0 < range_raw < 0xFFFF else None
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
        # Speed limits (km/h): class1 pedal, class2 throttle/pedal,
        # class3 pedal — from a4 [1A,class,...] writes: X lands in d[39],
        # Y in d[40], and the bike's single class-2 limit display (d[13])
        # tracks Y. Class 2: X=throttle, Y=pedal (labels were swapped in
        # v0.4.1 and earlier; capture-verified fix).
        result['speed_class1_pedal_kmh'] = data[37] if len(data) > 37 else None
        result['speed_class2_throttle_kmh'] = data[39] if len(data) > 39 else None
        result['speed_class2_pedal_kmh'] = data[40] if len(data) > 40 else None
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
    p3 is the bike's estimated range (km) for that mode at its current
    torque/assistance settings — capture-validated: the p3 values (80,
    45, 37, 34 km) match the 0x71 d[1:3] range reported while each
    mode was active.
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
            "range_km": p[i + 5] if p[i + 5] not in (0, 0xFF) else None,
        })
    return {"entries": entries, "raw": p.hex()}
