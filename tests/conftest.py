"""Fixtures: a caldevo server mocked at the HTTP level, so the real client code runs in every test."""

from __future__ import annotations

from collections.abc import Generator
import copy
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.caldevo.const import (
    CONF_ORGANISATION_ID,
    CONF_REFRESH_TOKEN,
    CONF_SERVER,
    CONF_USER_ID,
    DOMAIN,
)

SERVER = "https://web.caldevo.app"
API = f"{SERVER}/api/v1"
ORGANISATION_ID = "6f0a3c1e-8d2b-4a57-9c1f-2b7e5d4a9c10"
USER_ID = 42
UNIQUE_ID = f"web.caldevo.app_{ORGANISATION_ID}_{USER_ID}"

ORGANISATION: dict[str, Any] = {
    "id": ORGANISATION_ID,
    "name": "Haus am See",
    "temperatureRange": {"min": 7.0, "max": 26.0, "step": 0.5},
    "isCaretaker": True,
}

ROOM_KITCHEN: dict[str, Any] = {
    "id": 11,
    "name": "Küche",
    "roomGroups": [{"id": 1, "name": "Erdgeschoss"}],
    "controlMode": "temperature",
    "targetTemperature": 21.0,
    "currentTemperature": 19.5,
    "heatingActive": True,
    "valvePosition": 45.0,
    "heatSchedule": {
        "active": True,
        "nextChangeAt": "2026-12-02T21:00:00Z",
        "nextTargetTemperature": 17.0,
        "pausedUntil": None,
    },
    "transmissionStatus": "pending",
    "lastContactAt": "2026-12-02T16:55:00Z",
    "activeAlarmCount": 0,
    "alarmIndicator": "none",
}

ROOM_HALL: dict[str, Any] = {
    "id": 12,
    "name": "Saal",
    "roomGroups": [{"id": 2, "name": "Obergeschoss"}],
    "controlMode": "valvePosition",
    "targetTemperature": 18.0,
    "currentTemperature": None,
    "heatingActive": False,
    "valvePosition": None,
    "heatSchedule": {"active": False, "nextChangeAt": None, "nextTargetTemperature": None, "pausedUntil": None},
    "transmissionStatus": "ok",
    "lastContactAt": None,
    "activeAlarmCount": 1,
    "alarmIndicator": "disruption",
    # A field added later to the contract must not break the integration.
    "someFutureField": True,
}

ALARM: dict[str, Any] = {
    "id": 7,
    "type": "batteryCritical",
    "category": "disruption",
    "status": "open",
    "roomId": 12,
    "roomName": "Saal",
    "deviceName": "Heizkörper Fenster",
    "since": "2026-12-01T08:00:00Z",
    "inProgressSince": None,
}


def session_dto(token: str = "access-1", refresh_token: str = "refresh-1") -> dict[str, Any]:
    return {
        "token": token,
        "refreshToken": refresh_token,
        "isSuperAdmin": False,
        "user": {"id": USER_ID, "name": "Hausmeister Kim", "username": "kim"},
        "tenants": [{"id": ORGANISATION_ID, "name": "Haus am See", "orgKey": "see"}],
    }


@pytest.fixture(autouse=True)
def no_refresh_retry_delay() -> Generator[None]:
    with patch("custom_components.caldevo.api.REFRESH_RETRY_DELAY_SECONDS", 0):
        yield


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Haus am See",
        unique_id=UNIQUE_ID,
        data={
            CONF_SERVER: SERVER,
            CONF_REFRESH_TOKEN: "refresh-0",
            CONF_ORGANISATION_ID: ORGANISATION_ID,
            CONF_USER_ID: USER_ID,
        },
    )


@pytest.fixture
def organisation() -> dict[str, Any]:
    return copy.deepcopy(ORGANISATION)


@pytest.fixture
def rooms() -> list[dict[str, Any]]:
    return [copy.deepcopy(ROOM_KITCHEN), copy.deepcopy(ROOM_HALL)]


@pytest.fixture
def mock_server(
    aioclient_mock: AiohttpClientMocker,
    organisation: dict[str, Any],
    rooms: list[dict[str, Any]],
) -> AiohttpClientMocker:
    """A healthy server: refresh rotates the token, every read succeeds."""
    aioclient_mock.post(f"{API}/session/refresh", json=session_dto())
    aioclient_mock.post(f"{API}/integration/pair", json=session_dto("access-p", "refresh-p"))
    # Built per request, so tests can change the fixtures' data between polls.
    aioclient_mock.get(f"{API}/integration/organisation", side_effect=_respond_with(organisation))
    aioclient_mock.get(f"{API}/integration/rooms", side_effect=_respond_with(rooms))
    aioclient_mock.get(f"{API}/integration/alarms", json=[copy.deepcopy(ALARM)])
    return aioclient_mock


def _respond_with(data: Any):
    async def respond(method: str, url: Any, _: Any) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, HTTPStatus.OK, json=copy.deepcopy(data))

    return respond


@pytest.fixture
def no_setup() -> Generator[None]:
    """For config flow tests: don't set up the entry that the flow creates."""
    with patch("custom_components.caldevo.async_setup_entry", return_value=True):
        yield
