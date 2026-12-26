"""Switch entities for Velotric E-Bike controls.

Auto (sensing) light state comes from the 0x71 status frame
(data[14]) and is written via sendSettingCmd(3, value) — an a4
frame [03, 00, <1=on|0=off>] with the a6/a7 handshake.
See ble_frames.md.
"""

import logging

from homeassistant.components.switch import SwitchEntity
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
    """Set up Velotric switch entities."""
    coordinator: VelotricCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([VelotricAutoLightSwitch(coordinator)])


class VelotricAutoLightSwitch(CoordinatorEntity[VelotricCoordinator], SwitchEntity):
    """Auto (sensing) light switch."""

    _attr_has_entity_name = True
    _attr_translation_key = "auto_light"
    _attr_name = "Auto Light"
    _attr_icon = "mdi:lightbulb-auto"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: VelotricCoordinator) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.mac}_auto_light"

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
    def is_on(self) -> bool | None:
        """Return true if auto light is on."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("auto_light")

    async def _async_set(self, on: bool) -> None:
        ok = await self.coordinator.async_set_auto_light(on)
        if not ok:
            raise HomeAssistantError(
                "Failed to send setting to bike. Make sure the bike is on and nearby."
            )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs) -> None:
        """Turn auto light on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        """Turn auto light off."""
        await self._async_set(False)
