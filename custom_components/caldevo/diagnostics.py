"""Diagnostics of a caldevo config entry, without tokens."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_REFRESH_TOKEN
from .coordinator import CaldevoConfigEntry

TO_REDACT = {CONF_REFRESH_TOKEN}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: CaldevoConfigEntry) -> dict[str, Any]:
    data = entry.runtime_data.data
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "organisation": asdict(data.organisation),
        "rooms": [asdict(room) for room in data.rooms.values()],
        "alarms": [asdict(alarm) for alarm in data.alarms],
    }
