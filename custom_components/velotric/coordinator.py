"""Data update coordinator for Velotric E-Bike."""

import asyncio
import json
import logging
import time
from datetime import timedelta
from typing import Dict, Any, Optional, List

from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN, DEFAULT_POLL_INTERVAL, DEFAULT_VOLTAGE_SCALING,
    DEFAULT_CHARGING_CURVE, DEFAULT_IDLE_CURVE, CURVE_PRESETS, DEFAULT_CURVE_PRESET,
    CONF_POLL_INTERVAL, CONF_VOLTAGE_SCALING,
    CONF_CHARGING_CURVE, CONF_IDLE_CURVE, CONF_CURVE_PRESET,
    CONF_OFFLINE_TIMEOUT, DEFAULT_OFFLINE_TIMEOUT, CONF_CHARGE_CURRENT_A,
    CONF_SET_TIME, DEFAULT_SET_TIME,
    CONF_LOG_RAW_FRAMES, DEFAULT_LOG_RAW_FRAMES,
    AUTH_FRAMES_BASE, AUTH_FRAMES_EXTRA, QUERY_FRAMES, build_auth_frame_time_set, build_frame,
    build_auth_challenge_frame, SETTING_ITEM_PULSE_MODE,
)
from .ble_client import (
    VelotricBLEClient, VelotricFrame,
    parse_battery_response, parse_firmware_response,
    parse_status_response, parse_ride_tuning_response,
    parse_riding_stream_frame,
)

# Import bluetooth callback
try:
    from homeassistant.components.bluetooth import (
        async_register_callback,
        BluetoothServiceInfoBleak,
        BluetoothScanningMode,
    )
    BLUETOOTH_AVAILABLE = True
except ImportError:
    BLUETOOTH_AVAILABLE = False
    BluetoothServiceInfoBleak = None
    BluetoothScanningMode = None

_LOGGER = logging.getLogger(__name__)


