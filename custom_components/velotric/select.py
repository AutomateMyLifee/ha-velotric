"""Select entities for Velotric E-Bike controls.

Dropdowns are set from the bike's current values via the 0x71 status
frame and write back to the bike when changed (menu-setting handshake
a4/a6/a7, or a3 for assist level). See ble_frames.md.
"""

import logging
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, ASSIST_MODE_LABELS, ASSIST_MODE_BYTES, ASSIST_LABEL_BY_BYTE
from .coordinator import VelotricCoordinator

_LOGGER = logging.getLogger(__name__)

CLASS_OPTIONS = ["Class 1", "Class 2", "Class 3"]
AUTO_OFF_OPTIONS = ["Off", "5 minutes", "10 minutes", "30 minutes", "60 minutes"]


async def async_setup_entry(hass, entry, async_add_entities):
    """Set up Velotric select entities."""
    coordinator: VelotricCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        VelotricSelect(coordinator, "class"),
        VelotricSelect(coordinator, "assist"),
        VelotricSelect(coordinator, "auto_off"),
        VelotricSelect(coordinator, "sensor_swap"),
        VelotricSelect(coordinator, "brightness"),
    ])


class VelotricSelect(CoordinatorEntity, SelectEntity):
    """Dropdown control backed by a bike setting."""

    def __init__(self, coordinator: "VelotricCoordinator", key: str):
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.mac}_{key}"
        self._attr_entity_category = EntityCategory.CONFIG

        if key == "class":
            self._attr_name = "Class"
            self._attr_icon = "mdi:flag-outline"
            self._attr_options = CLASS_OPTIONS
        elif key == "assist":
            self._attr_name = "Assist Level"
            self._attr_icon = "mdi:gauge"
            # Pulse sits above Off, mirroring the app's assist picker.
            # Pulse is not an assist byte — it's menu-setting item 0x20
            # (see coordinator.async_set_pulse_mode); state is
            # optimistic (no BLE readback byte identified).
            self._attr_options = ["Pulse"] + list(ASSIST_MODE_LABELS)
        elif key == "auto_off":
            self._attr_name = "Auto Power Off"
            self._attr_icon = "mdi:timer-off-outline"
            self._attr_options = AUTO_OFF_OPTIONS
        elif key == "sensor_swap":
            self._attr_name = "Sensor Swap Mode"
            self._attr_icon = "mdi:swap-horizontal"
            self._attr_options = ["Torque", "Cadence"]
        elif key == "brightness":
            self._attr_name = "Brightness"
            self._attr_icon = "mdi:brightness-6"
            self._attr_options = ["Auto", "1", "2", "3", "4", "5"]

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
    def current_option(self) -> str | None:
        data = self.coordinator.data or {}
        if self._key == "class":
            value = data.get("class_mode")
            option = f"Class {value}"
            return option if option in self._attr_options else None
        if self._key == "assist":
            if data.get("pulse_mode"):
                return "Pulse"
            value = data.get("assist_mode")
            return ASSIST_LABEL_BY_BYTE.get(value) if isinstance(value, int) else None
        if self._key == "auto_off":
            minutes = data.get("auto_off_minutes")
            if minutes == 0:
                return "Off"
            option = f"{minutes} minutes"
            return option if option in self._attr_options else None
        if self._key == "sensor_swap":
            mode = data.get("sensor_swap_mode")
            return mode.capitalize() if mode in ("torque", "cadence") else None
        if self._key == "brightness":
            level = data.get("brightness_level")
            if level is None:
                return None
            option = "Auto" if level == 0 else str(level)
            return option if option in self._attr_options else None
        return None

    async def async_select_option(self, option: str) -> None:
        coordinator = self.coordinator
        try:
            if self._key == "class":
                ok = await coordinator.async_set_class(int(option.split()[-1]))
            elif self._key == "assist":
                if option == "Pulse":
                    ok = await coordinator.async_set_pulse_mode(True)
                else:
                    # Leaving Pulse: turn it off before applying the level
                    if coordinator.data and coordinator.data.get("pulse_mode"):
                        ok = await coordinator.async_set_pulse_mode(False)
                        if not ok:
                            raise HomeAssistantError(
                                "Failed to disable Pulse Mode on the bike."
                            )
                    ok = await coordinator.async_set_assist_level(
                        ASSIST_MODE_BYTES[option]
                    )
            elif self._key == "auto_off":
                minutes = 0 if option == "Off" else int(option.split()[0])
                ok = await coordinator.async_set_auto_off(minutes)
            elif self._key == "sensor_swap":
                ok = await coordinator.async_set_sensor_swap(option == "Cadence")
            elif self._key == "brightness":
                ok = await coordinator.async_set_brightness(
                    0 if option == "Auto" else int(option)
                )
            else:
                ok = False
        except Exception as ex:  # pylint: disable=broad-except
            raise HomeAssistantError(
                "Failed to send setting to bike"
            ) from ex

        if not ok:
            raise HomeAssistantError(
                "Failed to send setting to bike. Make sure the bike is on and nearby."
            )
        await coordinator.async_request_refresh()
