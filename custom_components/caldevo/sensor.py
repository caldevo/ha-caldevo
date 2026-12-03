"""Valve position and transmission status of each room, and the alarm inbox of the organisation."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import TransmissionStatus
from .coordinator import CaldevoConfigEntry, CaldevoCoordinator
from .entity import CaldevoOrganisationEntity, CaldevoRoomEntity, async_add_room_entities

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: CaldevoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if coordinator.data.organisation.is_caretaker:
        async_add_entities([CaldevoOpenAlarmsSensor(coordinator)])

    def create(coordinator: CaldevoCoordinator, room_id: int) -> Iterable[Entity]:
        return [
            CaldevoValvePositionSensor(coordinator, room_id),
            CaldevoTransmissionStatusSensor(coordinator, room_id),
        ]

    async_add_room_entities(entry, async_add_entities, create)


class CaldevoValvePositionSensor(CaldevoRoomEntity, SensorEntity):
    """Measured valve opening; of interest to caretakers, so only enabled for them by default."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_translation_key = "valve_position"

    def __init__(self, coordinator: CaldevoCoordinator, room_id: int) -> None:
        super().__init__(coordinator, room_id, "valve_position")
        self._attr_entity_registry_enabled_default = coordinator.data.organisation.is_caretaker

    @property
    def native_value(self) -> float | None:
        return self.room.valve_position


class CaldevoTransmissionStatusSensor(CaldevoRoomEntity, SensorEntity):
    """Whether the thermostats have received the latest target temperature (it takes minutes)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_options = [status.value for status in TransmissionStatus]
    _attr_translation_key = "transmission"

    def __init__(self, coordinator: CaldevoCoordinator, room_id: int) -> None:
        super().__init__(coordinator, room_id, "transmission")

    @property
    def native_value(self) -> str | None:
        status = self.room.transmission_status
        return status.value if status else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"last_contact": self.room.last_contact_at}


# State attributes are limited to 16 KiB in the recorder; the state carries the full count.
MAX_ALARMS_IN_ATTRIBUTES = 20


class CaldevoOpenAlarmsSensor(CaldevoOrganisationEntity, SensorEntity):
    """The alarm inbox of a caretaker: number of pending alarms, the newest ones in the attributes."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: CaldevoCoordinator) -> None:
        super().__init__(coordinator, "open_alarms")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.alarms)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "alarms": [
                {
                    "room": alarm.room_name,
                    "device": alarm.device_name,
                    "type": alarm.type,
                    "category": alarm.category,
                    "since": alarm.since,
                    "in_progress": alarm.in_progress_since is not None,
                }
                # The API sorts oldest first.
                for alarm in reversed(self.coordinator.data.alarms[-MAX_ALARMS_IN_ATTRIBUTES:])
            ]
        }
