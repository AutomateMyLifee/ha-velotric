"""Sensor entities for Velotric E-Bike."""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)

try:
    FIRMWARE_DEVICE_CLASS = SensorDeviceClass.FIRMWARE
except AttributeError:
    FIRMWARE_DEVICE_CLASS = None
from homeassistant.config_entries import ConfigEntry
from homeassistant.util import dt as dt_util
from homeassistant.const import (
    PERCENTAGE,
    UnitOfElectricPotential,
    UnitOfElectricCurrent,
    UnitOfPower,
    UnitOfLength,
    UnitOfTime,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    SENSOR_TYPES,
    CONF_BATTERY_DATA_SOURCE,
    CONF_CHARGE_CURRENT_A,
    DEFAULT_CHARGE_CURRENT_A,
    CHARGE_MODEL_CC_RATE_PER_H,
    CHARGE_MODEL_TAPER_START_SOC,
    CHARGE_MODEL_TAPER_K,
    CHARGE_MODEL_CALIBRATION_CURRENT_A,
)
from .coordinator import VelotricCoordinator

_LOGGER = logging.getLogger(__name__)


def _safe_get(data: Optional[Dict], key: str, default: Any = None) -> Any:
    """Safely get value from data dict, returning default if data is None."""
    if data is None:
        return default
    return data.get(key, default)


def _round_1dp(value: Optional[float]) -> Optional[float]:
    """Round to 1 decimal place."""
    if value is None:
        return None
    return round(value, 1)


def _round_2dp(value: Optional[float]) -> Optional[float]:
    """Round to 2 decimal places."""
    if value is None:
        return None
    return round(value, 2)


def _round_3dp(value: Optional[float]) -> Optional[float]:
    """Round to 3 decimal places."""
    if value is None:
        return None
    return round(value, 3)


async def async_setup_entry(
    hass,
    entry: ConfigEntry,
    async_add_entities,
):
    """Set up Velotric sensors."""
    coordinator: VelotricCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: List[SensorEntity] = []

    # Main battery sensor (uses selected data source)
    entities.append(VelotricBatterySensor(coordinator))

    # Main sensors
    for sensor_key in [
        "delta_voltage",
        "charge_time_to_full",
        "charge_time_complete",
        "odometer",
    ]:
        if sensor_key in SENSOR_TYPES:
            entities.append(VelotricSensor(coordinator, sensor_key))

    # Diagnostic sensors
    for sensor_key in [
        "pack_voltage",
        "avg_cell_voltage",
        "speed_limit",
        "controller_temp",
        # v0.4.0: newly decoded telemetry (73/01 riding bus, 73/02 battery
        # main, 73/03 battery detail)
        "battery_temp",
        "motor_temp",
        "cell_temp_1",
        "cell_temp_2",
        "cell_temp_3",
        "mos_temp",
        "remaining_capacity",
        "battery_health",
        "max_discharge_current",
        "charge_time_remaining",
        "battery_current",
        "battery_bus_voltage",
        "controller_bus_current",
        "controller_bus_voltage",
        "controller_power",
        "pedal_power",
        "display_bus_voltage",
        "cadence",
        "speed",
        "throttle",
        "brake",
        "lights_on",
        "fault_code",
        "warning_code",
    ]:
        if sensor_key in SENSOR_TYPES:
            entities.append(VelotricSensor(coordinator, sensor_key))

    # Firmware version sensors (diagnostics)
    for fw_key in ["display", "motor", "bms", "bluetooth", "ui", "manager"]:
        entities.append(VelotricFirmwareSensor(coordinator, fw_key))

    # Binary sensors
    entities.append(VelotricChargingBinarySensor(coordinator))
    entities.append(VelotricOnlineBinarySensor(coordinator))

    async_add_entities(entities)


