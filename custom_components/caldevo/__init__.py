"""The caldevo integration: rooms of a caldevo organisation as thermostats in Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CaldevoApiClient
from .const import CONF_REFRESH_TOKEN, CONF_SERVER
from .coordinator import CaldevoConfigEntry, CaldevoCoordinator
from .entity import organisation_device_info, room_id_from_device

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: CaldevoConfigEntry) -> bool:
    """Set up caldevo from a config entry."""

    @callback
    def store_refresh_token(refresh_token: str, replaced: str) -> None:
        # Refresh tokens rotate; persist each successor at once so a restart continues with a valid one. Only if the
        # stored token is the one this client replaced: a reauth may have stored a new session's token meanwhile.
        if entry.data[CONF_REFRESH_TOKEN] == replaced:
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

    # Room devices link to the organisation device (via_device), so it must exist before the platforms add rooms.
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(config_entry_id=entry.entry_id, **organisation_device_info(entry))

    @callback
    def sync_devices() -> None:
        _async_sync_devices(hass, entry)

    sync_devices()
    entry.async_on_unload(coordinator.async_add_listener(sync_devices))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CaldevoConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: CaldevoConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow removing the device of a room that is gone; the organisation device stays."""
    room_id = room_id_from_device(entry, device_entry)
    if room_id is None:
        return False
    if entry.state is not ConfigEntryState.LOADED:
        return True
    return room_id not in entry.runtime_data.data.rooms


@callback
def _async_sync_devices(hass: HomeAssistant, entry: CaldevoConfigEntry) -> None:
    """Follow the app: drop devices of deleted or filtered-out rooms, and take over renamed rooms and organisation.

    Names the user set in Home Assistant (``name_by_user``) are left alone.
    """
    data = entry.runtime_data.data
    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        room_id = room_id_from_device(entry, device)
        if room_id is None:
            name = data.organisation.name
        elif room_id in data.rooms:
            name = data.rooms[room_id].name
        else:
            device_registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)
            continue
        if device.name != name:
            device_registry.async_update_device(device.id, name=name)
