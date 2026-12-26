"""Velotric E-Bike integration for Home Assistant."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady

from .const import DOMAIN, CONF_SET_TIME, CONF_BATTERY_DATA_SOURCE
from .coordinator import VelotricCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "select", "switch", "binary_sensor", "button"]


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate config entries to version 3.

    Bike clock sync and reported (actual) SOC are now the defaults
    (both verified working on hardware).
    """
    if entry.version > 3:
        return False
    if entry.version < 3:
        options = dict(entry.options)
        # Fill in v2->v3 defaults only; never overwrite an explicit
        # user choice (e.g. time-sync disabled or curve-based SOC source)
        options.setdefault(CONF_SET_TIME, True)
        options.setdefault(CONF_BATTERY_DATA_SOURCE, "reported")
        hass.config_entries.async_update_entry(entry, options=options, version=3)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Velotric from a config entry."""
    mac = entry.data.get("mac")
    
    coordinator = VelotricCoordinator(hass, entry, mac=mac)
    
    if not await coordinator.async_connect():
        raise ConfigEntryNotReady("Failed to connect to Velotric bike")
    
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator
    
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    
    # Register Bluetooth callback for automatic reconnection when bike is detected
    await coordinator.async_register_ble_callback()
    
    # Register services (one set for the whole domain; handlers resolve
    # coordinators at call time so a second bike entry can't silently take
    # over and unloaded entries are never touched)
    if not hass.services.has_service(DOMAIN, "force_update"):
        async def handle_force_update(call: ServiceCall):
            """Force an immediate update on all configured bikes."""
            for coord in list(hass.data.get(DOMAIN, {}).values()):
                await coord.async_request_refresh()

        async def handle_send_query(call: ServiceCall):
            """Send a specific query to all configured bikes."""
            query_type = call.data.get("query_type")
            if query_type:
                for coord in list(hass.data.get(DOMAIN, {}).values()):
                    if coord.ble_client is None:
                        _LOGGER.debug(
                            "Skipping %s query for %s: bike not connected",
                            query_type, coord.mac,
                        )
                        continue
                    await coord.ble_client.query(query_type)

        hass.services.async_register(DOMAIN, "force_update", handle_force_update)
        hass.services.async_register(DOMAIN, "send_query", handle_send_query)
    
    # Listen for options updates
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options update without full reload."""
    coordinator: VelotricCoordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.async_update_options()
    # Trigger a refresh with new settings
    await coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    coordinators: dict = hass.data[DOMAIN]
    coordinator: VelotricCoordinator = coordinators.pop(entry.entry_id)
    await coordinator.async_shutdown()

    # Remove domain services when the last entry goes away so they never
    # point at unloaded coordinators.
    if not coordinators:
        for service in ("force_update", "send_query"):
            if hass.services.has_service(DOMAIN, service):
                hass.services.async_remove(DOMAIN, service)

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)