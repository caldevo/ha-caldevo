"""Polls the caldevo integration API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import Alarm, CaldevoApiClient, CaldevoAuthError, CaldevoError, CaldevoRateLimitError, Organisation, Room
from .const import CONF_ROOM_GROUPS, DOMAIN, ORGANISATION_REFRESH_INTERVAL, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type CaldevoConfigEntry = ConfigEntry[CaldevoCoordinator]


@dataclass(slots=True)
class CaldevoData:
    organisation: Organisation
    rooms: dict[int, Room]
    # Only fetched for caretakers: room users read their alarms from the rooms' counters.
    alarms: list[Alarm] = field(default_factory=list)


class CaldevoCoordinator(DataUpdateCoordinator[CaldevoData]):
    """One coordinator per config entry, i.e. per organisation and user."""

    config_entry: CaldevoConfigEntry

    def __init__(self, hass: HomeAssistant, entry: CaldevoConfigEntry, api: CaldevoApiClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api
        self._organisation: Organisation | None = None
        self._organisation_fetched_at: datetime | None = None

    @property
    def room_group_filter(self) -> set[int]:
        return set(self.config_entry.options.get(CONF_ROOM_GROUPS, []))

    async def _async_update_data(self) -> CaldevoData:
        try:
            organisation = await self._async_get_organisation()
            rooms = await self.api.async_get_rooms()
            alarms = await self.api.async_get_alarms() if organisation.is_caretaker else []
        except CaldevoAuthError as err:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="session_invalid") from err
        except CaldevoRateLimitError as err:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="rate_limited") from err
        except CaldevoError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="update_failed", translation_placeholders={"error": str(err)}
            ) from err

        group_filter = self.room_group_filter
        if group_filter:
            rooms = [room for room in rooms if group_filter.intersection(group.id for group in room.room_groups)]
            room_ids = {room.id for room in rooms}
            alarms = [alarm for alarm in alarms if alarm.room_id in room_ids]

        return CaldevoData(organisation=organisation, rooms={room.id: room for room in rooms}, alarms=alarms)

    async def _async_get_organisation(self) -> Organisation:
        now = dt_util.utcnow()
        if (
            self._organisation is None
            or self._organisation_fetched_at is None
            or now - self._organisation_fetched_at >= ORGANISATION_REFRESH_INTERVAL
        ):
            self._organisation = await self.api.async_get_organisation()
            self._organisation_fetched_at = now
        return self._organisation
