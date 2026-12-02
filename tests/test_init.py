"""Setup, token rotation, reauth and the entities' states."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus

from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_TARGET_TEMP_STEP,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.caldevo.const import CONF_REFRESH_TOKEN, DOMAIN
from custom_components.caldevo.diagnostics import async_get_config_entry_diagnostics

from .conftest import API, UNIQUE_ID, session_dto


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_server")
async def test_setup_persists_rotated_refresh_token(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-1"


async def test_refresh_sends_refresh_token_as_bearer(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)

    refresh = next(call for call in mock_server.mock_calls if str(call[1]).endswith("/session/refresh"))
    assert refresh[3]["Authorization"] == "Bearer refresh-0"
    rooms = next(call for call in mock_server.mock_calls if str(call[1]).endswith("/integration/rooms"))
    assert rooms[3]["Authorization"] == "Bearer access-1"


async def test_revoked_session_starts_reauth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    aioclient_mock.post(f"{API}/session/refresh", status=HTTPStatus.UNAUTHORIZED)
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_server_error_retries_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    aioclient_mock.post(f"{API}/session/refresh", json=session_dto())
    aioclient_mock.get(f"{API}/integration/organisation", status=HTTPStatus.SERVICE_UNAVAILABLE)
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_expired_access_token_is_refreshed_once(
    hass: HomeAssistant,
    mock_server: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    organisation: dict,
    rooms: list,
) -> None:
    await _setup(hass, mock_config_entry)

    # The access token expired: the first read answers 401, then the rotated token works.
    mock_server.clear_requests()
    mock_server.get(f"{API}/integration/organisation", json=organisation)
    mock_server.get(f"{API}/integration/alarms", json=[])
    responses = iter([HTTPStatus.UNAUTHORIZED, HTTPStatus.OK])

    async def rooms_response(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

        status = next(responses)
        return AiohttpClientMockResponse(method, url, status, json=rooms if status == HTTPStatus.OK else None)

    mock_server.get(f"{API}/integration/rooms", side_effect=rooms_response)
    mock_server.post(f"{API}/session/refresh", json=session_dto("access-2", "refresh-2"))

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-2"
    assert hass.states.get("climate.kuche").state == "heat"


@pytest.mark.usefixtures("mock_server")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    await _setup(hass, mock_config_entry)

    kitchen = hass.states.get("climate.kuche")
    assert kitchen.state == "heat"
    assert kitchen.attributes[ATTR_TEMPERATURE] == 21.0
    assert kitchen.attributes["current_temperature"] == 19.5
    assert kitchen.attributes[ATTR_HVAC_ACTION] == "heating"
    assert kitchen.attributes[ATTR_MIN_TEMP] == 7.0
    assert kitchen.attributes[ATTR_MAX_TEMP] == 26.0
    assert kitchen.attributes[ATTR_TARGET_TEMP_STEP] == 0.5
    assert hass.states.get("climate.saal").attributes[ATTR_HVAC_ACTION] == "idle"

    assert hass.states.get("binary_sensor.kuche_meldung") is None  # entity ids follow the English names
    assert hass.states.get("binary_sensor.kuche_alarm").state == "off"
    hall_alarm = hass.states.get("binary_sensor.saal_alarm")
    assert hall_alarm.state == "on"
    assert hall_alarm.attributes["indicator"] == "disruption"
    schedule = hass.states.get("binary_sensor.kuche_heat_schedule")
    assert schedule.state == "on"
    assert schedule.attributes["next_target_temperature"] == 17.0

    assert hass.states.get("sensor.kuche_valve_position").state == "45.0"
    transmission = entity_registry.async_get("sensor.kuche_transmission")
    assert transmission.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    inbox = hass.states.get("sensor.haus_am_see_open_alarms")
    assert inbox.state == "1"
    assert inbox.attributes["alarms"][0]["room"] == "Saal"

    room_device = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_11")})
    organisation_device = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_organisation")})
    assert room_device.via_device_id == organisation_device.id


async def test_room_user_gets_no_inbox_and_no_valve_position(
    hass: HomeAssistant,
    mock_server: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    organisation: dict,
    entity_registry: er.EntityRegistry,
) -> None:
    organisation["isCaretaker"] = False
    await _setup(hass, mock_config_entry)

    assert hass.states.get("sensor.haus_am_see_open_alarms") is None
    assert entity_registry.async_get("sensor.kuche_valve_position").disabled_by is not None
    assert not any(str(call[1]).endswith("/integration/alarms") for call in mock_server.mock_calls)


async def test_new_room_appears_without_reload(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry, rooms: list
) -> None:
    await _setup(hass, mock_config_entry)
    assert hass.states.get("climate.bad") is None

    rooms.append({**rooms[0], "id": 13, "name": "Bad"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    assert hass.states.get("climate.bad").state == "heat"


async def test_set_temperature(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.put(f"{API}/integration/rooms/11/target-temperature", status=HTTPStatus.NO_CONTENT)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: "climate.kuche", ATTR_TEMPERATURE: 22.5},
        blocking=True,
    )

    put = next(call for call in mock_server.mock_calls if call[0] == "PUT")
    assert put[2] == {"value": 22.5}
    assert hass.states.get("climate.kuche").attributes[ATTR_TEMPERATURE] == 22.5


@pytest.mark.usefixtures("mock_server")
async def test_set_temperature_in_valve_position_mode_is_rejected_locally(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: "climate.saal", ATTR_TEMPERATURE: 20},
            blocking=True,
        )
    assert err.value.translation_key == "valve_position_mode"


async def test_set_temperature_rejected_by_server_shows_its_message(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.put(
        f"{API}/integration/rooms/11/target-temperature",
        status=HTTPStatus.CONFLICT,
        json={"title": "Conflict", "status": 409, "detail": "Der Raum wird gerade über die Ventilöffnung gesteuert."},
        headers={"Content-Type": "application/problem+json"},
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: "climate.kuche", ATTR_TEMPERATURE: 20},
            blocking=True,
        )
    assert err.value.translation_placeholders == {"message": "Der Raum wird gerade über die Ventilöffnung gesteuert."}
    assert hass.states.get("climate.kuche").attributes[ATTR_TEMPERATURE] == 21.0


async def test_set_temperature_server_down(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.put(f"{API}/integration/rooms/11/target-temperature", status=HTTPStatus.BAD_GATEWAY)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: "climate.kuche", ATTR_TEMPERATURE: 20},
            blocking=True,
        )


async def test_lost_organisation_access_starts_reauth(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry, organisation: dict
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.clear_requests()
    mock_server.get(f"{API}/integration/organisation", json=organisation)
    mock_server.get(f"{API}/integration/rooms", status=HTTPStatus.FORBIDDEN)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


@pytest.mark.usefixtures("mock_server")
async def test_remove_device_only_for_vanished_rooms(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_registry: dr.DeviceRegistry, rooms: list
) -> None:
    from custom_components.caldevo import async_remove_config_entry_device

    await _setup(hass, mock_config_entry)
    kitchen = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_11")})
    organisation = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_organisation")})
    assert not await async_remove_config_entry_device(hass, mock_config_entry, kitchen)
    assert not await async_remove_config_entry_device(hass, mock_config_entry, organisation)

    rooms.pop(0)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert hass.states.get("climate.kuche").state == "unavailable"
    assert await async_remove_config_entry_device(hass, mock_config_entry, kitchen)


@pytest.mark.usefixtures("mock_server")
async def test_diagnostics_redact_tokens(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    await _setup(hass, mock_config_entry)

    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert diagnostics["entry"]["data"][CONF_REFRESH_TOKEN] == "**REDACTED**"
    assert "refresh-1" not in str(diagnostics)
    assert len(diagnostics["rooms"]) == 2


@pytest.mark.usefixtures("mock_server")
async def test_unload(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    await _setup(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
