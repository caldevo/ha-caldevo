"""Config flow: pairing, reauth and the room group options."""

from __future__ import annotations

from http import HTTPStatus

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.caldevo.const import (
    CONF_PAIRING_CODE,
    CONF_REFRESH_TOKEN,
    CONF_ROOM_GROUPS,
    CONF_SERVER,
    DOMAIN,
)

from .conftest import API, ORGANISATION_ID, SERVER, UNIQUE_ID, USER_ID, session_dto


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


@pytest.mark.usefixtures("no_setup")
async def test_pairing_creates_entry(hass: HomeAssistant, mock_server: AiohttpClientMocker) -> None:
    hass.config.location_name = "Zuhause"
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: "web.caldevo.app/", CONF_PAIRING_CODE: "abcd-efgh"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Haus am See"
    assert result["result"].unique_id == UNIQUE_ID
    assert result["data"] == {
        CONF_SERVER: SERVER,
        CONF_REFRESH_TOKEN: "refresh-p",
        "organisation_id": ORGANISATION_ID,
        "user_id": USER_ID,
    }
    pair_call = next(call for call in mock_server.mock_calls if str(call[1]).endswith("/integration/pair"))
    assert pair_call[2] == {"code": "abcd-efgh", "deviceName": "Zuhause"}


@pytest.mark.usefixtures("no_setup")
async def test_invalid_code_shows_error_and_recovers(hass: HomeAssistant, mock_server: AiohttpClientMocker) -> None:
    mock_server.clear_requests()
    mock_server.post(f"{API}/integration/pair", status=HTTPStatus.BAD_REQUEST)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: SERVER, CONF_PAIRING_CODE: "WRONG"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PAIRING_CODE: "invalid_pairing_code"}

    mock_server.clear_requests()
    mock_server.post(f"{API}/integration/pair", json=session_dto("access-p", "refresh-p"))
    mock_server.get(
        f"{API}/integration/organisation",
        json={
            "id": ORGANISATION_ID,
            "name": "Haus am See",
            "temperatureRange": {"min": 7, "max": 26, "step": 0.5},
            "isCaretaker": False,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: SERVER, CONF_PAIRING_CODE: "RIGHT"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("status", "error"),
    [(HTTPStatus.TOO_MANY_REQUESTS, "rate_limited"), (HTTPStatus.BAD_GATEWAY, "cannot_connect")],
)
async def test_pairing_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: HTTPStatus, error: str
) -> None:
    aioclient_mock.post(f"{API}/integration/pair", status=status)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: SERVER, CONF_PAIRING_CODE: "ABCDEFGH"}
    )
    assert result["errors"] == {"base": error}


@pytest.mark.usefixtures("mock_server", "no_setup")
async def test_same_organisation_and_user_aborts(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    mock_config_entry.add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: SERVER, CONF_PAIRING_CODE: "ABCDEFGH"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("no_setup")
async def test_reauth_stores_new_session(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PAIRING_CODE: "NEWCODE1"})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-p"
    # The flow used the access token of the pairing, without spending the new refresh token.
    assert not any(str(call[1]).endswith("/session/refresh") for call in mock_server.mock_calls)


async def test_reauth_with_other_account_aborts(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    mock_config_entry.add_to_hass(hass)
    other_user = session_dto("access-p", "refresh-p")
    other_user["user"]["id"] = USER_ID + 1
    mock_server.clear_requests()
    mock_server.post(f"{API}/integration/pair", json=other_user)
    mock_server.get(
        f"{API}/integration/organisation",
        json={
            "id": ORGANISATION_ID,
            "name": "Haus am See",
            "temperatureRange": {"min": 7, "max": 26, "step": 0.5},
            "isCaretaker": True,
        },
    )
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PAIRING_CODE: "NEWCODE1"})

    assert result["reason"] == "wrong_account"
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "refresh-0"


@pytest.mark.usefixtures("mock_server")
async def test_options_filter_room_groups(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.saal") is not None

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    labels = [o["label"] for o in result["data_schema"].schema[CONF_ROOM_GROUPS].config["options"]]
    assert labels == ["Erdgeschoss", "Obergeschoss"]

    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_ROOM_GROUPS: ["1"]})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_ROOM_GROUPS: [1]}
    assert hass.states.get("climate.kuche").state == "heat"
    assert hass.states.get("climate.saal") is None


async def test_options_need_a_loaded_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    aioclient_mock.post(f"{API}/session/refresh", status=HTTPStatus.SERVICE_UNAVAILABLE)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


@pytest.mark.parametrize("server", ["http://web.caldevo.app", "http://93.184.216.34:8080"])
async def test_plain_http_only_in_local_network(hass: HomeAssistant, server: str) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: server, CONF_PAIRING_CODE: "ABCDEFGH"}
    )
    assert result["errors"] == {CONF_SERVER: "insecure_server"}


@pytest.mark.parametrize(
    ("location_name", "device_name"),
    [("", "Home Assistant"), ("   ", "Home Assistant"), ("x" * 150, "x" * 100)],
)
@pytest.mark.usefixtures("no_setup")
async def test_device_name_fits_the_backend(
    hass: HomeAssistant, mock_server: AiohttpClientMocker, location_name: str, device_name: str
) -> None:
    hass.config.location_name = location_name
    result = await _start(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SERVER: SERVER, CONF_PAIRING_CODE: " abcd-efgh "}
    )
    pair_call = next(call for call in mock_server.mock_calls if str(call[1]).endswith("/integration/pair"))
    assert pair_call[2] == {"code": "abcd-efgh", "deviceName": device_name}
