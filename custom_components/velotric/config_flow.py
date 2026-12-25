"""Config flow for Velotric E-Bike integration."""

from __future__ import annotations

import json
import logging
import re
import asyncio
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.components import bluetooth
from homeassistant.helpers import selector
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.exceptions import HomeAssistantError

# HA >= 2026.12 serialises config-flow forms from probatio schemas and
# supports section headings via data_entry_flow.section() (the pattern
# core integrations such as generic use). Older HA lacks both; fall
# back to a flat voluptuous schema there.
try:
    import probatio
    from homeassistant.data_entry_flow import section as flow_section

    _HAS_SECTION_API = True
except ImportError:
    probatio = None
    flow_section = None
    _HAS_SECTION_API = False

from .const import (
    DOMAIN,
    CONF_MAC,
    CONF_QR_CODE,
    CONF_POLL_INTERVAL,
    CONF_CHARGING_CURVE,
    CONF_IDLE_CURVE,
    CONF_CURVE_PRESET,
    CONF_OFFLINE_TIMEOUT,
    CONF_BATTERY_DATA_SOURCE,
    CONF_CHARGE_CURRENT_A,
    CONF_SET_TIME,
    CONF_LOG_RAW_FRAMES,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_CURVE_PRESET,
    DEFAULT_OFFLINE_TIMEOUT,
    DEFAULT_CHARGING_CURVE,
    DEFAULT_IDLE_CURVE,
    DEFAULT_CHARGE_CURRENT_A,
    DEFAULT_SET_TIME,
    DEFAULT_LOG_RAW_FRAMES,
    CURVE_PRESETS,
    BATTERY_DATA_SOURCES,
    DEFAULT_BATTERY_DATA_SOURCE,
)

_LOGGER = logging.getLogger(__name__)

# QR code regex - format: SERIAL##MAC##KEY
QR_PATTERN = re.compile(r"^[A-Z0-9]+##([0-9A-F:]{17})##[0-9A-Fa-f]{8}$", re.IGNORECASE)
# MAC address regex
MAC_PATTERN = re.compile(r"^([0-9A-F]{2}[:-]){5}([0-9A-F]{2})$", re.IGNORECASE)


class VelotricConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Velotric E-Bike."""

    VERSION = 3

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors = {}

        if user_input is not None:
            device_id = user_input.get("device_id", "").strip()

            qr_code = None
            mac = None

            # Determine if input is QR code or MAC
            if device_id:
                if match := QR_PATTERN.match(device_id):
                    mac = match.group(1).upper()
                    qr_code = device_id
                elif MAC_PATTERN.match(device_id):
                    mac = device_id.upper()
                else:
                    errors["device_id"] = "invalid_format"

            if mac and not errors:
                try:
                    if await self._test_connection(mac):
                        await self.async_set_unique_id(mac.replace(":", ""))
                        self._abort_if_unique_id_configured()
                        # Get curves from preset
                        preset = CURVE_PRESETS.get(DEFAULT_CURVE_PRESET, {})
                        charging_curve = preset.get("charging", DEFAULT_CHARGING_CURVE)
                        idle_curve = preset.get("idle", DEFAULT_IDLE_CURVE)

                        return self.async_create_entry(
                            title=f"Velotric {mac[-5:].replace(':', '')}",
                            data={
                                CONF_MAC: mac,
                                CONF_QR_CODE: qr_code,
                            },
                            options={
                                CONF_OFFLINE_TIMEOUT: DEFAULT_OFFLINE_TIMEOUT,
                                CONF_POLL_INTERVAL: DEFAULT_POLL_INTERVAL,
                                CONF_CURVE_PRESET: DEFAULT_CURVE_PRESET,
                                CONF_BATTERY_DATA_SOURCE: DEFAULT_BATTERY_DATA_SOURCE,
                                CONF_CHARGING_CURVE: charging_curve,
                                CONF_IDLE_CURVE: idle_curve,
                                CONF_SET_TIME: DEFAULT_SET_TIME,
                                CONF_CHARGE_CURRENT_A: DEFAULT_CHARGE_CURRENT_A,
                            },
                        )
                    else:
                        errors["base"] = "cannot_connect"
                except VelotricConnectionError:
                    errors["base"] = "cannot_connect"
                except Exception:  # pylint: disable=broad-except
                    _LOGGER.exception("Unexpected exception during connection test")
                    errors["base"] = "unknown"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required("device_id"): str,
                }
            ),
            errors=errors,
            description_placeholders={
                "device_help": self.hass.data.get("device_help", "")
            },
        )

    async def _test_connection(self, mac: str) -> bool:
        """Test if we can connect to the bike using HA Bluetooth."""
        try:
            device = bluetooth.async_ble_device_from_address(
                self.hass, mac.upper(), connectable=True
            )
            if device is None:
                _LOGGER.debug("Device %s not found in HA Bluetooth cache", mac)
                return False

            from bleak_retry_connector import (
                BleakClientWithServiceCache,
                establish_connection,
                close_stale_connections_by_address,
            )
            await close_stale_connections_by_address(mac)
            client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                mac,
                timeout=15.0,
                use_services_cache=True,
            )
            await client.disconnect()
            return True
        except Exception as exc:
            _LOGGER.debug("Connection test failed for %s: %s", mac, exc)
            raise VelotricConnectionError from exc

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Get the options flow."""
        return VelotricOptionsFlow()


