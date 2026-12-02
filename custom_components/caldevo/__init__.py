"""The caldevo integration: rooms of a caldevo organisation as thermostats in Home Assistant."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CaldevoApiClient
from .const import CONF_REFRESH_TOKEN, CONF_SERVER
from .coordinator import CaldevoConfigEntry, CaldevoCoordinator
from .entity import room_id_from_device

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: CaldevoConfigEntry) -> bool:
    """Set up caldevo from a config entry."""

    def store_refresh_token(refresh_token: str) -> None:
        # Refresh tokens rotate; persist each successor at once so a restart continues with a valid one.
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: refresh_token})

    api = CaldevoApiClient(
        async_get_clientsession(hass),
        entry.data[CONF_SERVER],
        entry.data[CONF_REFRESH_TOKEN],
        on_refresh_token=store_refresh_token,
    )
    coordinator = CaldevoCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CaldevoConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: CaldevoConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow removing the device of a room that is gone or filtered out; the organisation device stays."""
    room_id = room_id_from_device(entry, device_entry)
    return room_id is not None and room_id not in entry.runtime_data.data.rooms
