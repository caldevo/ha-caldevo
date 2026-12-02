"""Constants of the caldevo integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "caldevo"

DEFAULT_SERVER: Final = "https://web.caldevo.app"

CONF_SERVER: Final = "server"
CONF_PAIRING_CODE: Final = "pairing_code"
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_ORGANISATION_ID: Final = "organisation_id"
CONF_USER_ID: Final = "user_id"
CONF_ROOM_GROUPS: Final = "room_groups"

# Thermostats report every few minutes; the integration API allows 60 reads per minute and session.
UPDATE_INTERVAL: Final = timedelta(seconds=60)
# Name and temperature range of the organisation rarely change.
ORGANISATION_REFRESH_INTERVAL: Final = timedelta(minutes=15)
