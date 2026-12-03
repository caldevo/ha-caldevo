"""Base entities of the caldevo integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import Room
from .const import CONF_SERVER, DOMAIN
from .coordinator import CaldevoConfigEntry, CaldevoCoordinator

MANUFACTURER = "caldevo"


def _scope(entry: CaldevoConfigEntry) -> str:
    """Prefix of unique IDs: rooms are unique per server, and two users may pair the same organisation."""
    assert entry.unique_id is not None
    return entry.unique_id


def organisation_device_identifier(entry: CaldevoConfigEntry) -> tuple[str, str]:
    return (DOMAIN, f"{_scope(entry)}_organisation")


def room_device_identifier(entry: CaldevoConfigEntry, room_id: int) -> tuple[str, str]:
    return (DOMAIN, f"{_scope(entry)}_room_{room_id}")


def room_id_from_device(entry: CaldevoConfigEntry, device: dr.DeviceEntry) -> int | None:
    prefix = f"{_scope(entry)}_room_"
    for domain, identifier in device.identifiers:
        if domain == DOMAIN and identifier.startswith(prefix):
            return int(identifier.removeprefix(prefix))
    return None


def organisation_device_info(entry: CaldevoConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={organisation_device_identifier(entry)},
        name=entry.runtime_data.data.organisation.name,
        manufacturer=MANUFACTURER,
        model="Organisation",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=entry.data[CONF_SERVER],
    )


class CaldevoEntity(CoordinatorEntity[CaldevoCoordinator]):
    _attr_has_entity_name = True


class CaldevoOrganisationEntity(CaldevoEntity):
    """An entity of the organisation device."""

    def __init__(self, coordinator: CaldevoCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{_scope(entry)}_organisation_{key}"
        self._attr_translation_key = key
        self._attr_device_info = organisation_device_info(entry)


class CaldevoRoomEntity(CaldevoEntity):
    """An entity of a room device. Its device is removed once the room is gone or filtered out (see __init__)."""

    def __init__(self, coordinator: CaldevoCoordinator, room_id: int, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self.room_id = room_id
        self._attr_unique_id = f"{_scope(entry)}_room_{room_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={room_device_identifier(entry, room_id)},
            name=self.room.name,
            manufacturer=MANUFACTURER,
            model="Room",
            via_device=organisation_device_identifier(entry),
            configuration_url=entry.data[CONF_SERVER],
        )

    @property
    def room(self) -> Room:
        return self.coordinator.data.rooms[self.room_id]

    @property
    def available(self) -> bool:
        return super().available and self.room_id in self.coordinator.data.rooms


def async_add_room_entities(
    entry: CaldevoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    create: Callable[[CaldevoCoordinator, int], Iterable[Entity]],
) -> None:
    """Add the entities of every room now and of rooms that appear later, e.g. created in the app."""
    coordinator = entry.runtime_data
    known: set[int] = set()

    @callback
    def add_new_rooms() -> None:
        # A room that vanished had its device and entities removed; if it comes back, add it again.
        known.intersection_update(coordinator.data.rooms.keys())
        new = coordinator.data.rooms.keys() - known
        if not new:
            return
        known.update(new)
        async_add_entities(entity for room_id in sorted(new) for entity in create(coordinator, room_id))

    add_new_rooms()
    entry.async_on_unload(coordinator.async_add_listener(add_new_rooms))
