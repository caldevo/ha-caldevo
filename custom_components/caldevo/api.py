"""Client for the caldevo integration API v1.

Kept free of Home Assistant imports so it can move into its own PyPI package later.

The contract (``/api/v1/integration``) may gain fields and enum values without a new version, so the parsing here
ignores unknown fields and maps unknown enum values to ``None`` instead of failing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from http import HTTPStatus
from ipaddress import ip_address
from json import loads as json_loads
from typing import Any
from urllib.parse import urlsplit

import aiohttp

API_PREFIX = "/api/v1"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
# The backend answers a refresh that lost a database write conflict with 401 although the session is intact (the
# transaction rolled back, the token is still valid). One retry tells that apart from a revoked session.
REFRESH_RETRY_DELAY_SECONDS = 2.0
# PairRequestDto: DeviceName is required and at most 100 characters.
DEVICE_NAME_MAX_LENGTH = 100


class CaldevoError(Exception):
    """Base class of all errors of the client."""


class CaldevoConnectionError(CaldevoError):
    """The server could not be reached, answered with a server error or with an unexpected body."""


class CaldevoAuthError(CaldevoError):
    """The session is no longer valid: revoked, expired or the user lost access to the organisation."""

    def __init__(self, message: str = "The caldevo session is no longer valid") -> None:
        super().__init__(message)


class CaldevoInvalidPairingCodeError(CaldevoError):
    """The pairing code is unknown, expired or already used."""

    def __init__(self, message: str = "The pairing code is invalid, expired or already used") -> None:
        super().__init__(message)


class CaldevoRateLimitError(CaldevoError):
    """Too many requests; the server asks to slow down."""

    def __init__(self, message: str = "Too many requests to caldevo") -> None:
        super().__init__(message)


class CaldevoRequestRejectedError(CaldevoError):
    """The server rejected a change (400/403/404/409); the message is user-facing German text when there is one."""

    def __init__(self, status: int, message: str | None) -> None:
        super().__init__(message or f"HTTP {status}")
        self.status = status
        self.message = message


class ControlMode(StrEnum):
    TEMPERATURE = "temperature"
    VALVE_POSITION = "valvePosition"


class TransmissionStatus(StrEnum):
    OK = "ok"
    PENDING = "pending"
    WARNING = "warning"
    ERROR = "error"


class AlarmIndicator(StrEnum):
    NONE = "none"
    NOTICE = "notice"
    SETUP = "setup"
    DISRUPTION = "disruption"


class AlarmCategory(StrEnum):
    NOTICE = "notice"
    SETUP = "setup"
    DISRUPTION = "disruption"


class AlarmStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "inProgress"


def _enum[E: StrEnum](enum_type: type[E], value: Any) -> E | None:
    try:
        return enum_type(value)
    except ValueError:
        return None


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass(frozen=True, slots=True)
class TemperatureRange:
    min: float
    max: float
    step: float


@dataclass(frozen=True, slots=True)
class Organisation:
    id: str
    name: str
    temperature_range: TemperatureRange
    is_caretaker: bool

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Organisation:
        temperature_range = data["temperatureRange"]
        return cls(
            id=data["id"],
            name=data.get("name") or "",
            temperature_range=TemperatureRange(
                min=temperature_range["min"], max=temperature_range["max"], step=temperature_range["step"]
            ),
            is_caretaker=data["isCaretaker"],
        )


@dataclass(frozen=True, slots=True)
class RoomGroup:
    id: int
    name: str


@dataclass(frozen=True, slots=True)
class HeatSchedule:
    active: bool
    next_change_at: datetime | None
    next_target_temperature: float | None
    paused_until: datetime | None


@dataclass(slots=True)
class Room:
    id: int
    name: str
    room_groups: list[RoomGroup]
    control_mode: ControlMode | None
    target_temperature: float
    current_temperature: float | None
    heating_active: bool
    valve_position: float | None
    heat_schedule: HeatSchedule
    transmission_status: TransmissionStatus | None
    last_contact_at: datetime | None
    active_alarm_count: int
    alarm_indicator: AlarmIndicator | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Room:
        schedule = data["heatSchedule"]
        return cls(
            id=data["id"],
            name=data.get("name") or str(data["id"]),
            room_groups=[RoomGroup(id=g["id"], name=g["name"]) for g in data.get("roomGroups") or []],
            control_mode=_enum(ControlMode, data["controlMode"]),
            target_temperature=data["targetTemperature"],
            current_temperature=data.get("currentTemperature"),
            heating_active=data["heatingActive"],
            valve_position=data.get("valvePosition"),
            heat_schedule=HeatSchedule(
                active=schedule["active"],
                next_change_at=_datetime(schedule.get("nextChangeAt")),
                next_target_temperature=schedule.get("nextTargetTemperature"),
                paused_until=_datetime(schedule.get("pausedUntil")),
            ),
            transmission_status=_enum(TransmissionStatus, data["transmissionStatus"]),
            last_contact_at=_datetime(data.get("lastContactAt")),
            active_alarm_count=data["activeAlarmCount"],
            alarm_indicator=_enum(AlarmIndicator, data["alarmIndicator"]),
        )


@dataclass(frozen=True, slots=True)
class Alarm:
    id: int
    type: str
    category: AlarmCategory | None
    status: AlarmStatus | None
    room_id: int
    room_name: str
    device_name: str
    since: datetime
    in_progress_since: datetime | None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Alarm:
        return cls(
            id=data["id"],
            # Kept as string: new alarm types appear with new thermostats and must not break the integration.
            type=data["type"],
            category=_enum(AlarmCategory, data["category"]),
            status=_enum(AlarmStatus, data["status"]),
            room_id=data["roomId"],
            room_name=data.get("roomName") or "",
            device_name=data.get("deviceName") or "",
            since=datetime.fromisoformat(data["since"]),
            in_progress_since=_datetime(data.get("inProgressSince")),
        )


@dataclass(frozen=True, slots=True)
class PairingResult:
    access_token: str
    refresh_token: str
    user_id: int


@dataclass(slots=True)
class _Tokens:
    refresh_token: str
    access_token: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# Called with (new refresh token, replaced refresh token) after every rotation.
TokenCallback = Callable[[str, str], None]


class CaldevoApiClient:
    """Talks to one caldevo server with one integration session.

    Refresh tokens rotate on every refresh. Each successor is handed to ``on_refresh_token`` right away so
    the caller can persist it; losing one is tolerated by the server for a few days.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        server: str,
        refresh_token: str,
        on_refresh_token: TokenCallback | None = None,
        access_token: str | None = None,
    ) -> None:
        self._session = session
        self._server = normalize_server(server)
        self._tokens = _Tokens(refresh_token=refresh_token, access_token=access_token)
        self._on_refresh_token = on_refresh_token

    @property
    def refresh_token(self) -> str:
        return self._tokens.refresh_token

    @staticmethod
    async def async_pair(session: aiohttp.ClientSession, server: str, code: str, device_name: str) -> PairingResult:
        """Trade a pairing code from the app for an integration session."""
        # The backend rejects an empty or over-long device name with the same 400 as a wrong code.
        device_name = device_name.strip()[:DEVICE_NAME_MAX_LENGTH] or "Home Assistant"
        url = f"{normalize_server(server)}{API_PREFIX}/integration/pair"
        try:
            async with session.post(
                url, json={"code": code.strip(), "deviceName": device_name}, timeout=REQUEST_TIMEOUT
            ) as response:
                status = response.status
                body = await response.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CaldevoConnectionError(str(err)) from err

        if status == HTTPStatus.BAD_REQUEST:
            raise CaldevoInvalidPairingCodeError
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise CaldevoRateLimitError
        if status != HTTPStatus.OK:
            raise CaldevoConnectionError(f"Pairing failed with HTTP {status}")
        with _unexpected_body("pairing"):
            data = json_loads(body)
            return PairingResult(
                access_token=data["token"], refresh_token=data["refreshToken"], user_id=data["user"]["id"]
            )

    async def async_get_organisation(self) -> Organisation:
        data = await self._request("GET", "/integration/organisation")
        with _unexpected_body("organisation"):
            return Organisation.from_json(data)

    async def async_get_rooms(self) -> list[Room]:
        data = await self._request("GET", "/integration/rooms")
        with _unexpected_body("rooms"):
            return [Room.from_json(room) for room in data]

    async def async_get_alarms(self) -> list[Alarm]:
        data = await self._request("GET", "/integration/alarms")
        with _unexpected_body("alarms"):
            return [Alarm.from_json(alarm) for alarm in data]

    async def async_set_target_temperature(self, room_id: int, value: float) -> None:
        await self._request("PUT", f"/integration/rooms/{room_id}/target-temperature", json={"value": value})

    async def _request(self, method: str, path: str, json: Any = None) -> Any:
        access_token = self._tokens.access_token or await self._refresh(None)
        response_status, data = await self._send(method, path, access_token, json)
        if response_status == HTTPStatus.UNAUTHORIZED:
            # The access token lives 15 minutes; get a new one once and retry.
            access_token = await self._refresh(access_token)
            response_status, data = await self._send(method, path, access_token, json)
            if response_status == HTTPStatus.UNAUTHORIZED:
                raise CaldevoAuthError

        if response_status in (HTTPStatus.OK, HTTPStatus.NO_CONTENT):
            return data
        if response_status == HTTPStatus.TOO_MANY_REQUESTS:
            raise CaldevoRateLimitError
        if response_status == HTTPStatus.FORBIDDEN and method == "GET":
            # The user lost access to the organisation while the access token was still valid.
            raise CaldevoAuthError
        if HTTPStatus.BAD_REQUEST <= response_status < HTTPStatus.INTERNAL_SERVER_ERROR:
            detail = data.get("detail") if isinstance(data, dict) else None
            raise CaldevoRequestRejectedError(response_status, detail)
        raise CaldevoConnectionError(f"{method} {path} failed with HTTP {response_status}")

    async def _send(self, method: str, path: str, token: str, json: Any) -> tuple[int, Any]:
        try:
            async with self._session.request(
                method,
                f"{self._server}{API_PREFIX}{path}",
                json=json,
                headers={"Authorization": f"Bearer {token}"},
                timeout=REQUEST_TIMEOUT,
            ) as response:
                body = await response.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CaldevoConnectionError(str(err)) from err
        try:
            return response.status, json_loads(body) if body else None
        except ValueError:
            # A proxy's HTML error page; the status says enough.
            return response.status, None

    async def _refresh(self, expired_access_token: str | None) -> str:
        async with self._tokens.lock:
            # Another request may have refreshed while this one waited; refresh tokens are single use.
            if self._tokens.access_token and self._tokens.access_token != expired_access_token:
                return self._tokens.access_token

            status, data = await self._send("POST", "/session/refresh", self._tokens.refresh_token, None)
            if status == HTTPStatus.UNAUTHORIZED:
                await asyncio.sleep(REFRESH_RETRY_DELAY_SECONDS)
                status, data = await self._send("POST", "/session/refresh", self._tokens.refresh_token, None)
            if status == HTTPStatus.UNAUTHORIZED:
                raise CaldevoAuthError
            if status == HTTPStatus.TOO_MANY_REQUESTS:
                raise CaldevoRateLimitError
            if status != HTTPStatus.OK:
                raise CaldevoConnectionError(f"Token refresh failed with HTTP {status}")

            with _unexpected_body("token refresh"):
                access_token, refresh_token = data["token"], data["refreshToken"]
            replaced = self._tokens.refresh_token
            self._tokens.access_token = access_token
            self._tokens.refresh_token = refresh_token
            if self._on_refresh_token is not None:
                self._on_refresh_token(refresh_token, replaced)
            return access_token


@contextmanager
def _unexpected_body(what: str) -> Iterator[None]:
    """A 200 with a body that doesn't match the contract (a proxy page, a broken deployment) is a server problem."""
    try:
        yield
    except (KeyError, TypeError, ValueError) as err:
        raise CaldevoConnectionError(f"Unexpected {what} response from caldevo: {err!r}") from err


def is_insecure_server(server: str) -> bool:
    """Plain http only for servers in the local network: a refresh token is valid for 30 days."""
    parts = urlsplit(normalize_server(server))
    if parts.scheme == "https":
        return False
    host = (parts.hostname or "").lower()
    if host == "localhost" or host.endswith((".local", ".localhost", ".test")):
        return False
    try:
        address = ip_address(host)
    except ValueError:
        return True
    return address.is_global


def normalize_server(server: str) -> str:
    """``web.caldevo.app`` and ``https://web.caldevo.app/`` both mean ``https://web.caldevo.app``."""
    server = server.strip().rstrip("/")
    if "://" not in server:
        server = f"https://{server}"
    return server
