"""Config flow: pair Home Assistant with a caldevo account using a pairing code from the app."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .api import (
    CaldevoApiClient,
    CaldevoAuthError,
    CaldevoError,
    CaldevoInvalidPairingCodeError,
    CaldevoRateLimitError,
    Organisation,
    is_insecure_server,
    normalize_server,
)
from .const import (
    CONF_ORGANISATION_ID,
    CONF_PAIRING_CODE,
    CONF_REFRESH_TOKEN,
    CONF_ROOM_GROUPS,
    CONF_SERVER,
    CONF_USER_ID,
    DEFAULT_SERVER,
    DOMAIN,
)
from .coordinator import CaldevoConfigEntry

_LOGGER = logging.getLogger(__name__)

PAIRING_CODE_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="off"))


def entry_unique_id(server: str, organisation_id: str, user_id: int) -> str:
    """One entry per server, organisation and user: the same organisation may be paired by several users."""
    host = urlsplit(normalize_server(server)).netloc.lower()
    return f"{host}_{organisation_id}_{user_id}"


class CaldevoConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            server = normalize_server(user_input[CONF_SERVER])
            if is_insecure_server(server):
                errors[CONF_SERVER] = "insecure_server"
                paired = None
            else:
                paired = await self._async_pair(server, user_input[CONF_PAIRING_CODE], errors)
            if paired is not None:
                organisation, user_id, refresh_token = paired
                await self.async_set_unique_id(entry_unique_id(server, organisation.id, user_id))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=organisation.name,
                    data={
                        CONF_SERVER: server,
                        CONF_REFRESH_TOKEN: refresh_token,
                        CONF_ORGANISATION_ID: organisation.id,
                        CONF_USER_ID: user_id,
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_SERVER, default=DEFAULT_SERVER): str,
                vol.Required(CONF_PAIRING_CODE): PAIRING_CODE_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The session was revoked or expired (30 days offline): pair again with a new code."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            server = entry.data[CONF_SERVER]
            paired = await self._async_pair(server, user_input[CONF_PAIRING_CODE], errors)
            if paired is not None:
                organisation, user_id, refresh_token = paired
                await self.async_set_unique_id(entry_unique_id(server, organisation.id, user_id))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self.async_update_reload_and_abort(entry, data_updates={CONF_REFRESH_TOKEN: refresh_token})

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PAIRING_CODE): PAIRING_CODE_SELECTOR}),
            description_placeholders={"organisation": entry.title},
            errors=errors,
        )

    async def _async_pair(self, server: str, code: str, errors: dict[str, str]) -> tuple[Organisation, int, str] | None:
        session = async_get_clientsession(self.hass)
        try:
            pairing = await CaldevoApiClient.async_pair(session, server, code, self.hass.config.location_name or "")
            api = CaldevoApiClient(session, server, pairing.refresh_token, access_token=pairing.access_token)
            organisation = await api.async_get_organisation()
        except CaldevoInvalidPairingCodeError:
            errors[CONF_PAIRING_CODE] = "invalid_pairing_code"
        except CaldevoRateLimitError:
            errors["base"] = "rate_limited"
        except CaldevoError:
            _LOGGER.debug("Pairing with %s failed", server, exc_info=True)
            errors["base"] = "cannot_connect"
        else:
            # The client may have rotated the refresh token while fetching the organisation.
            return organisation, pairing.user_id, api.refresh_token
        return None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: CaldevoConfigEntry) -> CaldevoOptionsFlow:
        return CaldevoOptionsFlow()


class CaldevoOptionsFlow(OptionsFlowWithReload):
    """Room group filter, so that a property manager with 200 rooms only gets the ones of interest."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={CONF_ROOM_GROUPS: [int(g) for g in user_input[CONF_ROOM_GROUPS]]})

        entry: CaldevoConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            # A temporary client would rotate the refresh token without storing it; use the loaded one only.
            return self.async_abort(reason="not_loaded")
        try:
            # Unfiltered: the coordinator only holds the rooms of the groups chosen so far.
            rooms = await entry.runtime_data.api.async_get_rooms()
        except CaldevoAuthError:
            entry.async_start_reauth(self.hass)
            return self.async_abort(reason="reauth_required")
        except CaldevoError:
            return self.async_abort(reason="cannot_connect")

        groups = {group.id: group.name for room in rooms for group in room.room_groups}
        options = [
            SelectOptionDict(value=str(group_id), label=name)
            for group_id, name in sorted(groups.items(), key=lambda item: item[1].casefold())
        ]
        selected = [str(g) for g in entry.options.get(CONF_ROOM_GROUPS, []) if g in groups]
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_ROOM_GROUPS, default=selected): SelectSelector(
                        SelectSelectorConfig(options=options, multiple=True, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )
