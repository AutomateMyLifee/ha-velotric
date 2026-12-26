"""Button entities for Velotric E-Bike controls."""

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import VelotricCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Velotric button entities."""
    coordinator: VelotricCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([VelotricResetTripButton(coordinator)])


class VelotricResetTripButton(CoordinatorEntity[VelotricCoordinator], ButtonEntity):
    """Reset Trip button: zeroes HA's trip meter.

    The bike exposes no clear-trip BLE command (its own display trip
    is cleared from the bike menu), so this re-baselines the odometer
    delta that the Trip Distance sensor computes. Requires a status
    frame with the current odometer (one poll after connect).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "reset_trip"
    _attr_name = "Reset Trip"
    _attr_icon = "mdi:counter-reset"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: VelotricCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_reset_trip"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info."""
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

    async def async_press(self) -> None:
        """Handle the button press."""
        ok = await self.coordinator.async_reset_trip()
        if not ok:
            raise HomeAssistantError(
                "No odometer reading yet — wait for one poll cycle after connecting."
            )
        await self.coordinator.async_request_refresh()
