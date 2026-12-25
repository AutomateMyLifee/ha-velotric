"""Binary sensor entities for Velotric E-Bike."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import VelotricCoordinator

_LOGGER = logging.getLogger(__name__)


def _safe_get(data: Optional[Dict], key: str, default: Any = None) -> Any:
    """Safely get value from data dict, returning default if data is None."""
    if data is None:
        return default
    return data.get(key, default)


async def async_setup_entry(
    hass,
    entry: ConfigEntry,
    async_add_entities,
):
    """Set up Velotric binary sensors."""
    coordinator: VelotricCoordinator = hass.data[DOMAIN][entry.entry_id]

    async_add_entities(
        [
            VelotricChargingBinarySensor(coordinator),
            VelotricOnlineBinarySensor(coordinator),
            VelotricLightsBinarySensor(coordinator),
        ]
    )


class _VelotricBinarySensorBase(CoordinatorEntity, BinarySensorEntity):
    """Base class for Velotric binary sensors."""

    def __init__(
        self,
        coordinator: "VelotricCoordinator",
        unique_key: str,
        name: str,
        device_class: BinarySensorDeviceClass,
        icon: str,
        diagnostic: bool = False,
    ):
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_{unique_key}"
        self._attr_name = name
        self._attr_device_class = device_class
        self._attr_icon = icon
        if diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.mac)},
            sw_version="",
            connections={(("mac", self.coordinator.mac.upper()))},
            name=self.coordinator.entry.title,
            manufacturer="Velotric",
            model="Tempo",
        )

    @property
    def available(self) -> bool:
        """Return True if the coordinator has updated successfully."""
        return self.coordinator.last_update_success


class VelotricChargingBinarySensor(_VelotricBinarySensorBase):
    """Binary sensor for charging state."""

    def __init__(self, coordinator: "VelotricCoordinator"):
        """Initialize the charging sensor."""
        super().__init__(
            coordinator,
            "charging",
            "Charging",
            BinarySensorDeviceClass.BATTERY_CHARGING,
            "mdi:battery-charging",
        )

    @property
    def is_on(self) -> bool:
        """Return True if the bike is charging."""
        data = self.coordinator.data
        if data is None:
            return False
        # Only report charging when the bike is online (charge status only valid if online)
        return _safe_get(data, "is_charging", False) and self.coordinator.is_online

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return extra attributes for charging binary sensor."""
        attrs: Dict[str, Any] = {}
        data = self.coordinator.data
        if data is None:
            return attrs
        return {
            "cable_connected": _safe_get(data, "cable_connected", False),
        }


class VelotricOnlineBinarySensor(_VelotricBinarySensorBase):
    """Binary sensor for online/offline status."""

    def __init__(self, coordinator: "VelotricCoordinator"):
        """Initialize the online sensor."""
        super().__init__(
            coordinator,
            "online",
            "Online",
            BinarySensorDeviceClass.CONNECTIVITY,
            "mdi:wifi",
            diagnostic=True,
        )

    @property
    def is_on(self) -> bool:
        """Return True if the bike is connected."""
        return self.coordinator.is_online


class VelotricLightsBinarySensor(_VelotricBinarySensorBase):
    """Binary sensor for light state (73/01 riding data d[9])."""

    def __init__(self, coordinator: "VelotricCoordinator"):
        """Initialize the lights sensor."""
        super().__init__(
            coordinator,
            "lights_on",
            "Lights",
            BinarySensorDeviceClass.LIGHT,
            "mdi:lightbulb",
            diagnostic=True,
        )

    @property
    def is_on(self) -> Optional[bool]:
        """Return True if the lights are on, None if unknown."""
        data = self.coordinator.data
        if data is None:
            return None
        value = _safe_get(data, "lights_on", None)
        if value is None:
            return None
        return bool(value)