class VelotricOptionsFlow(OptionsFlow):
    """Handle options for Velotric."""

    def __init__(self) -> None:
        """Initialize options flow."""
        self._calibrate_data: dict[str, Any] | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options submenu."""
        return self.async_show_menu(
            step_id="init", menu_options=["general", "bike"]
        )

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the general (integration) options."""
        if user_input is not None:
            # Check if user wants to calibrate
            if user_input.get("calibrate"):
                return await self.async_step_calibrate()

            # Parse JSON curves if provided
            options = dict(user_input)

            # Parse custom curves if provided
            for field in (CONF_CHARGING_CURVE, CONF_IDLE_CURVE):
                if user_input.get(field):
                    try:
                        json.loads(user_input[field])
                    except json.JSONDecodeError:
                        return self.async_show_form(
                            step_id="general",
                            data_schema=self._build_schema(),
                            errors={field: "invalid_json"},
                        )

            return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id="general",
            data_schema=self._build_schema(),
        )

    async def async_step_calibrate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle calibration step."""
        errors = {}

        # Get coordinator to read current voltage
        coordinator = self.hass.data[DOMAIN].get(self.config_entry.entry_id)

        if user_input is not None:
            _LOGGER.debug("Calibration input: %s", user_input)
            try:
                # Get current avg cell voltage from coordinator
                if coordinator and coordinator.data:
                    avg_cell_voltage = coordinator.data.get("avg_cell_voltage", 0)
                    is_charging = coordinator.data.get("is_charging", False)
                    _LOGGER.debug("Using coordinator data: voltage=%.3f, charging=%s", avg_cell_voltage, is_charging)
                else:
                    # Use user provided values if coordinator not available
                    avg_cell_voltage = user_input.get("avg_cell_voltage", 3.8)
                    is_charging = user_input.get("is_charging", False)
                    _LOGGER.debug("Using user input data: voltage=%.3f, charging=%s", avg_cell_voltage, is_charging)

                observed_soc = user_input.get("observed_soc", 70)
                _LOGGER.debug("Observed SOC: %d", observed_soc)

                # Determine which curve to adjust
                if is_charging:
                    curve_key = CONF_CHARGING_CURVE
                else:
                    curve_key = CONF_IDLE_CURVE

                # Get current curve (options may store the JSON-string form
                # written by the options form; adjust needs the list form)
                current_curve = self.config_entry.options.get(curve_key, DEFAULT_CHARGING_CURVE if is_charging else DEFAULT_IDLE_CURVE)
                if isinstance(current_curve, str):
                    try:
                        parsed = json.loads(current_curve)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, list) and parsed:
                        current_curve = parsed
                _LOGGER.debug("Current curve (%s): %d points", curve_key, len(current_curve))

                # Adjust curve to match observed SOC at current voltage
                adjusted_curve = self._adjust_curve_at_voltage(current_curve, avg_cell_voltage, observed_soc)
                _LOGGER.debug("Adjusted curve: %d points", len(adjusted_curve))

                # Update options with adjusted curve
                new_options = dict(self.config_entry.options)
                new_options[curve_key] = adjusted_curve
                _LOGGER.debug("Saving updated %s curve to options: %s", curve_key, adjusted_curve[:3])

                _LOGGER.info("Calibration successful: adjusted %s curve at %.3fV to %d%% SOC", curve_key, avg_cell_voltage, observed_soc)
                return self.async_create_entry(title="", data=new_options)

            except Exception as exc:
                _LOGGER.exception("Calibration failed: %s", exc)
                errors["base"] = "calibration_failed"

        # Get current voltage from coordinator for display
        current_voltage = 0
        is_charging = False
        if coordinator and coordinator.data:
            current_voltage = round(coordinator.data.get("avg_cell_voltage", 0), 3)
            is_charging = coordinator.data.get("is_charging", False)

        return self.async_show_form(
            step_id="calibrate",
            data_schema=vol.Schema(
                {
                    vol.Required("observed_soc", default=70): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
                    vol.Optional("avg_cell_voltage", default=current_voltage): vol.All(vol.Coerce(float), vol.Range(min=2.5, max=4.5)),
                    vol.Optional("is_charging", default=is_charging): bool,
                }
            ),
            errors=errors,
            description_placeholders={
                "current_voltage": str(current_voltage),
                "charging_status": "Charging" if is_charging else "Idle",
            },
        )

    async def async_step_bike(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage bike ride-tuning settings (stored on the bike itself)."""
        coordinator = self.hass.data[DOMAIN].get(self.config_entry.entry_id)
        entries: dict[int, dict[str, Any]] = {}
        if coordinator is not None:
            # If bike is offline, try to connect with a longer timeout (90s)
            if not coordinator.is_online:
                _LOGGER.debug("Bike offline, attempting to connect for ride tuning...")
                try:
                    # Public coordinator entry point; serialized against the
                    # poll cycle so two setups cannot race
                    await coordinator.async_connect(timeout=90.0)
                except asyncio.TimeoutError:
                    _LOGGER.warning("Connection attempt timed out after 90 seconds")
                except Exception:  # pylint: disable=broad-except
                    _LOGGER.warning("Failed to connect to bike for ride tuning")
            
            try:
                tuning = await coordinator.async_get_ride_tuning()
            except Exception:  # pylint: disable=broad-except
                tuning = coordinator.ride_tuning_data
            entries = {e["id"]: e for e in (tuning or [])}

        state: dict[str, Any] = (coordinator.data or {}) if coordinator is not None else {}
        modes = [("eco", 1), ("trail", 3), ("sport", 4), ("boost", 5)]

        if user_input is not None:
            # Section-based forms (HA >= 2026.12) submit nested dicts;
            # flatten them so the rest of this handler works unchanged.
            if isinstance(user_input.get("ride_tuning"), dict):
                _flat: dict[str, Any] = {}
                for _sec in ("ride_tuning", "experience", "throttle_sync", "speed_limits"):
                    _sec_data = user_input.get(_sec)
                    if isinstance(_sec_data, dict):
                        _flat.update(_sec_data)
                user_input = _flat
            # Bike connected check handled by BLE; just try the operation
            if coordinator is None:
                return self.async_show_form(
                    step_id="bike",
                    data_schema=self._build_bike_schema(entries, state),
                    errors={"base": "bike_offline"},
                )
            if not entries:
                # Tuning fetch failed and nothing is cached: the form's
                # slider defaults would write 0 to all four ride modes.
                return self.async_show_form(
                    step_id="bike",
                    data_schema=self._build_bike_schema(entries, state),
                    errors={"base": "bike_offline"},
                )
            for prefix, mode_id in modes:
                values = (
                    int(user_input[f"{prefix}_max_torque"]),
                    int(user_input[f"{prefix}_assistance"]),
                    int(user_input[f"{prefix}_assisted_start"]),
                )
                cur = entries.get(mode_id)
                if cur is None or (
                    cur["max_torque"],
                    cur["assistance"],
                    cur["assisted_start"],
                ) != values:
                    await coordinator.async_set_ride_tuning_entry(mode_id, *values)
            # Experience / throttle-sync settings (sendControlCmd items)
            exp_map = {"Slow": 1, "Smooth": 2, "Turbo": 3}
            cur_val = state.get("experience_riding")
            new_val = exp_map.get(user_input.get("experience_riding", ""))
            if cur_val is not None and new_val is not None and new_val != cur_val:
                await coordinator.async_set_experience_riding(new_val)
            cur_val = state.get("experience_throttle")
            new_val = exp_map.get(user_input.get("experience_throttle", ""))
            if cur_val is not None and new_val is not None and new_val != cur_val:
                await coordinator.async_set_experience_throttle(new_val)
            for field, state_key, setter_name in (
                ("throttle_sync_torque", "throttle_sync_torque", "async_set_throttle_sync_torque"),
                ("throttle_sync_cadence", "throttle_sync_cadence", "async_set_throttle_sync_cadence"),
            ):
                cur = state.get(state_key)
                if cur is not None and (user_input.get(field) == "On") != bool(cur):
                    await getattr(coordinator, setter_name)(user_input.get(field) == "On")
            # Speed limits (mph sliders -> km/h wire values)
            def _to_kmh(mph: float) -> int:
                return round(mph * 1.60934)

            def _shown_mph(kmh: float) -> int:
                # Must mirror _to_mph() in _build_bike_schema (clamped + rounded)
                return max(10, min(30, round(kmh * 0.621371)))

            for field, class_no, pedal_key, thr_field, thr_key in (
                ("speed_class1_pedal", 1, "speed_class1_pedal_kmh", None, None),
                ("speed_class2_pedal", 2, "speed_class2_pedal_kmh", "speed_class2_throttle", "speed_class2_throttle_kmh"),
                ("speed_class3_pedal", 3, "speed_class3_pedal_kmh", None, None),
            ):
                pedal_kmh = _to_kmh(float(user_input[field]))
                thr_kmh = _to_kmh(float(user_input[thr_field])) if thr_field else None
                cur_pedal = state.get(pedal_key)
                cur_thr = state.get(thr_key) if thr_key else None
                untouched = (
                    cur_pedal is not None
                    and float(user_input[field]) == _shown_mph(cur_pedal)
                    and (
                        not thr_field
                        or (cur_thr is not None and float(user_input[thr_field]) == _shown_mph(cur_thr))
                    )
                )
                if untouched:
                    # Sliders not moved: mph<->km/h rounding would otherwise
                    # write a slightly different value (e.g. 25 -> 26 km/h).
                    continue
                if cur_pedal is not None and pedal_kmh != cur_pedal:
                    await coordinator.async_set_speed_limit_class(class_no, pedal_kmh, thr_kmh)
                elif thr_key and cur_thr is not None and thr_kmh != cur_thr:
                    await coordinator.async_set_speed_limit_class(class_no, pedal_kmh, thr_kmh)
            await coordinator.async_request_refresh()
            # Ride tuning lives on the bike; keep integration options unchanged
            return self.async_create_entry(
                title="", data=dict(self.config_entry.options)
            )

        return self.async_show_form(
            step_id="bike",
            data_schema=self._build_bike_schema(entries, state),
        )

    def _build_bike_schema(
        self, entries: dict[int, dict[str, Any]], state: dict[str, Any] | None = None
    ) -> Any:
        """Build the ride-tuning form with four sections (Ride Tuning /
        Experience / Throttle Sync / Speed Limits) and slider selectors.

        HA >= 2026.12 serialises config-flow forms from probatio schemas
        and renders section headings via data_entry_flow.section() --
        the raw ha-form list this used to return shows up as an error
        banner with a blank page on those versions. Field labels come
        from translations (options.step.bike.data). On HA without
        probatio/section support, fall back to a flat voluptuous schema
        (same fields, no section headings).
        """
        _state: dict[str, Any] = state or {}

        def _slider(name, default, minimum, maximum, unit=None):
            cfg: dict[str, Any] = {
                "min": minimum, "max": maximum, "step": 1,
                "mode": selector.NumberSelectorMode.SLIDER,
            }
            if unit:
                cfg["unit_of_measurement"] = unit
            return (
                name,
                default,
                selector.NumberSelector(selector.NumberSelectorConfig(**cfg)),
            )

        def _select(name, options, default):
            return (
                name,
                default,
                selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options, mode=selector.SelectSelectorMode.DROPDOWN
                    )
                ),
            )

        ride_specs: list[tuple[str, Any, Any]] = []
        for prefix, mode_id in [("eco", 1), ("trail", 3), ("sport", 4), ("boost", 5)]:
            cur = entries.get(mode_id, {})
            ride_specs.append(_slider(f"{prefix}_max_torque", cur.get("max_torque", 0), 0, 100, "%"))
            ride_specs.append(_slider(f"{prefix}_assistance", cur.get("assistance", 0), 0, 100, "%"))
            ride_specs.append(_slider(f"{prefix}_assisted_start", cur.get("assisted_start", 0), 0, 10))

        exp_labels = {1: "Slow", 2: "Smooth", 3: "Turbo"}
        exp_specs: list[tuple[str, Any, Any]] = [
            _select("experience_riding", ["Slow", "Smooth", "Turbo"],
                    exp_labels.get(_state.get("experience_riding"), "Smooth")),
            _select("experience_throttle", ["Slow", "Smooth", "Turbo"],
                    exp_labels.get(_state.get("experience_throttle"), "Smooth")),
        ]
        sync_specs: list[tuple[str, Any, Any]] = [
            _select("throttle_sync_torque", ["Off", "On"],
                    "On" if _state.get("throttle_sync_torque") else "Off"),
            _select("throttle_sync_cadence", ["Off", "On"],
                    "On" if _state.get("throttle_sync_cadence") else "Off"),
        ]

        def _to_mph(kmh: Any, fallback: int) -> int:
            if kmh is None:
                return fallback
            return max(10, min(30, round(kmh * 0.621371)))

        speed_specs: list[tuple[str, Any, Any]] = [
            _slider("speed_class1_pedal", _to_mph(_state.get("speed_class1_pedal_kmh"), 20), 10, 30, "mph"),
            _slider("speed_class2_pedal", _to_mph(_state.get("speed_class2_pedal_kmh"), 20), 10, 30, "mph"),
            _slider("speed_class2_throttle", _to_mph(_state.get("speed_class2_throttle_kmh"), 20), 10, 30, "mph"),
            _slider("speed_class3_pedal", _to_mph(_state.get("speed_class3_pedal_kmh"), 28), 10, 30, "mph"),
        ]

        sections = [
            ("ride_tuning", ride_specs),
            ("experience", exp_specs),
            ("throttle_sync", sync_specs),
            ("speed_limits", speed_specs),
        ]

        if _HAS_SECTION_API:
            schema_dict: dict[Any, Any] = {}
            for sec_name, specs in sections:
                inner: dict[Any, Any] = {}
                for fname, fdefault, fsel in specs:
                    inner[probatio.Optional(fname, default=fdefault)] = fsel
                schema_dict[probatio.Required(sec_name)] = flow_section(
                    probatio.Schema(inner), {"collapsed": False}
                )
            return probatio.Schema(schema_dict)

        flat: dict[Any, Any] = {}
        for _sec_name, specs in sections:
            for fname, fdefault, fsel in specs:
                flat[vol.Optional(fname, default=fdefault)] = fsel
        return vol.Schema(flat)

    def _adjust_curve_at_voltage(self, curve: list[list[float]], voltage: float, target_soc: int) -> list[list[float]]:
        """Adjust curve so that given voltage maps to target SOC using linear interpolation."""
        if not curve:
            return curve

        # Filter valid 2-element points and sort by voltage descending
        valid_curve = [p for p in curve if isinstance(p, (list, tuple)) and len(p) == 2]
        if len(valid_curve) < 2:
            return curve
        sorted_curve = sorted(valid_curve, key=lambda x: x[0], reverse=True)

        # Find the two points that bracket the voltage
        lower_point = None
        upper_point = None

        for i, point in enumerate(sorted_curve):
            v, soc = point[0], point[1]
            if v <= voltage:
                lower_point = (v, soc)
                if i > 0:
                    upper_point = (sorted_curve[i - 1][0], sorted_curve[i - 1][1])
                break
        else:
            # Voltage is below all points
            lower_point = (sorted_curve[-1][0], sorted_curve[-1][1])
            upper_point = (sorted_curve[-2][0], sorted_curve[-2][1])

        if lower_point is None or upper_point is None:
            return curve

        # Interpolate to find what SOC the voltage currently maps to
        v_lower, soc_lower = lower_point
        v_upper, soc_upper = upper_point

        if v_upper == v_lower:
            return curve

        current_soc = soc_lower + (soc_upper - soc_lower) * (voltage - v_lower) / (v_upper - v_lower)

        # Calculate adjustment factor
        soc_diff = target_soc - current_soc

        # Shift all SOC values by the difference
        adjusted = []
        for point in curve:
            if isinstance(point, (list, tuple)) and len(point) == 2:
                v, soc = point[0], point[1]
                new_soc = max(0, min(100, soc + soc_diff))
                adjusted.append([v, round(new_soc)])
            else:
                adjusted.append(point)

        # Sort by voltage descending
        adjusted.sort(key=lambda x: x[0] if isinstance(x, (list, tuple)) and len(x) > 0 else 0, reverse=True)

        return adjusted

    def _build_schema(self) -> vol.Schema:
        """Build the options schema with current values pre-populated."""
        # Get current curve values
        charging_curve = self.config_entry.options.get(CONF_CHARGING_CURVE)
        idle_curve = self.config_entry.options.get(CONF_IDLE_CURVE)

        # Curves are stored as JSON strings in options (from text field input)
        # Only json.dumps if it's a Python list; if already a string, use as-is
        def curve_to_json(curve):
            if curve is None:
                return ""
            if isinstance(curve, str):
                # Already a JSON string from user input - use as-is
                return curve
            # It's a Python list - serialize to JSON
            return json.dumps(curve, indent=2)

        charging_json = curve_to_json(charging_curve)
        idle_json = curve_to_json(idle_curve)

        return vol.Schema(
            {
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=self.config_entry.options.get(
                        CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=30, max=3600)),
                vol.Optional(
                    CONF_BATTERY_DATA_SOURCE,
                    default=self.config_entry.options.get(
                        CONF_BATTERY_DATA_SOURCE, "curve"
                    ),
                ): vol.In(BATTERY_DATA_SOURCES),
                vol.Optional(
                    CONF_CURVE_PRESET,
                    default=self.config_entry.options.get(
                        CONF_CURVE_PRESET, "velotric_default"
                    ),
                ): vol.In({k: v["name"] for k, v in CURVE_PRESETS.items()}),
                vol.Optional(
                    CONF_CHARGING_CURVE,
                    default=charging_json,
                ): str,
                vol.Optional(
                    CONF_IDLE_CURVE,
                    default=idle_json,
                ): str,
                vol.Optional(
                    CONF_OFFLINE_TIMEOUT,
                    default=self.config_entry.options.get(
                        CONF_OFFLINE_TIMEOUT, 300
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
                vol.Optional(
                    CONF_CHARGE_CURRENT_A,
                    default=self.config_entry.options.get(
                        CONF_CHARGE_CURRENT_A, DEFAULT_CHARGE_CURRENT_A
                    ),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=10.0)),
                vol.Optional(
                    CONF_SET_TIME,
                    default=self.config_entry.options.get(
                        CONF_SET_TIME, DEFAULT_SET_TIME
                    ),
                ): bool,
                vol.Optional(
                    CONF_LOG_RAW_FRAMES,
                    default=self.config_entry.options.get(
                        CONF_LOG_RAW_FRAMES, DEFAULT_LOG_RAW_FRAMES
                    ),
                ): bool,
                # Calibration button
                vol.Optional("calibrate", default=False): bool,
            },
        )


class VelotricConnectionError(HomeAssistantError):
    """Error to indicate a connection error with the Velotric bike."""