"""Diagnostics of a caldevo config entry, without tokens."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_ORGANISATION_ID, CONF_REFRESH_TOKEN, CONF_USER_ID
from .coordinator import CaldevoConfigEntry

# Names of organisations, rooms and radiators may name tenants; ids and states are enough to debug.
TO_REDACT = {CONF_REFRESH_TOKEN, CONF_USER_ID, CONF_ORGANISATION_ID, "id", "name", "room_name", "device_name"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: CaldevoConfigEntry) -> dict[str, Any]:
    data = entry.runtime_data.data
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "organisation": async_redact_data(asdict(data.organisation), TO_REDACT),
        "rooms": [_redact_room(asdict(room)) for room in data.rooms.values()],
        "alarms": [async_redact_data(asdict(alarm), TO_REDACT - {"id"}) for alarm in data.alarms],
    }


def _redact_room(room: dict[str, Any]) -> dict[str, Any]:
    """Keep the room id (it matches the unique IDs), redact names including those of the room groups."""
    redacted = async_redact_data(room, TO_REDACT)
    redacted["id"] = room["id"]
    return redacted
