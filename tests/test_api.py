"""The API client on its own: token rotation and tolerance for contract additions."""

from __future__ import annotations

import asyncio
from http import HTTPStatus

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.caldevo.api import (
    CaldevoApiClient,
    CaldevoAuthError,
    CaldevoConnectionError,
    Room,
    is_insecure_server,
    normalize_server,
)

from .conftest import API, ROOM_KITCHEN, SERVER, session_dto


async def test_parallel_requests_refresh_only_once(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Refresh tokens are single use: a second refresh with the same token would end the session."""
    rotated: list[str] = []

    async def slow_refresh(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

        await asyncio.sleep(0)
        return AiohttpClientMockResponse(method, url, HTTPStatus.OK, json=session_dto())

    aioclient_mock.post(f"{API}/session/refresh", side_effect=slow_refresh)
    aioclient_mock.get(f"{API}/integration/rooms", json=[])
    aioclient_mock.get(f"{API}/integration/alarms", json=[])
    api = CaldevoApiClient(
        async_get_clientsession(hass), SERVER, "refresh-0", on_refresh_token=lambda new, _: rotated.append(new)
    )

    await asyncio.gather(api.async_get_rooms(), api.async_get_alarms())

    assert rotated == ["refresh-1"]
    assert sum(str(call[1]).endswith("/session/refresh") for call in aioclient_mock.mock_calls) == 1


async def test_second_401_after_refresh_is_auth_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(f"{API}/session/refresh", json=session_dto())
    aioclient_mock.get(f"{API}/integration/rooms", status=HTTPStatus.UNAUTHORIZED)
    api = CaldevoApiClient(async_get_clientsession(hass), SERVER, "refresh-0", access_token="stale")

    with pytest.raises(CaldevoAuthError):
        await api.async_get_rooms()


async def test_html_error_page_is_connection_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(f"{API}/integration/rooms", status=HTTPStatus.BAD_GATEWAY, text="<html>502</html>")
    api = CaldevoApiClient(async_get_clientsession(hass), SERVER, "refresh-0", access_token="valid")

    with pytest.raises(CaldevoConnectionError):
        await api.async_get_rooms()


async def test_malformed_refresh_body_is_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{API}/session/refresh", text="<html>maintenance</html>")
    api = CaldevoApiClient(async_get_clientsession(hass), SERVER, "refresh-0")

    with pytest.raises(CaldevoConnectionError):
        await api.async_get_rooms()


@pytest.mark.parametrize(
    ("server", "insecure"),
    [
        ("https://web.caldevo.app", False),
        ("http://web.caldevo.app", True),
        ("http://localhost:5154", False),
        ("http://caldevo.local", False),
        ("http://192.168.1.20", False),
        ("http://93.184.216.34", True),
    ],
)
def test_is_insecure_server(server: str, insecure: bool) -> None:
    assert is_insecure_server(server) is insecure


def test_unknown_enum_values_are_tolerated() -> None:
    room = Room.from_json(
        {**ROOM_KITCHEN, "controlMode": "boost", "transmissionStatus": "queued", "alarmIndicator": "fire"}
    )
    assert room.control_mode is None
    assert room.transmission_status is None
    assert room.alarm_indicator is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("web.caldevo.app", "https://web.caldevo.app"),
        ("https://web.caldevo.app/", "https://web.caldevo.app"),
        (" http://localhost:5154 ", "http://localhost:5154"),
    ],
)
def test_normalize_server(raw: str, expected: str) -> None:
    assert normalize_server(raw) == expected