class VelotricCoordinator(DataUpdateCoordinator):
    """Coordinator to manage Velotric E-Bike data updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        mac: str,
    ):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
            ),
        )
        self.entry = entry
        self.mac = mac
        self.voltage_scaling = entry.options.get(CONF_VOLTAGE_SCALING, DEFAULT_VOLTAGE_SCALING)
        self.offline_timeout = entry.options.get(CONF_OFFLINE_TIMEOUT, DEFAULT_OFFLINE_TIMEOUT)
        self.ble_client: Optional[VelotricBLEClient] = None
        self._connected = False
        self._last_successful_update: Optional[float] = None
        self._last_battery_data: Dict[str, Any] = {}
        self._last_riding_data: Dict[str, Any] = {}
        self._last_charge_data: Dict[str, Any] = {}
        self._last_battery_detail_data: Dict[str, Any] = {}
        # v0.4.6: bike-reported trip/calories from the 0x74/0x76 stream
        self._riding_stream_data: Optional[Dict[str, Any]] = None
        self._raw_riding_stream_frame: Optional[str] = None
        # v0.4.0: trip-meter baseline (odometer at first status fix of a
        # session) and raw-frame logging toggle mirror
        self._trip_base_odometer = None
        # v0.5.0: Pulse Mode has no identified readback byte in the 0x71
        # status frame, so the switch state is optimistic (last value we
        # successfully wrote to the bike; the a6 echo confirms delivery).
        self._pulse_mode_optimistic: Optional[bool] = None
        self.log_raw_frames = False
        self._firmware_data: Dict[str, Any] = {}
        self._last_status_data: Dict[str, Any] = {}
        self._ride_tuning_data: List[Dict[str, Any]] = []
        # Track firmware query time (only re-query after X minutes offline)
        self._firmware_last_updated: Optional[float] = None
        self._firmware_query_interval: int = 300  # 5 minutes
        # Raw frame data for diagnostics
        self._raw_battery_frame: Optional[str] = None
        self._raw_riding_frame: Optional[str] = None
        self._raw_charge_frame: Optional[str] = None
        self._raw_battery_detail_frame: Optional[str] = None
        self._raw_firmware_frame: Optional[str] = None
        self._raw_status_frame: Optional[str] = None
        self._charging_curve: List[List[float]] = []
        self._idle_curve: List[List[float]] = []
        self._update_curves()
        self._charge_current_persisted: bool = False
        # Bluetooth detection callback
        self._ble_callback_unsub = None
        # Serializes connection setup so concurrent callers (poll cycle vs
        # config flow) cannot create orphaned BLE clients
        self._setup_lock = asyncio.Lock()
        # Background initial-data fetch started by _async_setup; the first
        # poll awaits it instead of racing it on the BLE response queue.
        self._initial_fetch_task: Optional[asyncio.Task] = None

    async def async_register_ble_callback(self):
        """Register Bluetooth callback to detect bike advertisements."""
        if not BLUETOOTH_AVAILABLE:
            _LOGGER.debug("Bluetooth module not available, skipping BLE callback registration")
            return
        
        def _ble_callback(service_info: BluetoothServiceInfoBleak, change_type):
            """Handle Bluetooth advertisement detection.

            When the bike advertises while we consider it offline, ask the
            coordinator to refresh; the normal poll path performs the
            connection/auth, and HA debounces refresh requests.
            """
            if service_info.device.address.upper() != self.mac.upper():
                return
            if self.is_online:
                return
            _LOGGER.debug(
                "Velotric bike %s detected via Bluetooth advertisement (RSSI: %s)",
                self.mac, service_info.rssi,
            )
            self.hass.loop.call_soon_threadsafe(
                lambda: self.hass.async_create_task(self.async_request_refresh())
            )

        self._ble_callback_unsub = async_register_callback(
            self.hass,
            _ble_callback,
            {"address": self.mac.upper(), "connectable": True},
            BluetoothScanningMode.ACTIVE,
        )
        _LOGGER.debug("Registered Bluetooth callback for %s", self.mac)

    def _update_curves(self):
        """Update curves from config entry options."""
        def _coerce_curve(value):
            """Options may hold curves as JSON strings (options form) or
            lists (calibration); return the list form or None."""
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except (json.JSONDecodeError, TypeError):
                    return None
            return value if isinstance(value, list) and value else None

        # Get preset
        preset = self.entry.options.get(CONF_CURVE_PRESET, DEFAULT_CURVE_PRESET)

        # Check for custom curves
        custom_charging = _coerce_curve(self.entry.options.get(CONF_CHARGING_CURVE))
        custom_idle = _coerce_curve(self.entry.options.get(CONF_IDLE_CURVE))

        if custom_charging:
            self._charging_curve = custom_charging
        elif preset in CURVE_PRESETS:
            self._charging_curve = CURVE_PRESETS[preset]["charging"]
        else:
            self._charging_curve = DEFAULT_CHARGING_CURVE

        if custom_idle:
            self._idle_curve = custom_idle
        elif preset in CURVE_PRESETS:
            self._idle_curve = CURVE_PRESETS[preset]["idle"]
        else:
            self._idle_curve = DEFAULT_IDLE_CURVE

    @property
    def is_online(self) -> bool:
        """Return True if bike is considered online (recent successful update within timeout)."""
        if self._last_successful_update is None:
            return False
        import time
        # Consider offline if no successful update within timeout OR if not connected
        if not self._connected:
            return False
        return (time.time() - self._last_successful_update) < self.offline_timeout

    @property
    def battery_data(self) -> Dict[str, Any]:
        """Return last battery data (for per-sensor updates)."""
        return self._last_battery_data

    @property
    def riding_data(self) -> Dict[str, Any]:
        """Return last riding data (for per-sensor updates)."""
        return self._last_riding_data

    @property
    def charge_data(self) -> Dict[str, Any]:
        """Return last charge data (for per-sensor updates)."""
        return self._last_charge_data

    @property
    def battery_detail_data(self) -> Dict[str, Any]:
        """Return last battery detail data (for per-sensor updates)."""
        return self._last_battery_detail_data

    @property
    def firmware_data(self) -> Dict[str, Any]:
        """Return firmware data (for per-sensor updates)."""
        return self._firmware_data

    @property
    def status_data(self) -> Dict[str, Any]:
        """Return last status (0x71 sub04) data."""
        return self._last_status_data

    @property
    def ride_tuning_data(self) -> List[Dict[str, Any]]:
        """Return cached ride-tuning entries (0x81)."""
        return self._ride_tuning_data

    def _estimate_soc(self, avg_cell_v: float, is_charging: bool) -> int:
        """Estimate SOC from voltage using configured curves with linear interpolation."""
        curve = self._charging_curve if is_charging else self._idle_curve
        
        if not curve:
            return 1
        
        # If voltage is above highest point, return max SOC
        if avg_cell_v >= curve[0][0]:
            return curve[0][1]
        
        # If voltage is below lowest point, return min SOC
        if avg_cell_v <= curve[-1][0]:
            return curve[-1][1]
        
        # Find the two points that surround the voltage
        # Curve is sorted by voltage descending: [(V_high, SOC_high), (V_low, SOC_low), ...]
        for i in range(len(curve) - 1):
            v_high, soc_high = curve[i]
            v_low, soc_low = curve[i + 1]
            
            if v_low <= avg_cell_v <= v_high:
                # Linear interpolation: soc = soc_low + (soc_high - soc_low) * (v - v_low) / (v_high - v_low)
                if v_high != v_low:
                    soc = soc_low + (soc_high - soc_low) * (avg_cell_v - v_low) / (v_high - v_low)
                    return round(soc)
                return soc_high
        
        return 1

    async def async_update_options(self):
        """Update coordinator when options change."""
        old_interval = self.update_interval
        new_interval = timedelta(
            seconds=self.entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        )
        if old_interval != new_interval:
            self.update_interval = new_interval
            
        self.voltage_scaling = self.entry.options.get(CONF_VOLTAGE_SCALING, DEFAULT_VOLTAGE_SCALING)
        self._update_curves()
        old_log_raw = self.log_raw_frames
        self.log_raw_frames = self.entry.options.get(
            CONF_LOG_RAW_FRAMES, DEFAULT_LOG_RAW_FRAMES
        )
        if self.ble_client:
            self.ble_client.log_raw_frames = self.log_raw_frames
        if old_log_raw != self.log_raw_frames:
            _LOGGER.info(
                "Raw BLE frame logging %s",
                "enabled" if self.log_raw_frames else "disabled",
            )
        _LOGGER.debug("Updated curves: charging=%d points, idle=%d points", 
                     len(self._charging_curve), len(self._idle_curve))
    
    async def _async_setup(self) -> bool:
        """Set up the BLE connection and authentication."""
        try:
            # Clean up old client if exists
            if self.ble_client:
                try:
                    await self.ble_client.disconnect()
                except Exception:
                    pass
                self.ble_client = None

            self._connected = False

            # Get custom frames from options if provided
            custom_auth = self.entry.options.get("auth_frames")
            custom_query = self.entry.options.get("query_frames")

            if custom_auth:
                auth_frames = [bytes.fromhex(f) for f in custom_auth]
            else:
                # Build auth frames - only set time if option enabled
                from homeassistant.util import dt as dt_util
                set_time = self.entry.options.get(CONF_SET_TIME, DEFAULT_SET_TIME)
                # Frames 1-2: generated codebook challenges (valid for
                # every D2-series bike; see const.AUTH_DICTS)
                auth_frames = [
                    build_auth_challenge_frame(),
                    build_auth_challenge_frame(),
                ]
                if set_time:
                    now = dt_util.now().replace(tzinfo=None)
                    frame_2 = build_auth_frame_time_set(now)
                    _LOGGER.debug("Setting bike time from HA: %s (frame: %s)", now, frame_2.hex())
                    auth_frames.append(frame_2)
                else:
                    # Do not send a time frame at all when sync is disabled;
                    # sending a default time would reset the bike clock.
                    _LOGGER.debug("Bike time sync disabled; not sending 0x14 time frame")
                auth_frames += [
                    AUTH_FRAMES_BASE[1],  # Frame 3: config 2 (0x18)
                    AUTH_FRAMES_BASE[2],  # Frame 4: config C (0x82)
                    # AUTH_FRAMES_BASE[3] (0x19) is a bike->phone response in
                    # captures, not a frame the app sends; intentionally omitted.
                ]

            if custom_query:
                query_frames = {k: bytes.fromhex(v) for k, v in custom_query.items()}
            else:
                query_frames = QUERY_FRAMES

            self.ble_client = VelotricBLEClient(
                self.hass, self.mac,
                auth_frames=auth_frames,
                query_frames=query_frames,
            )
            self.log_raw_frames = self.entry.options.get(
                CONF_LOG_RAW_FRAMES, DEFAULT_LOG_RAW_FRAMES
            )
            self.ble_client.log_raw_frames = self.log_raw_frames
            _LOGGER.info(
                "Raw BLE frame logging %s",
                "enabled" if self.log_raw_frames else "disabled",
            )

            if not await self.ble_client.connect():
                return False

            self._connected = True
            # v0.4.0: reset trip-meter baseline (trip = odometer delta since
            # this connection session started)
            self._trip_base_odometer = None

            # Run auth sequence (base frames: challenge, time, config2, configC, config3)
            if not await self.ble_client.run_auth_sequence():
                return False

            # Send extra auth frames (0x5C, 0x5D, 0x7C, 0x7D) after base auth
            for frame in AUTH_FRAMES_EXTRA:
                responses = await self.ble_client.send_frame(frame, wait_for_response=1.0)
                _LOGGER.debug("Extra auth frame 0x%02X responses: %d", frame[2], len(responses))
                await asyncio.sleep(0.2)

            # Initial data fetch runs in the background: entry setup must not
            # block (or get cancelled) waiting on slow BLE proxy round trips.
            # The first poll awaits this task instead of racing it.
            self._initial_fetch_task = self.hass.async_create_task(
                self._async_initial_fetch()
            )

            return True
        except Exception as e:
            _LOGGER.warning("Setup failed: %s", e)
            if self.ble_client:
                try:
                    await self.ble_client.disconnect()
                except Exception:
                    pass
                self.ble_client = None
            self._connected = False
            return False

    async def _async_initial_fetch(self):
        """Run the initial data fetch; never raises (best effort)."""
        try:
            await self._fetch_all_data()
        except asyncio.CancelledError:
            raise
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.info(
                "Initial data fetch incomplete (%s); will retry on next poll", err
            )
    
    async def _async_update_data(self) -> Dict[str, Any]:
        """Fetch data from the bike. Returns stale data on failure to keep entities available."""
        import time
        poll_start = time.time()
        _LOGGER.debug("Poll started (interval: %ds)", self.update_interval.total_seconds() if self.update_interval else 0)
        
        # Attempt connection if not connected
        if not self._connected:
            # Try connection with timeout
            try:
                connected = await self.async_connect(timeout=15.0)
                if not connected:
                    _LOGGER.debug("Connection setup failed")
                    # Return stale data if we have any
                    if self._last_battery_data or self._last_riding_data or self._last_charge_data:
                        return self._build_state()
                    return self._build_state_from_last()
            except asyncio.TimeoutError:
                _LOGGER.info("Connection setup timed out after 15s")
                if self._last_battery_data or self._last_riding_data or self._last_charge_data:
                    return self._build_state()
                return self._build_state_from_last()

        try:
            ble = self.ble_client
            if ble is None:
                _LOGGER.warning("BLEClient is None, skipping data fetch")
                return self._build_state()

            # If the background initial fetch (from entry setup) is still
            # running, await it instead of issuing a parallel query burst on
            # the same BLE response queue.
            task = self._initial_fetch_task
            if task is not None and not task.done():
                try:
                    await task
                except Exception:  # pylint: disable=broad-except
                    pass
                return self._build_state()
            self._initial_fetch_task = None

            # Send queries sequentially to avoid response queue mixing
            # The bike responds to each query with a specific sub-cmd in the 0x73 response
            # Parallel queries share the same notification queue and responses get interleaved
            # Status second so SOC/odometer/assist/class update even if a
            # later sub-query flakes. Expected response cmd differs per
            # query (status answers 0x71, the rest answer 0x73). A single
            # failed sub-query no longer marks the bike disconnected when
            # other queries succeeded this poll.
            expected_cmd = {
                "battery": 0x73, "riding": 0x73, "charge": 0x73,
                "battery_detail": 0x73, "status": 0x71, "ride_tuning": 0x81,
            }
            any_success = False
            for sub_cmd_key in ["battery", "status", "riding", "charge", "battery_detail", "ride_tuning"]:
                frames = await self.ble_client.query(sub_cmd_key)
                if not frames or not any(f.cmd == expected_cmd[sub_cmd_key] for f in frames):
                    _LOGGER.info("No valid response for %s query", sub_cmd_key)
                    continue
                any_success = True
                self._process_subcommand_frames(frames, sub_cmd_key)
                # Update entities incrementally as each query completes
                self.async_set_updated_data(self._build_state())
                await asyncio.sleep(0.2)  # Small delay between queries

            # v0.4.6: bike-reported trip/calories (0x74/0x76 stream burst)
            await self._fetch_riding_stream()

            if not any_success:
                _LOGGER.info("No valid responses this poll, marking bike as disconnected")
                self._connected = False
                if self.ble_client:
                    try:
                        await self.ble_client.disconnect()
                    except Exception:
                        pass
                    self.ble_client = None
                return self._build_state()

            # Firmware: query on first connection AFTER being offline for a while
            # Process charge frames (already done in _process_subcommand_frames)
            # Process riding frames (already done in _process_subcommand_frames)
            # Process battery detail frames (already done in _process_subcommand_frames)

            # Firmware: query on first connection AFTER being offline for a while
            # Only re-query firmware if the bike has been offline for a while
            # (e.g., bike went to sleep for a while and restarted)
            firmware_should_update = False
            if not self._firmware_data:
                firmware_should_update = True
            elif self._firmware_last_updated is not None:
                # Check if enough time has passed since last firmware query
                elapsed = time.time() - self._firmware_last_updated
                if elapsed > self._firmware_query_interval:
                    firmware_should_update = True

            if firmware_should_update:
                frames_fw = await self.ble_client.query("firmware")
                if frames_fw:
                    for frame in frames_fw:
                        if frame.cmd == 0x51:
                            parsed = parse_firmware_response(frame)
                            if parsed.get('firmware_strings'):
                                self._firmware_data = parsed
                                self._raw_firmware_frame = frame.payload.hex().upper()
                                self._firmware_last_updated = time.time()
                                # Update firmware sensors immediately
                                self.async_set_updated_data(self._build_state())
                                break

            # Successful update - record timestamp
            import time
            self._last_successful_update = time.time()
            self._persist_reported_charge_current()
            _LOGGER.debug("Poll completed in %.1fs", time.time() - poll_start)

        except UpdateFailed:
            # Query returned no data - bike may be sleeping, just retry next poll
            _LOGGER.debug("No data response, will retry next poll")
            return self._build_state()
        except Exception as e:
            _LOGGER.info("Update failed after %.1fs: %s", time.time() - poll_start, e)
            # Mark as disconnected so next poll attempts reconnection
            self._connected = False
            if self.ble_client:
                try:
                    await self.ble_client.disconnect()
                except Exception:
                    pass
                self.ble_client = None
            return self._build_state()

        _LOGGER.debug("Poll completed in %.1fs", time.time() - poll_start)
        return self._build_state()

    def _process_subcommand_frames(self, frames: List[Any], sub_cmd: str):
        """Process frames for a specific sub-command and update internal data."""
        if sub_cmd == "battery":
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    if parsed.get('sub_cmd') == 0x02:
                        self._last_battery_data = parsed
                        self._raw_battery_frame = frame.payload.hex().upper()
                        found = True
            if not found:
                _LOGGER.info("No battery response frame (cmd 0x73), retrying next poll")
        elif sub_cmd == "charge":
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    if parsed.get('sub_cmd') == 0x04:
                        self._last_charge_data = parsed
                        self._raw_charge_frame = frame.payload.hex().upper()
                        found = True
            if not found:
                _LOGGER.info("No charge status response frame (cmd 0x73), retrying next poll")
        elif sub_cmd == "riding":
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    if parsed.get('sub_cmd') == 0x01:
                        self._last_riding_data = parsed
                        self._raw_riding_frame = frame.payload.hex().upper()
                        found = True
            if not found:
                _LOGGER.info("No riding response frame (cmd 0x73), retrying next poll")
        elif sub_cmd == "status":
            found = False
            for frame in frames:
                if frame.cmd == 0x71:
                    parsed = parse_status_response(frame)
                    if parsed.get('sub_cmd') == 0x04 and parsed.get('soc_actual') is not None:
                        self._last_status_data = parsed
                        self._raw_status_frame = frame.payload.hex().upper()
                        found = True
            if not found:
                _LOGGER.info("No status response frame (cmd 0x71), retrying next poll")
        elif sub_cmd == "ride_tuning":
            found = False
            for frame in frames:
                if frame.cmd == 0x81:
                    parsed = parse_ride_tuning_response(frame)
                    if parsed.get('entries'):
                        self._ride_tuning_data = parsed['entries']
                        found = True
            if not found:
                _LOGGER.info("No ride tuning response frame (cmd 0x81), retrying next poll")
        elif sub_cmd == "battery_detail":
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    if parsed.get('sub_cmd') == 0x03:
                        self._last_battery_detail_data = parsed
                        self._raw_battery_detail_frame = frame.payload.hex().upper()
                        found = True
            if not found:
                _LOGGER.info("No battery detail response frame (cmd 0x73), retrying next poll")

    
    async def _fetch_all_data(self):
        """Fetch all data types."""
        await self._fetch_battery()
        await self._fetch_charge_status()
        await self._fetch_riding()
        await self._fetch_battery_detail()
        await self._fetch_firmware()
        await self._fetch_status()
        await self._fetch_ride_tuning()
        await self._fetch_riding_stream()
    
    async def _fetch_battery(self):
        """Fetch battery data."""
        try:
            frames = await self.ble_client.query("battery")
            if not frames:
                raise UpdateFailed("No response to battery query")
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    self._last_battery_data = parsed
                    # Store raw frame data for diagnostics
                    self._raw_battery_frame = frame.payload.hex().upper()
                    _LOGGER.debug("Battery data: %s", parsed)
                    found = True
            if not found:
                raise UpdateFailed("No valid battery response frame (cmd 0x73)")
        except UpdateFailed:
            raise
        except Exception as e:
            _LOGGER.warning("Failed to fetch battery: %s", e)
            raise UpdateFailed(f"Battery fetch failed: {e}")
    
    async def _fetch_battery_detail(self):
        """Fetch battery detail data."""
        try:
            frames = await self.ble_client.query("battery_detail")
            if not frames:
                raise UpdateFailed("No response to battery detail query")
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    self._last_battery_detail_data = parsed
                    # Store raw frame data for diagnostics
                    self._raw_battery_detail_frame = frame.payload.hex().upper()
                    found = True
            if not found:
                raise UpdateFailed("No valid battery detail response frame (cmd 0x73)")
        except UpdateFailed:
            raise
        except Exception as e:
            _LOGGER.warning("Failed to fetch battery detail: %s", e)
            raise UpdateFailed(f"Battery detail fetch failed: {e}")

    async def _fetch_charge_status(self):
        """Fetch charge status."""
        try:
            frames = await self.ble_client.query("charge")
            if not frames:
                raise UpdateFailed("No response to charge status query")
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    self._last_charge_data = parsed
                    # Store raw frame data for diagnostics
                    self._raw_charge_frame = frame.payload.hex().upper()
                    found = True
            if not found:
                raise UpdateFailed("No valid charge status response frame (cmd 0x73)")
        except UpdateFailed:
            raise
        except Exception as e:
            _LOGGER.warning("Failed to fetch charge status: %s", e)
            raise UpdateFailed(f"Charge status fetch failed: {e}")
    
    async def _fetch_riding(self):
        """Fetch riding/trip data."""
        try:
            frames = await self.ble_client.query("riding")
            if not frames:
                raise UpdateFailed("No response to riding query")
            found = False
            for frame in frames:
                if frame.cmd == 0x73:
                    parsed = parse_battery_response(frame)
                    self._last_riding_data = parsed
                    # Store raw frame data for diagnostics
                    self._raw_riding_frame = frame.payload.hex().upper()
                    found = True
            if not found:
                raise UpdateFailed("No valid riding response frame (cmd 0x73)")
        except UpdateFailed:
            raise
        except Exception as e:
            _LOGGER.warning("Failed to fetch riding data: %s", e)
            raise UpdateFailed(f"Riding fetch failed: {e}")
    
    async def _fetch_firmware(self):
        """Fetch firmware versions."""
        try:
            frames = await self.ble_client.query("firmware")
            if not frames:
                raise UpdateFailed("No response to firmware query")
            found = False
            for frame in frames:
                if frame.cmd == 0x51:
                    parsed = parse_firmware_response(frame)
                    self._firmware_data = parsed
                    # Store raw frame data for diagnostics
                    self._raw_firmware_frame = frame.payload.hex().upper()
                    found = True
            if not found:
                raise UpdateFailed("No valid firmware response frame (cmd 0x51)")
        except UpdateFailed:
            raise
        except Exception as e:
            _LOGGER.warning("Failed to fetch firmware: %s", e)
            raise UpdateFailed(f"Firmware fetch failed: {e}")
    
    async def _fetch_status(self):
        """Fetch long status frame (0x70 sub04: real SOC, odometer, assist, class)."""
        frames = await self.ble_client.query("status")
        if not frames:
            raise UpdateFailed("No response to status query")
        for frame in frames:
            if frame.cmd == 0x71:
                parsed = parse_status_response(frame)
                if parsed.get('sub_cmd') == 0x04 and parsed.get('soc_actual') is not None:
                    self._last_status_data = parsed
                    self._raw_status_frame = frame.payload.hex().upper()
                    return
        raise UpdateFailed("No valid status response frame (cmd 0x71)")

    async def _fetch_riding_stream(self):
        """Fetch bike-reported trip/calories via the 0x74/0x76 stream.

        The bike pushes 0x76 frames ~2x/s while the stream is on; collect
        a short burst, take the first valid frame, and stop the stream.
        Failure is non-fatal (keeps last known values).
        """
        try:
            frames = await self.ble_client.riding_stream(listen=1.5)
        except Exception as err:  # noqa: BLE002
            _LOGGER.debug("Riding stream fetch failed: %s", err)
            return
        for frame in frames:
            parsed = parse_riding_stream_frame(frame)
            if parsed:
                self._riding_stream_data = parsed
                self._raw_riding_stream_frame = frame.payload.hex().upper()
                return

    async def _fetch_ride_tuning(self):
        """Fetch ride-tuning table (0x80 -> 0x81)."""
        frames = await self.ble_client.query("ride_tuning")
        if not frames:
            raise UpdateFailed("No response to ride tuning query")
        for frame in frames:
            if frame.cmd == 0x81:
                parsed = parse_ride_tuning_response(frame)
                if parsed.get('entries'):
                    self._ride_tuning_data = parsed['entries']
                    return
        raise UpdateFailed("No valid ride tuning response frame (cmd 0x81)")

    def _build_state(self) -> Dict[str, Any]:
        """Build the complete state dictionary."""
        battery = self._last_battery_data
        charge = self._last_charge_data
        riding = self._last_riding_data
        firmware = self._firmware_data
        status = self._last_status_data

        # Build firmware versions dict from raw strings
        firmware_versions = {}
        if firmware:
            fw_strings = firmware.get('firmware_strings', [])
            for f in fw_strings:
                for prefix, label in [('SWDP', 'display'), ('SWMC', 'motor'), ('SWBL', 'bms'),
                                      ('SWBE', 'bluetooth'), ('SWUI', 'ui'), ('SWFM', 'manager')]:
                    if prefix in f:
                        version = f.split('V')[-1] if 'V' in f else 'unknown'
                        firmware_versions[label] = f"V{version}"
                        break

        # Build state from available data (progressive updates as data arrives)
        state = {
            "battery_reported": status.get('soc_actual') if status and status.get('soc_actual') is not None else None,
            "battery_soc_actual": status.get('soc_actual') if status else None,
            "odometer_km": status.get('odometer_km') if status else None,
            "assist_mode": status.get('assist_mode') if status else None,
            "class_mode": status.get('class_mode') if status else None,
            "speed_limit_kmh": status.get('speed_limit_kmh') if status else None,
            "auto_off_minutes": status.get('timeout_minutes') if status else None,
            "sensor_swap_mode": status.get('sensor_mode') if status else None,
            "auto_light": status.get('auto_light') if status else None,
            "experience_riding": status.get('experience_riding') if status else None,
            "experience_throttle": status.get('experience_throttle') if status else None,
            "throttle_sync_torque": status.get('throttle_sync_torque') if status else None,
            "throttle_sync_cadence": status.get('throttle_sync_cadence') if status else None,
            "speed_class1_pedal_kmh": status.get('speed_class1_pedal_kmh') if status else None,
            "speed_class2_pedal_kmh": status.get('speed_class2_pedal_kmh') if status else None,
            "speed_class2_throttle_kmh": status.get('speed_class2_throttle_kmh') if status else None,
            "speed_class3_pedal_kmh": status.get('speed_class3_pedal_kmh') if status else None,
            "brightness_level": status.get('brightness_level') if status else None,
            "range_km": status.get('range_km') if status else None,
            "pulse_mode": self._pulse_mode_optimistic,
            "ride_tuning": list(self._ride_tuning_data),
            "battery_estimated": 0,
            "pack_voltage": battery.get('pack_voltage', 0) if battery else 0,
            "cell_voltages": battery.get('cell_voltages', []) if battery else [],
            "avg_cell_voltage": battery.get('avg_cell_voltage', 0) if battery else 0,
            "avg_cell_voltage_scaled": 0,
            "delta_voltage": 0,
            "charge_current_raw": charge.get('charge_current_actual_raw', 0) if charge else 0,
            "charge_current_max_a": (charge.get('charge_current_max_ma', 2170) / 1000.0) if charge else None,
            "controller_temp_f": charge.get('controller_temp_f') if charge else None,
            "cable_connected": charge.get('cable_connected', False) if charge else False,
            "is_charging": charge.get('is_charging', False) if charge else False,
            "trip_distance_km": 0,  # v0.4.0: derived below from odometer delta
            "firmware": firmware_versions,
            "cell_voltages_scaled": [],
            "pack_voltage_scaled": 0,
            "delta_voltage_scaled": 0,
            "online": self.is_online,
            # Raw frame data for diagnostics
            "raw_battery_frame": self._raw_battery_frame,
            "raw_riding_frame": self._raw_riding_frame,
            "raw_charge_frame": self._raw_charge_frame,
            "raw_battery_detail_frame": self._raw_battery_detail_frame,
            "raw_firmware_frame": self._raw_firmware_frame,
            "raw_status_frame": self._raw_status_frame,
        }

        # v0.4.0: newly decoded telemetry for the diagnostic sensors
        # (73/02 battery main, 73/03 battery detail, 73/01 riding bus).
        battery_detail = self._last_battery_detail_data
        if battery:
            state["battery_temp_c"] = battery.get("battery_temp_c")
            state["battery_health_percent"] = battery.get("soh_percent")
            state["battery_current_ma"] = battery.get("battery_current_ma")
            state["remaining_capacity_mah"] = battery.get("remaining_capacity_mah")
            state["max_discharge_current_a"] = battery.get("max_discharge_current_a")
            state["charge_time_remaining_s"] = battery.get("charge_time_remaining_s")
        if battery_detail:
            state["motor_temp_f"] = battery_detail.get("motor_temp_f")
            state["cell_temp_1_f"] = battery_detail.get("cell_temp_1_f")
            state["cell_temp_2_f"] = battery_detail.get("cell_temp_2_f")
            state["cell_temp_3_f"] = battery_detail.get("cell_temp_3_f")
            state["mos_temp_f"] = battery_detail.get("mos_temp_f")
            state["system_fault_code"] = battery_detail.get("system_fault_code")
            state["system_warning_code"] = battery_detail.get("system_warning_code")
        if riding:
            state["speed_kmh"] = riding.get("speed_kmh")
            state["cadence_rpm"] = riding.get("cadence_rpm")
            state["pedal_power_w"] = riding.get("pedal_power_w")
            state["throttle_raw"] = riding.get("throttle_raw")
            state["brake"] = riding.get("brake")
            state["lights_on"] = riding.get("lights_on")
            state["battery_bus_voltage_mv"] = riding.get("battery_bus_voltage_mv")
            state["controller_bus_current_ma"] = riding.get("controller_bus_current_ma")
            state["controller_bus_voltage_mv"] = riding.get("controller_bus_voltage_mv")
            state["controller_power_w"] = riding.get("controller_power_w")
            state["display_bus_voltage_mv"] = riding.get("display_bus_voltage_mv")
            # Fallbacks when the 73/03 detail frame has not arrived yet
            if state.get("motor_temp_f") is None:
                state["motor_temp_f"] = riding.get("motor_temp_f")
            if state.get("battery_current_ma") is None:
                state["battery_current_ma"] = riding.get("battery_bus_current_ma")

        # Trip meter (v0.4.6): the bike reports the real trip in the 0x76
        # riding stream (u16@6, whole km — matches the display's TRIP value).
        # Calories (u16@18) and the stream's battery % are carried along.
        stream = self._riding_stream_data
        if stream:
            state["trip_distance_km"] = float(stream.get("trip_km") or 0)
            state["calories"] = stream.get("calories")
            state["co2_saved_kg"] = stream.get("co2_saved_kg")
            state["stream_battery_pct"] = stream.get("battery_pct")
            state["raw_riding_stream_frame"] = self._raw_riding_stream_frame
        # Fallback (v0.4.0): without stream data, derive the trip as the
        # odometer delta since this connection session started.
        if not stream:
            odometer_now = state.get("odometer_km")
            if odometer_now is not None:
                if self._trip_base_odometer is None:
                    self._trip_base_odometer = odometer_now
                state["trip_distance_km"] = max(0.0, round(odometer_now - self._trip_base_odometer, 2))

        # Process battery data if available
        if battery:
            cell_voltages = battery.get('cell_voltages', [])
            # Validate: cell voltage must be > 2V and < 5V (values are in V, already divided by 1000)
            valid_cell_voltages = [v for v in cell_voltages if 2.0 <= v <= 5.0]
            if valid_cell_voltages:
                # Also check avg cell voltage and pack voltage bounds
                avg_cell_v = sum(valid_cell_voltages) / len(valid_cell_voltages)
                pack_voltage = sum(valid_cell_voltages)
                if 2.0 <= avg_cell_v <= 5.0 and 20.0 <= pack_voltage <= 50.0:
                    scaled_pack_v = pack_voltage * self.voltage_scaling
                    scaled_cell_v = [round(v * self.voltage_scaling, 3) for v in valid_cell_voltages]
                    delta_v = max(valid_cell_voltages) - min(valid_cell_voltages)
                    delta_v_scaled = delta_v * self.voltage_scaling
                    state["cell_voltages"] = cell_voltages
                    state["cell_voltages_scaled"] = scaled_cell_v
                    state["pack_voltage_scaled"] = scaled_pack_v
                    state["delta_voltage_scaled"] = delta_v_scaled
                    state["delta_voltage"] = delta_v
                    state["avg_cell_voltage"] = avg_cell_v
                    state["avg_cell_voltage_scaled"] = avg_cell_v * self.voltage_scaling
                    is_charging = charge.get('is_charging', False) if charge else False
                    state["battery_estimated"] = self._estimate_soc(avg_cell_v, is_charging)
                else:
                    _LOGGER.debug("Invalid cell voltage bounds: avg=%.3fV, pack=%.1fV - ignoring", avg_cell_v, pack_voltage)
            else:
                _LOGGER.debug("No valid cell voltages (all outside 2-5V range) - ignoring")

        return state
    
    def _build_state_from_last(self) -> Dict[str, Any]:
        """Build state from last known good values when voltage is 0."""
        # Return empty dict to trigger re-fetch, or return minimal state
        odometer = (self._last_status_data or {}).get("odometer_km")
        stream = self._riding_stream_data or {}
        trip_km = float(stream.get("trip_km") or 0) if stream else 0
        if not stream and odometer is not None and self._trip_base_odometer is not None:
            trip_km = max(0.0, round(odometer - self._trip_base_odometer, 2))
        return {
            "battery_reported": 0,
            "battery_soc_actual": None,
            "odometer_km": None,
            "assist_mode": None,
            "class_mode": None,
            "speed_limit_kmh": None,
            "auto_off_minutes": None,
            "sensor_swap_mode": None,
            "auto_light": None,
            "experience_riding": None,
            "experience_throttle": None,
            "throttle_sync_torque": None,
            "throttle_sync_cadence": None,
            "speed_class1_pedal_kmh": None,
            "speed_class2_pedal_kmh": None,
            "speed_class2_throttle_kmh": None,
            "speed_class3_pedal_kmh": None,
            "brightness_level": None,
            "range_km": (self._last_status_data or {}).get("range_km"),
            "pulse_mode": self._pulse_mode_optimistic,
            "ride_tuning": list(self._ride_tuning_data),
            "battery_estimated": 0,
            "pack_voltage": 0,
            "cell_voltages": [],
            "avg_cell_voltage": 0,
            "avg_cell_voltage_scaled": 0,
            "delta_voltage": 0,
            "charge_current_raw": 0,
            "charge_current_max_a": None,
            "controller_temp_f": None,
            "cable_connected": False,
            "is_charging": False,
            "trip_distance_km": trip_km,
            "calories": stream.get("calories") if stream else None,
            "co2_saved_kg": stream.get("co2_saved_kg") if stream else None,
            "raw_riding_stream_frame": self._raw_riding_stream_frame,
            "firmware": {},
            "cell_voltages_scaled": [],
            "pack_voltage_scaled": 0,
            "delta_voltage_scaled": 0,
            "online": self.is_online,
            "raw_battery_frame": self._raw_battery_frame,
            "raw_riding_frame": self._raw_riding_frame,
            "raw_charge_frame": self._raw_charge_frame,
            "raw_battery_detail_frame": self._raw_battery_detail_frame,
            "raw_firmware_frame": self._raw_firmware_frame,
            "raw_status_frame": self._raw_status_frame,
        }
    
    async def async_get_ride_tuning(self, force: bool = False) -> List[Dict[str, Any]]:
        """Return ride-tuning entries, fetching from the bike if needed."""
        if self._ride_tuning_data and not force:
            return self._ride_tuning_data
        if self._connected and self.ble_client:
            try:
                await self._fetch_ride_tuning()
            except UpdateFailed:
                _LOGGER.info("Ride tuning fetch failed; using cache")
        return self._ride_tuning_data

    async def async_connect(self, timeout: float = 30.0) -> bool:
        """Connect and authenticate to the bike.

        Public entry point for config flow and services. Serialized via
        ``_setup_lock`` so concurrent callers cannot create orphaned BLE
        clients; the timeout covers lock wait plus setup.
        """

        async def _do_connect() -> bool:
            async with self._setup_lock:
                return await self._async_setup()

        return await asyncio.wait_for(_do_connect(), timeout=timeout)

    async def _async_ensure_connected(self) -> bool:
        """Ensure a live BLE connection, reconnecting once if needed."""
        if self._connected and self.ble_client:
            return True
        try:
            return await self.async_connect(timeout=30.0)
        except Exception:  # pylint: disable=broad-except
            return False

    async def _async_send_setting(self, payload: bytes) -> bool:
        """Send a menu setting via the a4/a6/a7 handshake.

        a4 = write request, bike replies a6 (echo) + a5 (id), then the app
        confirms with a7 carrying the same payload. The app's
        sendSettingCmdValues sends ONLY the a4 frame (no page-open
        preamble): a0 frames also carry values (page 03 = assist byte,
        page 05 = brightness level), so any preamble would silently
        change those settings. Verified in app code and on hardware.
        """
        if not await self._async_ensure_connected():
            return False
        responses = await self.ble_client.send_frame(
            build_frame(0xA4, payload), wait_for_response=2.0, stop_on_cmd=0xA6
        )
        ok = any(f.cmd == 0xA6 for f in responses)
        await self.ble_client.send_frame(
            build_frame(0xA7, payload), wait_for_response=0.5
        )
        return ok

    async def async_set_class(self, class_mode: int) -> bool:
        """Set bike class (1-3) via a4 payload 21 00 <class> (no preamble)."""
        return await self._async_send_setting(bytes([0x21, 0x00, class_mode]))

    async def async_set_auto_off(self, minutes: int) -> bool:
        """Set auto power-off timeout via a4 payload 01 00 <minutes> (no preamble)."""
        return await self._async_send_setting(bytes([0x01, 0x00, minutes]))

    async def _async_send_control(self, item: int, value: int) -> bool:
        """sendControlCmd(item, value) as in the app: a0 frame
        [item, BE16(value)] (decimalToUint8List reversed => big-endian),
        wait for a2 reply, then echo the a2 payload back with a3
        (the app's replyMsg auto-reply)."""
        if not await self._async_ensure_connected():
            return False
        try:
            responses = await self.ble_client.send_frame(
                build_frame(
                    0xA0,
                    bytes([item, (value >> 8) & 0xFF, value & 0xFF]),
                ),
                wait_for_response=2.0,
                stop_on_cmd=0xA2,
            )
            a2 = next((f for f in responses if f.cmd == 0xA2), None)
            if a2 is None:
                return False
            await self.ble_client.send_frame(
                build_frame(0xA3, a2.payload), wait_for_response=0.3
            )
            return True
        except Exception:  # pylint: disable=broad-except
            return False

    async def async_set_sensor_swap(self, cadence: bool) -> bool:
        """Set sensor swap mode via sendControlCmd(0x0F, value):
        1=cadence, 0=torque (capture correlation with status data[11])."""
        return await self._async_send_control(0x0F, 1 if cadence else 0)

    async def async_set_experience_riding(self, value: int) -> bool:
        """Experience riding mode 1=slow, 2=smooth, 3=turbo (item 0x17)."""
        return await self._async_send_control(0x17, int(value))

    async def async_set_experience_throttle(self, value: int) -> bool:
        """Experience throttle mode 1=slow, 2=smooth, 3=turbo (item 0x18)."""
        return await self._async_send_control(0x18, int(value))

    async def async_set_throttle_sync_torque(self, on: bool) -> bool:
        """Throttle sync torque mode on/off (item 0x13)."""
        return await self._async_send_control(0x13, 1 if on else 0)

    async def async_set_throttle_sync_cadence(self, on: bool) -> bool:
        """Throttle sync cadence mode on/off (item 0x14)."""
        return await self._async_send_control(0x14, 1 if on else 0)

    async def async_set_pulse_mode(self, on: bool) -> bool:
        """Toggle Pulse Mode via a4 payload 20 00 <1|0>.

        Item id 0x20 from app disassembly (D2BleCommander
        .sendSettingCommand, pulseModeEnable setter — identical call
        shape to the class setter's item 0x21, which is capture-verified).
        No status-frame readback byte is known, so on success the state
        is remembered optimistically.
        """
        ok = await self._async_send_setting(
            bytes([SETTING_ITEM_PULSE_MODE, 0x00, 1 if on else 0])
        )
        if ok:
            self._pulse_mode_optimistic = bool(on)
        return ok

    @property
    def pulse_mode_active(self) -> Optional[bool]:
        """Optimistic 'Pulse is the active mode' flag (no BLE readback)."""
        return self._pulse_mode_optimistic

    @pulse_mode_active.setter
    def pulse_mode_active(self, value: bool) -> None:
        """Update the local Pulse flag WITHOUT writing to the bike.

        Selecting an assist level exits Pulse mode on the bike by
        itself (same as the display menu), so leaving Pulse must not
        send item 0x20 = 0 — that would disable the Pulse setting
        entirely (user-verified unwanted behavior).
        """
        self._pulse_mode_optimistic = bool(value)

    async def async_reset_trip(self) -> bool:
        """Reset the trip meter (client-side fallback).

        Since v0.4.8 the Trip Distance sensor shows the bike-reported
        trip from the 0x76 stream, which only the bike's own menu can
        clear. This reset only re-baselines the odometer-delta fallback
        used when the stream is unavailable.
        """
        odometer = (self._last_status_data or {}).get("odometer_km")
        if odometer is None:
            return False
        self._trip_base_odometer = odometer
        return True

    async def async_set_auto_light(self, on: bool) -> bool:
        """Sensing (auto) light on/off via sendSettingCmd(3, value):
        a4 payload [03, 00, <1=on|0=off>] (BE16 value)."""
        return await self._async_send_setting(
            bytes([0x03, 0x00, 1 if on else 0])
        )

    async def async_set_speed_limit_class(
        self, class_no: int, pedal_kmh: int, throttle_kmh: int | None = None
    ) -> bool:
        """Set speed limits for a class via a4 [0x1A, class, X, Y]:
        class 2 uses X=throttle, Y=pedal (capture-verified: X lands in
        d[39], Y in d[40], and the bike's class-2 limit display d[13]
        tracks Y=pedal); classes 1/3 use X=0xFF (unused) and Y=pedal."""
        if class_no == 2:
            payload = bytes(
                [0x1A, 2, (throttle_kmh or 0) & 0xFF, pedal_kmh & 0xFF]
            )
        else:
            payload = bytes([0x1A, class_no, 0xFF, pedal_kmh & 0xFF])
        return await self._async_send_setting(payload)

    async def async_set_brightness(self, level: int) -> bool:
        """Set display brightness level (0-5) via page-05 a0+a3 sequence."""
        if not await self._async_ensure_connected():
            return False
        try:
            payload = bytes([0x05, 0x00, int(level) & 0xFF])
            await self.ble_client.send_frame(
                build_frame(0xA0, payload), wait_for_response=1.0
            )
            await self.ble_client.send_frame(
                build_frame(0xA3, payload), wait_for_response=1.0
            )
            return True
        except Exception:  # pylint: disable=broad-except
            return False

    async def async_set_assist_level(self, level_byte: int) -> bool:
        """Set assist mode via a3 payload 03 00 <byte> (start-riding screen).

        ``level_byte`` is the raw status-frame byte (see
        const.ASSIST_MODE_BYTES), not a dropdown index.
        """
        if not await self._async_ensure_connected():
            return False
        try:
            # Capture sequence: open assist page (a0 -> a2/a1), then
            # apply level with a3. Bare a3 without the page-open is ignored.
            payload = bytes([0x03, 0x00, level_byte])
            await self.ble_client.send_frame(
                build_frame(0xA0, payload), wait_for_response=1.0, stop_on_cmd=0xA2
            )
            await self.ble_client.send_frame(
                build_frame(0xA3, payload), wait_for_response=1.0
            )
            return True
        except Exception:  # pylint: disable=broad-except
            return False

    async def async_set_ride_tuning_entry(
        self, entry_id: int, max_torque: int, assistance: int, assisted_start: int
    ) -> bool:
        """Write one ride-tuning entry via 0xac; bike acks with 0xad."""
        if not await self._async_ensure_connected():
            return False
        payload = bytes([int(entry_id), int(max_torque), int(assistance), int(assisted_start)])
        responses = await self.ble_client.send_frame(
            build_frame(0xAC, payload), wait_for_response=1.5
        )
        ok = any(f.cmd == 0xAD for f in responses)
        if ok:
            for entry in self._ride_tuning_data:
                if entry.get("id") == entry_id:
                    entry.update({
                        "max_torque": int(max_torque),
                        "assistance": int(assistance),
                        "assisted_start": int(assisted_start),
                    })
                    break
        return ok

    def _persist_reported_charge_current(self) -> None:
        """Store the bike-reported max charge current in options once.

        On the first successful poll, if no charge current has been
        configured, save the value reported by the bike (2170 mA in
        captures) as the configured amps used by the time-to-full
        estimate. User-configured values are never overwritten.
        """
        if self._charge_current_persisted:
            return
        if CONF_CHARGE_CURRENT_A in self.entry.options:
            self._charge_current_persisted = True
            return
        max_ma = (
            self._last_charge_data.get('charge_current_max_ma')
            if self._last_charge_data else None
        )
        if not max_ma:
            return  # retry on a later poll once charge data arrives
        self._charge_current_persisted = True
        new_options = dict(self.entry.options)
        new_options[CONF_CHARGE_CURRENT_A] = round(max_ma / 1000.0, 2)
        self.hass.config_entries.async_update_entry(self.entry, options=new_options)
        _LOGGER.debug(
            "Stored reported max charge current %.2fA in options", max_ma / 1000.0
        )

    async def async_shutdown(self):
        """Clean up on shutdown."""
        if self._initial_fetch_task is not None and not self._initial_fetch_task.done():
            self._initial_fetch_task.cancel()
        self._initial_fetch_task = None
        if self._ble_callback_unsub:
            self._ble_callback_unsub()
            self._ble_callback_unsub = None
        if self.ble_client:
            await self.ble_client.disconnect()
            self._connected = False