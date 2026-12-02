"""Alarm and heat schedule state of each caldevo room."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import CaldevoConfigEntry, CaldevoCoordinator
from .entity import CaldevoRoomEntity, async_add_room_entities

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: CaldevoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_room_entities(
        entry,
        async_add_entities,
        lambda coordinator, room_id: [
            CaldevoRoomAlarmBinarySensor(coordinator, room_id),
            CaldevoRoomHeatScheduleBinarySensor(coordinator, room_id),
        ],
    )


class CaldevoRoomAlarmBinarySensor(CaldevoRoomEntity, BinarySensorEntity):
    """On while the room has pending alarms the user sees: room users only those affecting the room (ADR0024)."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "alarm"

    def __init__(self, coordinator: CaldevoCoordinator, room_id: int) -> None:
        super().__init__(coordinator, room_id, "alarm")

    @property
    def is_on(self) -> bool:
        return self.room.active_alarm_count > 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "count": self.room.active_alarm_count,
            "indicator": self.room.alarm_indicator,
        }


class CaldevoRoomHeatScheduleBinarySensor(CaldevoRoomEntity, BinarySensorEntity):
    """On while the room follows an enabled heat schedule."""

    _attr_translation_key = "heat_schedule"

    def __init__(self, coordinator: CaldevoCoordinator, room_id: int) -> None:
        super().__init__(coordinator, room_id, "heat_schedule")

    @property
    def is_on(self) -> bool:
        return self.room.heat_schedule.active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        schedule = self.room.heat_schedule
        return {
            "next_change": schedule.next_change_at,
            "next_target_temperature": schedule.next_target_temperature,
            "paused_until": schedule.paused_until,
        }
