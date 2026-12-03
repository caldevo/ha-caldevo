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
    hall = hass.states.get("climate.saal")
    assert hall.attributes[ATTR_HVAC_ACTION] == "idle"
    assert hall.attributes[ATTR_TEMPERATURE] is None  # valve position mode: the stored target is not in effect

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


async def _poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()


@pytest.mark.usefixtures("mock_server")
async def test_vanished_room_is_removed_and_comes_back(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    rooms: list,
) -> None:
    await _setup(hass, mock_config_entry)
    kitchen_identifier = {(DOMAIN, f"{UNIQUE_ID}_room_11")}
    kitchen = rooms.pop(0)

    await _poll(hass)
    assert device_registry.async_get_device(identifiers=kitchen_identifier) is None
    assert entity_registry.async_get("climate.kuche") is None
    assert hass.states.get("climate.kuche") is None

    rooms.append(kitchen)
    await _poll(hass)
    assert device_registry.async_get_device(identifiers=kitchen_identifier) is not None
    assert hass.states.get("climate.kuche").state == "heat"


@pytest.mark.usefixtures("mock_server")
async def test_renamed_room_and_organisation_follow_the_app(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    rooms: list,
    organisation: dict,
) -> None:
    await _setup(hass, mock_config_entry)
    hall = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_12")})
    device_registry.async_update_device(hall.id, name_by_user="Mein Saal")

    rooms[0]["name"] = "Wohnküche"
    rooms[1]["name"] = "Großer Saal"
    organisation["name"] = "Haus am Meer"
    await _poll(hass)  # the organisation is cached; rooms follow at once
    kitchen = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_11")})
    hall = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_12")})
    assert kitchen.name == "Wohnküche"
    assert hall.name == "Großer Saal"
    assert hall.name_by_user == "Mein Saal"


@pytest.mark.usefixtures("mock_server")
async def test_rooms_link_to_organisation_device_for_room_users(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, device_registry: dr.DeviceRegistry, organisation: dict
) -> None:
    organisation["isCaretaker"] = False
    await _setup(hass, mock_config_entry)

    room = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_11")})
    org = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_organisation")})
    assert org is not None
    assert room.via_device_id == org.id


async def test_remove_device(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_server: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    from custom_components.caldevo import async_remove_config_entry_device

    await _setup(hass, mock_config_entry)
    kitchen = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_room_11")})
    organisation = device_registry.async_get_device(identifiers={(DOMAIN, f"{UNIQUE_ID}_organisation")})
    assert not await async_remove_config_entry_device(hass, mock_config_entry, kitchen)
    assert not await async_remove_config_entry_device(hass, mock_config_entry, organisation)

    # Not loaded (e.g. waiting for reauth): no runtime data, a leftover room device may go.
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert await async_remove_config_entry_device(hass, mock_config_entry, kitchen)
    assert not await async_remove_config_entry_device(hass, mock_config_entry, organisation)


async def test_rotation_does_not_overwrite_a_newer_stored_token(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    """A request of the old session may refresh after a reauth stored the new session's token."""
    await _setup(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, CONF_REFRESH_TOKEN: "refresh-reauth"}
    )
    api = mock_config_entry.runtime_data.api
    api._tokens.access_token = None  # force a refresh of the old session

    await api.async_get_rooms()

    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-reauth"


async def test_refresh_401_is_retried_once_before_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_server: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The backend answers a refresh that lost a database write conflict with 401."""
    from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

    responses = iter([HTTPStatus.UNAUTHORIZED, HTTPStatus.OK])

    async def refresh(method, url, data):
        status = next(responses)
        return AiohttpClientMockResponse(method, url, status, json=session_dto() if status == HTTPStatus.OK else None)

    mock_server.clear_requests()
    mock_server.post(f"{API}/session/refresh", side_effect=refresh)
    mock_server.get(
        f"{API}/integration/organisation",
        json={
            "id": "x",
            "name": "Haus am See",
            "temperatureRange": {"min": 7, "max": 26, "step": 0.5},
            "isCaretaker": False,
        },
    )
    mock_server.get(f"{API}/integration/rooms", json=[])
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-1"


async def test_refresh_server_error_keeps_token_and_does_not_reauth(
    hass: HomeAssistant,
    mock_server: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    organisation: dict,
    rooms: list,
) -> None:
    await _setup(hass, mock_config_entry)
    mock_config_entry.runtime_data.api._tokens.access_token = None
    mock_server.clear_requests()
    mock_server.post(f"{API}/session/refresh", status=HTTPStatus.SERVICE_UNAVAILABLE)

    await _poll(hass)

    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-1"
    assert hass.states.get("climate.kuche").state == "unavailable"
    assert hass.config_entries.flow.async_progress() == []


async def test_poll_rate_limited(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry, organisation: dict
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.clear_requests()
    mock_server.get(f"{API}/integration/rooms", status=HTTPStatus.TOO_MANY_REQUESTS)

    await _poll(hass)

    assert hass.states.get("climate.kuche").state == "unavailable"
    assert hass.config_entries.flow.async_progress() == []


async def test_set_temperature_rate_limited_has_a_message(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.put(f"{API}/integration/rooms/11/target-temperature", status=HTTPStatus.TOO_MANY_REQUESTS)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: "climate.kuche", ATTR_TEMPERATURE: 20},
            blocking=True,
        )
    assert err.value.translation_key == "rate_limited"
    assert str(err.value)


async def test_set_temperature_forbidden_room_is_rejected_without_reauth(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.put(f"{API}/integration/rooms/11/target-temperature", status=HTTPStatus.FORBIDDEN)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: "climate.kuche", ATTR_TEMPERATURE: 20},
            blocking=True,
        )
    assert err.value.translation_key == "set_temperature_rejected"
    assert hass.config_entries.flow.async_progress() == []


async def test_set_temperature_with_revoked_session_starts_reauth(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    await _setup(hass, mock_config_entry)
    mock_server.clear_requests()
    mock_server.put(f"{API}/integration/rooms/11/target-temperature", status=HTTPStatus.UNAUTHORIZED)
    mock_server.post(f"{API}/session/refresh", status=HTTPStatus.UNAUTHORIZED)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: "climate.kuche", ATTR_TEMPERATURE: 20},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert err.value.translation_key == "session_invalid"
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == ["reauth"]


@pytest.mark.usefixtures("mock_server")
async def test_diagnostics_redact_tokens_and_names(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    await _setup(hass, mock_config_entry)

    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert diagnostics["entry"]["data"][CONF_REFRESH_TOKEN] == "**REDACTED**"
    text = str(diagnostics)
    for secret in ("refresh-1", "Haus am See", "Küche", "Erdgeschoss", "Heizkörper Fenster", UNIQUE_ID.split("_")[1]):
        assert secret not in text
    assert [room["id"] for room in diagnostics["rooms"]] == [11, 12]


@pytest.mark.usefixtures("mock_server")
async def test_unload(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    await _setup(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