class VelotricBatterySensor(CoordinatorEntity, SensorEntity):
    """Main battery sensor - uses selected data source (curve or reported)."""

    def __init__(self, coordinator: "VelotricCoordinator"):
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_battery"
        self._attr_name = "Battery"
        self._attr_device_class = SensorDeviceClass.BATTERY
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = PERCENTAGE

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.mac)},
            sw_version="",
            connections={("mac", self.coordinator.mac.upper())},
            name=self.coordinator.entry.title,
            manufacturer="Velotric",
            model="Tempo",
        )

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        if data is None:
            return None

        # Get the selected battery data source from config entry
        battery_source = self.coordinator.entry.options.get("battery_data_source", "curve")

        if battery_source == "reported":
            # Use the bike's actual reported SOC (0x71 status frame).
            # Unknown (None) until a status frame has been received.
            return _safe_get(self.coordinator.data, "battery_soc_actual")
        else:
            # Use estimated from voltage curve (default)
            return self.coordinator._estimate_soc(
                _safe_get(self.coordinator.data, "avg_cell_voltage", 0),
                _safe_get(self.coordinator.data, "is_charging", False)
            )

    @property
    def icon(self) -> str:
        """Return dynamic icon based on battery level and charging state."""
        data = self.coordinator.data
        if data is None:
            return "mdi:battery-unknown"

        is_charging = _safe_get(data, "is_charging", False)
        battery_level = self.native_value

        if battery_level is None:
            return "mdi:battery-unknown"

        if is_charging:
            return "mdi:battery-charging"

        # Battery level icons (10% increments)
        if battery_level <= 5:
            return "mdi:battery-outline"
        elif battery_level <= 15:
            return "mdi:battery-10"
        elif battery_level <= 25:
            return "mdi:battery-20"
        elif battery_level <= 35:
            return "mdi:battery-30"
        elif battery_level <= 45:
            return "mdi:battery-40"
        elif battery_level <= 55:
            return "mdi:battery-50"
        elif battery_level <= 65:
            return "mdi:battery-60"
        elif battery_level <= 75:
            return "mdi:battery-70"
        elif battery_level <= 85:
            return "mdi:battery-80"
        elif battery_level <= 95:
            return "mdi:battery-90"
        else:
            return "mdi:battery"

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra attributes."""
        attrs = {}
        data = self.coordinator.data
        if data is None:
            return attrs

        battery_source = self.coordinator.entry.options.get("battery_data_source", "curve")
        attrs["data_source"] = "Reported" if battery_source == "reported" else "Voltage Curve"

        # Always expose both values for comparison: reported = bike's own
        # SOC from the status frame, estimated = voltage-curve estimate.
        actual_soc = _safe_get(data, "battery_soc_actual")
        if actual_soc is not None:
            attrs["reported_soc"] = actual_soc
        avg_v = _safe_get(data, "avg_cell_voltage", 0)
        if avg_v is not None and 2.0 <= avg_v <= 5.0:
            attrs["estimated_soc"] = self.coordinator._estimate_soc(
                avg_v, _safe_get(data, "is_charging", False)
            )

        return attrs


def _charge_time_minutes(
    soc_percent: float,
    current_a: float,
) -> int:
    """Estimate minutes to 100% SOC with the calibrated charge-rate model.

    Rate-based model recalibrated 2026-12-23 to the top-end capture
    (captures/charge_curve_2.csv, 87%->100%, 63.2 min):

    * Below ``CHARGE_MODEL_TAPER_START_SOC``: constant charge rate
      (measured 20.36 %/h at 2.17 A).
    * Above it: exponential CV taper ``rate(s) = rate_cc *
      exp(-K * (s - S0))``, integrated in closed form.

    Matches curve_2 within ~2 min (87%: 64 vs 63 observed, 94%: 42 vs 42).
    The cold 2026-12-19 session (charge_curve_1.csv) tapered earlier (~80%
    vs ~91%); one parameter set cannot fit both, so a cold pack charges a
    little faster than predicted here. Time scales with
    ``CHARGE_MODEL_CALIBRATION_CURRENT_A / current_a``.
    """
    if current_a <= 0:
        return 0
    soc = max(0.0, min(100.0, float(soc_percent)))
    if soc >= 100.0:
        return 0

    rate_cc = CHARGE_MODEL_CC_RATE_PER_H * (
        current_a / CHARGE_MODEL_CALIBRATION_CURRENT_A
    )
    s0 = CHARGE_MODEL_TAPER_START_SOC
    k = CHARGE_MODEL_TAPER_K
    if soc < s0:
        hours = (s0 - soc) / rate_cc + (
            math.exp(k * (100.0 - s0)) - 1.0
        ) / (rate_cc * k)
    else:
        hours = (math.exp(k * (100.0 - s0)) - math.exp(k * (soc - s0))) / (
            rate_cc * k
        )
    return round(hours * 60)


class VelotricSensor(CoordinatorEntity, SensorEntity):
    """Base Velotric sensor."""

    def __init__(self, coordinator: "VelotricCoordinator", sensor_key: str):
        super().__init__(coordinator)
        self._sensor_key = sensor_key
        self._attr_unique_id = f"{coordinator.mac}_{sensor_key}"
        self._attr_name = SENSOR_TYPES[sensor_key]["name"]
        self._attr_icon = SENSOR_TYPES[sensor_key].get("icon")
        self._attr_device_class = SENSOR_TYPES[sensor_key].get("device_class")
        # state_class MEASUREMENT is incompatible with timestamp device_class;
        # only set it for sensors without a timestamp device_class
        if self._attr_device_class != SensorDeviceClass.TIMESTAMP:
            self._attr_state_class = SensorStateClass.MEASUREMENT

        # Diagnostic sensors - set entity_category from SENSOR_TYPES if defined
        sensor_type = SENSOR_TYPES.get(sensor_key, {})
        if sensor_type.get("entity_category") == "diagnostic":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        elif sensor_key in ("delta_voltage", "charge_current_raw", "trip_distance", "battery_estimated", "battery_reported", "pack_voltage", "avg_cell_voltage", "speed_limit", "controller_temp"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

        # Set units
        if "unit" in SENSOR_TYPES[sensor_key]:
            unit = SENSOR_TYPES[sensor_key]["unit"]
            if unit == "%":
                self._attr_native_unit_of_measurement = PERCENTAGE
            elif unit == "V":
                self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
            elif unit == "mV":
                try:
                    self._attr_native_unit_of_measurement = UnitOfElectricPotential.MILLIVOLT
                except AttributeError:
                    self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
            elif unit == "km":
                self._attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
            elif unit == "min":
                self._attr_native_unit_of_measurement = UnitOfTime.MINUTES
            elif unit == "°F":
                self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
            elif unit == "kmh":
                self._attr_native_unit_of_measurement = UnitOfSpeed.KILOMETERS_PER_HOUR
            elif unit == "raw":
                self._attr_native_unit_of_measurement = None
            elif unit == "mAh":
                self._attr_native_unit_of_measurement = "mAh"
            elif unit == "A":
                self._attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
            elif unit == "W":
                self._attr_native_unit_of_measurement = UnitOfPower.WATT
            elif unit == "RPM":
                self._attr_native_unit_of_measurement = "RPM"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.mac)},
            sw_version="",
            connections={("mac", self.coordinator.mac.upper())},
            name=self.coordinator.entry.title,
            manufacturer="Velotric",
            model="Tempo",
        )

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> Any:
        return self._get_value()

    def _get_value(self) -> Any:
        data = self.coordinator.data
        if data is None:
            return None
        key = self._sensor_key

        if key == "battery_estimated":
            # Only estimate when reading is valid
            if self.coordinator.data.get("valid_battery_reading"):
                return self.coordinator._estimate_soc(
                    _safe_get(data, "avg_cell_voltage", 0),
                    _safe_get(data, "is_charging", False)
                )
            # Invalid reading: fall back to reported SOC
            return _safe_get(data, "battery_reported", 0)
        elif key == "battery_reported":
            return _safe_get(data, "battery_reported", 0)
        elif key == "pack_voltage":
            pack_v = _safe_get(data, "pack_voltage_scaled", 0)
            if pack_v is None or not (20.0 <= pack_v <= 50.0):
                return None
            return _round_1dp(pack_v)
        elif key == "avg_cell_voltage":
            # Filter out invalid readings (< 2V, > 5V, or 0)
            avg_cell_v = _safe_get(data, "avg_cell_voltage", 0)
            if avg_cell_v < 2.0 or avg_cell_v > 5.0:
                return None
            return _round_3dp(avg_cell_v)
        elif key == "delta_voltage":
            # Return in mV (value from coordinator is in V, convert to mV).
            # No valid cell data -> unavailable rather than a misleading 0.
            if not _safe_get(data, "cell_voltages_scaled", []):
                return None
            val = _safe_get(data, "delta_voltage_scaled", 0) or 0
            return _round_2dp(val * 1000)
        elif key == "charge_current_raw":
            return _safe_get(data, "charge_current_raw", 0)
        elif key == "trip_distance":
            return _round_1dp(_safe_get(data, "trip_distance_km", 0))
        elif key == "odometer":
            odo = _safe_get(data, "odometer_km")
            return _round_1dp(odo) if odo is not None else None
        elif key == "speed_limit":
            lim = _safe_get(data, "speed_limit_kmh")
            return lim if lim else None
        elif key == "controller_temp":
            # Controller temp from charge frame payload[16] triplicated.
            # Raw byte runs 10-13F above the bike display (hardware-verified:
            # 65->55, 67->57, 66->53); apply -11 compromise correction.
            temp = _safe_get(data, "controller_temp_f")
            return round(temp - 11) if isinstance(temp, (int, float)) and 0 <= temp <= 200 else None
        # v0.4.0 diagnostic sensors (newly decoded 73/01-73/03 telemetry)
        elif key == "motor_temp":
            return _safe_get(data, "motor_temp_f", None)
        elif key == "battery_temp":
            return _safe_get(data, "battery_temp_f", None)
        elif key == "cell_temp_1":
            return _safe_get(data, "cell_temp_1_f", None)
        elif key == "cell_temp_2":
            return _safe_get(data, "cell_temp_2_f", None)
        elif key == "cell_temp_3":
            return _safe_get(data, "cell_temp_3_f", None)
        elif key == "mos_temp":
            return _safe_get(data, "mos_temp_f", None)
        elif key == "remaining_capacity":
            return _safe_get(data, "remaining_capacity_mah", None)
        elif key == "battery_health":
            return _safe_get(data, "battery_health_percent", None)
        elif key == "max_discharge_current":
            return _safe_get(data, "max_discharge_current_a", None)
        elif key == "charge_time_remaining":
            secs = _safe_get(data, "charge_time_remaining_s", None)
            return round(secs / 60.0, 1) if secs is not None else None
        elif key == "battery_current":
            ma = _safe_get(data, "battery_current_ma", None)
            return round(ma / 1000.0, 2) if ma is not None else None
        elif key == "battery_bus_voltage":
            mv = _safe_get(data, "battery_bus_voltage_mv", None)
            return round(mv / 1000.0, 2) if mv is not None else None
        elif key == "controller_bus_current":
            ma = _safe_get(data, "controller_bus_current_ma", None)
            return round(ma / 1000.0, 2) if ma is not None else None
        elif key == "controller_bus_voltage":
            mv = _safe_get(data, "controller_bus_voltage_mv", None)
            return round(mv / 1000.0, 2) if mv is not None else None
        elif key == "controller_power":
            return _safe_get(data, "controller_power_w", None)
        elif key == "pedal_power":
            return _safe_get(data, "pedal_power_w", None)
        elif key == "display_bus_voltage":
            mv = _safe_get(data, "display_bus_voltage_mv", None)
            return round(mv / 1000.0, 2) if mv is not None else None
        elif key == "cadence":
            return _safe_get(data, "cadence_rpm", None)
        elif key == "speed":
            return _safe_get(data, "speed_kmh", None)
        elif key == "throttle":
            return _safe_get(data, "throttle_raw", None)
        elif key == "brake":
            return _safe_get(data, "brake", None)
        elif key == "lights_on":
            return _safe_get(data, "lights_on", None)
        elif key == "fault_code":
            return _safe_get(data, "system_fault_code", None)
        elif key == "warning_code":
            return _safe_get(data, "system_warning_code", None)
        elif key == "charge_time_to_full":
            return self._calculate_charge_time()
        elif key == "charge_time_complete":
            return self._calculate_charge_complete()
        return None

    def _calculate_charge_time(self) -> Optional[float]:
        """Calculate estimated time to 100% charge.

        Uses the same SOC the Battery entity currently displays (selected
        data source), the configured charge current option, and the
        calibrated charge-rate model (see ``_charge_time_minutes``). The
        bike does not transmit actual remaining charge time or live charge
        current.
        """
        data = self.coordinator.data
        if data is None:
            return None

        # Mirror the Battery entity's selected data source
        battery_source = self.coordinator.entry.options.get("battery_data_source", "curve")
        actual_soc = _safe_get(data, "battery_soc_actual")
        estimated_soc = _safe_get(data, "battery_estimated")
        if battery_source == "reported":
            current_soc = actual_soc if actual_soc is not None else estimated_soc
        else:
            current_soc = estimated_soc if estimated_soc else actual_soc
        if current_soc is None:
            return None
        if current_soc >= 100:
            return 0

        # Charge current source is the configured amps option, which is
        # initialized from the bike-reported max (2170 mA) on setup/first
        # poll (see coordinator._persist_reported_charge_current).
        try:
            charge_current_a = float(
                self.coordinator.entry.options.get(
                    CONF_CHARGE_CURRENT_A, DEFAULT_CHARGE_CURRENT_A
                )
            )
        except (TypeError, ValueError):
            charge_current_a = DEFAULT_CHARGE_CURRENT_A
        if not charge_current_a:
            charge_current_a = DEFAULT_CHARGE_CURRENT_A

        return _charge_time_minutes(current_soc, charge_current_a)

    def _calculate_charge_complete(self) -> Optional[datetime]:
        """Calculate datetime when charge will complete."""
        minutes = self._calculate_charge_time()
        if minutes is None or minutes <= 0:
            return None
        from datetime import datetime, timedelta
        return dt_util.now() + timedelta(minutes=minutes)

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra attributes."""
        attrs = {}
        data = self.coordinator.data
        if data is None:
            return attrs

        if self._sensor_key == "battery_estimated":
            cell_voltages = _safe_get(data, "cell_voltages_scaled", [])
            attrs["cell_voltages"] = [_round_3dp(v) for v in cell_voltages]
            # Individual cell voltages as separate attributes
            for i, v in enumerate(cell_voltages):
                attrs[f"cell_{i+1}_voltage"] = _round_3dp(v)

        elif self._sensor_key == "pack_voltage":
            cell_voltages = _safe_get(data, "cell_voltages_scaled", [])
            attrs["cell_voltages"] = [_round_3dp(v) for v in cell_voltages]
            # Individual cell voltages as separate attributes
            for i, v in enumerate(cell_voltages):
                attrs[f"cell_{i+1}_voltage"] = _round_3dp(v)
            avg_cell_v = _safe_get(data, "avg_cell_voltage_scaled", 0)
            if avg_cell_v is not None and 2.0 <= avg_cell_v <= 5.0:
                attrs["avg_cell_voltage"] = _round_3dp(avg_cell_v)
            if cell_voltages:
                attrs["delta_voltage"] = _round_2dp(_safe_get(data, "delta_voltage_scaled", 0) * 1000)

        elif self._sensor_key == "battery_reported":
            return attrs

        return attrs


class VelotricChargingBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Binary sensor for charging state."""

    def __init__(self, coordinator: "VelotricCoordinator"):
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_charging"
        self._attr_name = "Charging"
        self._attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
        self._attr_icon = "mdi:battery-charging"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.mac)},
            sw_version="",
            connections={("mac", self.coordinator.mac.upper())},
            name=self.coordinator.entry.title,
            manufacturer="Velotric",
            model="Tempo",
        )

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data
        if data is None:
            return False
        # Only report charging when the bike is online (charge status only valid if online)
        return _safe_get(data, "is_charging", False) and self.coordinator.is_online

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra attributes for charging binary sensor."""
        attrs = {}
        data = self.coordinator.data
        if data is None:
            return attrs
        return {
            "cable_connected": _safe_get(data, "cable_connected", False),
        }


class VelotricOnlineBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Binary sensor for online/offline status."""

    def __init__(self, coordinator: "VelotricCoordinator"):
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_online"
        self._attr_name = "Online"
        self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = "mdi:wifi"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.mac)},
            sw_version="",
            connections={("mac", self.coordinator.mac.upper())},
            name=self.coordinator.entry.title,
            manufacturer="Velotric",
            model="Tempo",
        )

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        return self.coordinator.is_online


class VelotricFirmwareSensor(CoordinatorEntity, SensorEntity):
    """Firmware version sensor (diagnostic)."""

    def __init__(self, coordinator: "VelotricCoordinator", fw_key: str):
        super().__init__(coordinator)
        self._fw_key = fw_key
        self._attr_unique_id = f"{coordinator.mac}_fw_{fw_key}"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        if FIRMWARE_DEVICE_CLASS:
            self._attr_device_class = FIRMWARE_DEVICE_CLASS

        labels = {
            "display": "Display",
            "motor": "Motor Controller",
            "bms": "BMS",
            "bluetooth": "Bluetooth",
            "ui": "UI Display",
            "manager": "Firmware Manager",
        }
        self._attr_name = f"Firmware Version {labels.get(fw_key, fw_key)}"
        self._attr_icon = "mdi:chip"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.mac)},
            sw_version="",
            connections={("mac", self.coordinator.mac.upper())},
            name=self.coordinator.entry.title,
            manufacturer="Velotric",
            model="Tempo",
        )

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> Optional[str]:
        data = self.coordinator.data
        if data is None:
            return None
        firmware = _safe_get(data, "firmware", {})
        return firmware.get(self._fw_key)

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return {}
        firmware = _safe_get(data, "firmware", {})
        return {"all_firmware": firmware}
