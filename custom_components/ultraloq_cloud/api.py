"""Async client for the ULTRALOQ Air cloud API (https://air.ultraloq.com/api/).

Every endpoint is POST. Success is ``code`` 0 or 200 inside an HTTP 200 body,
not the HTTP status alone. The JWT is sent as ``X-Token``. There is no refresh
endpoint: callers log in again before ``exp`` and after token errors
101, 502, 20011, and 21022.

User-centric access calls take ``device_uuid`` as an array and ``user_id`` as
a scalar. Lock-centric calls flip that. This client uses the user-centric
shape, plus ``device/lock/access/user/status`` (both scalars) to enable or
disable one user on one lock.

A mutation that returns code 200 was accepted by the cloud. The lock may
apply it later, especially if it is offline. Mutation methods re-read cloud
state once and report ``cloud_confirmed``. They do not retry the write.

PINs and key-card numbers come back from the API in plaintext. Parsed models
and return values omit them. The update call has to send the current PIN and
key card back because the UI sends the whole record; those values stay in the
request body and are never logged or returned.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from .const import (
    ACCESS_METHODS,
    ACTIVITY_MAX_PAGES,
    ACTIVITY_PAGE_LIMIT,
    API_BASE,
    BATTERY_LABELS,
    CREDENTIAL_ERROR_CODES,
    DEFAULT_MIN_INTERVAL,
    DOOR_LABELS,
    ERROR_MESSAGES,
    LOCK_STATE_LABELS,
    REQUEST_TIMEOUT,
    SUCCESS_CODES,
    TOKEN_ERROR_CODES,
    TOKEN_LIFETIME,
    TOKEN_REFRESH_MARGIN,
    USER_TYPE_ADMIN,
    USER_TYPE_NAMES,
    USER_TYPE_NORMAL,
    USER_TYPE_TEMPORARY,
    WEEKDAY_NAMES,
    WORK_MODE_LABELS,
)

_LOGGER = logging.getLogger(__name__)

PIN_RE = re.compile(r"^\d{4,8}$")
_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOCK_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")
_UNAUTHENTICATED_PREFIXES = ("login", "user/login", "personal/login", "forget", "ajax")

Clock = Callable[[], float]
Sleeper = Callable[[float], Awaitable[None]]
TokenCallback = Callable[[str, float], None]


class UltraloqError(Exception):
    """API response that is not a success code."""

    def __init__(self, code: int, message: str | None = None) -> None:
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, f"ULTRALOQ error {code}")
        super().__init__(self.message)


class UltraloqAuthError(UltraloqError):
    """Token or credential failure."""


class UltraloqTwoFactorError(UltraloqAuthError):
    """Login succeeded far enough to show that 2FA is still enabled."""

    def __init__(self) -> None:
        super().__init__(
            0,
            "Two-factor authentication is enabled. Turn off 2FA in ULTRALOQ Air "
            "and try again.",
        )


class UltraloqConnectionError(UltraloqError):
    """Network failure talking to the ULTRALOQ cloud."""

    def __init__(self, message: str = "Could not reach ULTRALOQ") -> None:
        super().__init__(-1, message)


class InvalidInputError(UltraloqError):
    """Caller input the cloud would not accept, rejected locally."""

    def __init__(self, message: str) -> None:
        super().__init__(0, message)


def error_from_code(code: int) -> UltraloqError:
    """Build the exception for a documented ``code`` value."""
    if code in TOKEN_ERROR_CODES or code in CREDENTIAL_ERROR_CODES:
        return UltraloqAuthError(code)
    return UltraloqError(code)


def jwt_expiry(token: str) -> float | None:
    """Read ``exp`` from a JWT without verifying the signature.

    The server still checks the signature. The claim is only used to log in
    again before the token ends.
    """
    try:
        payload_b64 = token.split(".")[1]
    except IndexError:
        return None
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded))
    except ValueError, json.JSONDecodeError, UnicodeDecodeError:
        return None
    try:
        return float(payload["exp"])
    except KeyError, TypeError, ValueError:
        return None


def validate_pin(pin: str) -> str:
    """Return a 4-8 digit PIN or raise InvalidInputError.

    The web UI requires this length. Whether the server enforces it was not
    captured.
    """
    value = pin.strip()
    if PIN_RE.fullmatch(value) is None:
        raise InvalidInputError("PIN must be 4 to 8 digits")
    return value


def validate_lock_uuids(values: list[str]) -> list[str]:
    """Normalize lock ids to uppercase MAC addresses."""
    if not values:
        raise InvalidInputError("Select at least one lock")
    normalized: list[str] = []
    for value in values:
        text = value.strip().upper()
        if _MAC_RE.fullmatch(text) is None:
            raise InvalidInputError("Lock ids look like 0C:7F:ED:15:AA:71")
        if text not in normalized:
            normalized.append(text)
    return normalized


def parse_user_type(value: Any) -> int:
    """Map a service value to the API user_type integer."""
    if isinstance(value, int) and value in USER_TYPE_NAMES:
        return value
    key = str(value).strip().lower()
    named = {
        "normal": USER_TYPE_NORMAL,
        "temporary": USER_TYPE_TEMPORARY,
        "admin": USER_TYPE_ADMIN,
    }
    if key in named:
        return named[key]
    if key in {"0", "2", "3"}:
        return int(key)
    raise InvalidInputError("user_type must be normal, temporary, or admin")


def parse_weeks(values: list[Any] | None, *, user_type: int) -> list[int]:
    """Normalize weekday values. 0 is Sunday, matching the API."""
    if not values:
        if user_type == USER_TYPE_TEMPORARY and values == []:
            raise InvalidInputError("Temporary access needs at least one weekday")
        return [0, 1, 2, 3, 4, 5, 6]
    weeks: list[int] = []
    for value in values:
        if isinstance(value, bool):
            raise InvalidInputError(
                "weeks must be days 0 (Sunday) through 6 (Saturday)"
            )
        if isinstance(value, int) or (
            isinstance(value, str) and value.strip().isdigit()
        ):
            day = int(value)
        else:
            day = WEEKDAY_NAMES.get(str(value).strip().lower(), -1)
        if day < 0 or day > 6:
            raise InvalidInputError(
                "weeks must be days 0 (Sunday) through 6 (Saturday)"
            )
        if day not in weeks:
            weeks.append(day)
    return weeks


def _has_zone(value: str) -> bool:
    return (
        value.endswith("Z")
        or value.endswith("z")
        or "+" in value[10:]
        or value.endswith("-00:00")
    )


def normalize_date(value: str | None, *, end: bool) -> str:
    """Format a date the way the access API stores it.

    Strings are lock-local times with a Z suffix. They are not converted
    between time zones.
    """
    if not value:
        return "1970-01-01T23:59:59Z" if end else "1970-01-01T00:00:00Z"
    text = value.strip()
    if "T" in text:
        return text if _has_zone(text) else f"{text}Z"
    if _DATE_RE.fullmatch(text):
        return f"{text}T23:59:59Z" if end else f"{text}T00:00:00Z"
    raise InvalidInputError("Dates must be YYYY-MM-DD or an ISO timestamp")


def normalize_clock(value: str | None, *, end: bool) -> str:
    """Format a daily window on the 1970-01-01 placeholder date the API uses."""
    if not value:
        return "1970-01-01T23:59:59Z" if end else "1970-01-01T00:00:00Z"
    text = value.strip()
    if "T" in text:
        return text if _has_zone(text) else f"{text}Z"
    if _CLOCK_RE.fullmatch(text):
        if len(text) == 5:
            text = f"{text}:00"
        return f"1970-01-01T{text}Z"
    raise InvalidInputError("Times must be HH:MM or an ISO timestamp")


def _label(table: Mapping[int, str], code: int | None) -> str | None:
    if code is None:
        return None
    return table.get(code, "unknown")


def battery_label(code: int | None) -> str | None:
    return _label(BATTERY_LABELS, code)


def lock_state_label(code: int | None) -> str | None:
    return _label(LOCK_STATE_LABELS, code)


def work_mode_label(code: int | None) -> str | None:
    return _label(WORK_MODE_LABELS, code)


def door_label(code: int | None) -> str | None:
    return _label(DOOR_LABELS, code)


def decode_action(topic: str) -> str:
    """Derive the operation from a log topic.

    The bundle treats a topic whose action contains "unlock" as unlocked and
    otherwise treats "lock" as locked. ``lock/disconnect`` and ``door/olt``
    are alerts, not bolt motions. ``door/olt`` is not defined beyond the
    captured topic, so it stays ``door_olt``.
    """
    tail = (topic or "").split("/")[-1].lower()
    if "unlock" in tail:
        return "unlock"
    if tail in {"lock", "auto_lock", "manual_lock"}:
        return "lock"
    if tail == "disconnect":
        return "disconnect"
    if tail == "olt":
        return "door_olt"
    return tail or "unknown"


def decode_method(access_type: int | None) -> str:
    """Map ``access_type`` to a credential or channel name."""
    if access_type is None:
        return "unknown"
    return ACCESS_METHODS.get(int(access_type), "unknown")


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _tag_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item not in (None, "")]
    if isinstance(value, str) and value.strip():
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _first_tag(value: Any) -> str:
    tags = _tag_list(value)
    return tags[0] if tags else ""


def _cardid_for_update(value: Any) -> str:
    """Preserve a key card on edit. Never log the result."""
    if value in (None, "", 0, "0"):
        return ""
    return str(value)


def _date_part(value: str | None) -> str | None:
    if not value:
        return None
    return value[:10]


def _clock_part(value: str | None) -> str | None:
    if not value or "T" not in value:
        return None
    return value.split("T", 1)[1][:8]


def _is_login_path(path: str) -> bool:
    return path.startswith(_UNAUTHENTICATED_PREFIXES)


@dataclass(frozen=True)
class LoginResult:
    """Token from a 2FA-off login. The password is not retained here."""

    token: str
    expires_at: float
    user_uuid: str
    email: str
    two_factor: int


@dataclass(frozen=True)
class UserSummary:
    """User fields safe to keep in coordinator state."""

    user_id: int
    username: str
    enabled: bool
    tags: list[str]
    extra_tags: list[str]
    lock_count: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "enabled": self.enabled,
            "tags": self.tags,
            "extra_tags": self.extra_tags,
            "lock_count": self.lock_count,
        }


@dataclass(frozen=True)
class PublicUser:
    """User record returned by list_users. PIN and key card are omitted."""

    user_id: int
    username: str
    email: str
    phone_prefix: str
    phone: str
    address: str
    enabled: bool
    tags: list[str]
    extra_tags: list[str]
    lock_count: int | None
    created_time: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "email": self.email,
            "phone_prefix": self.phone_prefix,
            "phone": self.phone,
            "address": self.address,
            "enabled": self.enabled,
            "tags": self.tags,
            "extra_tags": self.extra_tags,
            "lock_count": self.lock_count,
            "created_time": self.created_time,
        }

    def summary(self) -> UserSummary:
        return UserSummary(
            user_id=self.user_id,
            username=self.username,
            enabled=self.enabled,
            tags=list(self.tags),
            extra_tags=list(self.extra_tags),
            lock_count=self.lock_count,
        )


@dataclass(frozen=True)
class Activity:
    """One access-log or events-feed row, without secrets."""

    log_id: str
    lock_uuid: str
    lock_name: str | None
    user_id: int | None
    user_name: str | None
    action: str
    method: str
    timestamp: str
    topic: str
    access_type: int | None
    source: str

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "log_id": self.log_id,
            "lock_uuid": self.lock_uuid,
            "lock_name": self.lock_name,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "action": self.action,
            "method": self.method,
            "timestamp": self.timestamp,
            "topic": self.topic,
            "access_type": self.access_type,
            "source": self.source,
        }
        return {key: value for key, value in payload.items() if value is not None}


@dataclass
class LockInfo:
    """A lock from ``device/page``. Mutable so a poll can attach activity."""

    uuid: str
    name: str
    model: str | None
    serial_number: str | None
    firmware: str | None
    online: bool | None
    battery: int | None
    is_locked: int | None
    work_mode: int | None
    door_sensor: int | None
    address_name: str | None
    room_name: str | None
    user_total: int | None
    user_max: int | None
    timezone_id: int | None
    last_activity: Activity | None = None
    allow_work_modes: list[int] = field(default_factory=lambda: [0, 1, 2])

    def apply_reported_status(self, status: Mapping[str, Any]) -> None:
        """Merge a status payload into this lock. Ignores unknown values."""
        if (
            "battery" in status
            and (value := _as_int(status.get("battery"))) is not None
        ):
            self.battery = value
        if (
            "is_locked" in status
            and (value := _as_int(status.get("is_locked"))) is not None
        ):
            self.is_locked = value
        if (
            "work_mode" in status
            and (value := _as_int(status.get("work_mode"))) is not None
        ):
            self.work_mode = value
        if (
            "door_sensor" in status
            and (value := _as_int(status.get("door_sensor"))) is not None
        ):
            self.door_sensor = value
        if status.get("version"):
            self.firmware = str(status["version"])

    def as_dict(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "name": self.name,
            "model": self.model,
            "serial_number": self.serial_number,
            "firmware": self.firmware,
            "online": self.online,
            "battery": battery_label(self.battery),
            "battery_code": self.battery,
            "reported_state": lock_state_label(self.is_locked),
            "reported_state_code": self.is_locked,
            "work_mode": work_mode_label(self.work_mode),
            "allow_work_modes": list(self.allow_work_modes),
            "door": door_label(self.door_sensor),
            "address": self.address_name,
            "room": self.room_name,
            "user_count": self.user_total,
            "user_max": self.user_max,
            "last_activity": None
            if self.last_activity is None
            else self.last_activity.as_dict(),
        }


@dataclass(frozen=True)
class LockAccess:
    """One user's access to one lock."""

    uuid: str
    name: str | None
    model: str | None
    online: bool | None
    user_type: int
    enabled: bool
    is_app: bool
    is_remote: bool
    is_notification: bool
    start_date: str | None
    end_date: str | None
    start_time: str | None
    end_time: str | None
    weeks: list[int]
    times: int
    fingerprints: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "name": self.name,
            "model": self.model,
            "online": self.online,
            "user_type": USER_TYPE_NAMES.get(self.user_type, str(self.user_type)),
            "user_type_code": self.user_type,
            "enabled": self.enabled,
            "is_app": self.is_app,
            "is_remote": self.is_remote,
            "is_notification": self.is_notification,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "weeks": list(self.weeks),
            "times": self.times,
            "fingerprints": self.fingerprints,
        }


@dataclass(frozen=True)
class AccessSpec:
    """Access body shared by the add and update endpoints."""

    user_type: int = USER_TYPE_NORMAL
    start_date: str | None = None
    end_date: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    weeks: list[int] | None = None
    times: int = 0
    is_app: bool = False
    is_remote: bool = False
    is_notification: bool = False
    notify: list[str] = field(default_factory=list)

    def to_api(self) -> dict[str, Any]:
        is_app = 1 if self.is_app else 0
        is_remote = 1 if self.is_remote else 0
        is_notification = 1 if self.is_notification else 0
        if self.user_type == USER_TYPE_ADMIN:
            is_app = is_remote = is_notification = 1
        if self.user_type == USER_TYPE_TEMPORARY:
            is_remote = 0
        weeks = list(self.weeks) if self.weeks is not None else [0, 1, 2, 3, 4, 5, 6]
        notify = [item for item in self.notify if item in {"email", "phone"}]
        return {
            "is_app": is_app,
            "is_remote": is_remote,
            "is_notification": is_notification,
            "user_type": self.user_type,
            "start_date": normalize_date(self.start_date, end=False),
            "end_date": normalize_date(self.end_date, end=True),
            "start_time": normalize_clock(self.start_time, end=False),
            "end_time": normalize_clock(self.end_time, end=True),
            "weeks": weeks,
            "times": int(self.times),
            "notify": notify,
        }


@dataclass(frozen=True)
class MutationResult:
    """Cloud write plus one follow-up read. Never includes a PIN."""

    cloud_confirmed: bool
    user_id: int | None = None
    username: str | None = None
    locks: list[LockAccess] | None = None
    enabled: bool | None = None
    deleted: bool | None = None
    pin_updated: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"cloud_confirmed": self.cloud_confirmed}
        if self.user_id is not None:
            payload["user_id"] = self.user_id
        if self.username is not None:
            payload["username"] = self.username
        if self.locks is not None:
            payload["locks"] = [item.as_dict() for item in self.locks]
        if self.enabled is not None:
            payload["enabled"] = self.enabled
        if self.deleted is not None:
            payload["deleted"] = self.deleted
        if self.pin_updated is not None:
            payload["pin_updated"] = self.pin_updated
        return payload


@dataclass(frozen=True)
class LogPage:
    """One page of ``logs``."""

    entries: list[Activity]
    page: int
    limit: int
    total_items: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "entries": [item.as_dict() for item in self.entries],
            "page": self.page,
            "limit": self.limit,
            "total_items": self.total_items,
        }


def parse_public_user(raw: Mapping[str, Any]) -> PublicUser:
    """Parse a user object, dropping ``password`` and ``cardid``."""
    return PublicUser(
        user_id=int(raw["id"]),
        username=str(raw.get("username") or ""),
        email=str(raw.get("email") or ""),
        phone_prefix=str(raw.get("phone_prex") or ""),
        phone=str(raw.get("phone") or ""),
        address=str(raw.get("address") or ""),
        enabled=int(raw.get("status") or 0) == 1,
        tags=_tag_list(raw.get("tag1")),
        extra_tags=_tag_list(raw.get("tag2")),
        lock_count=_as_int(raw.get("locks")),
        created_time=raw.get("createdtime"),
    )


def parse_activity(raw: Mapping[str, Any], *, source: str) -> Activity | None:
    """Parse a ``logs`` or ``events/scroll`` row."""
    log_id = raw.get("id")
    if not log_id:
        return None
    device = raw.get("device") if isinstance(raw.get("device"), dict) else {}
    user_id, user_name = _lockuser(raw.get("lockuser"))
    topic = str(raw.get("topic") or "")
    access_raw = raw.get("access_type")
    access_type = _as_int(access_raw)
    return Activity(
        log_id=str(log_id),
        lock_uuid=str(device.get("uuid") or ""),
        lock_name=device.get("name"),
        user_id=user_id,
        user_name=user_name,
        action=decode_action(topic),
        method=decode_method(access_type),
        timestamp=str(raw.get("eventtime") or ""),
        topic=topic,
        access_type=access_type,
        source=source,
    )


def _lockuser(value: Any) -> tuple[int | None, str | None]:
    if not isinstance(value, dict):
        return None, None
    user_id = _as_int(value.get("id"))
    if user_id == 0:
        user_id = None
    username = str(value.get("username") or "").strip() or None
    return user_id, username


def _work_modes(value: Any) -> list[int]:
    if not isinstance(value, list):
        return [0, 1, 2]
    modes = [mode for item in value if (mode := _as_int(item)) in {0, 1, 2}]
    return modes or [0, 1, 2]


def parse_lock_item(item: Mapping[str, Any]) -> LockInfo:
    """Parse a ``device/page`` row. Street address and coordinates are dropped."""
    lock = item.get("lock") if isinstance(item.get("lock"), dict) else item
    status = lock.get("status") if isinstance(lock.get("status"), dict) else {}
    address = item.get("address") if isinstance(item.get("address"), dict) else {}
    room = item.get("room") if isinstance(item.get("room"), dict) else {}
    users = lock.get("users") if isinstance(lock.get("users"), dict) else {}
    online_raw = lock.get("online")
    online = None if online_raw is None else bool(int(online_raw))
    return LockInfo(
        uuid=str(lock["uuid"]),
        name=str(lock.get("name") or lock["uuid"]),
        model=lock.get("model") or status.get("model"),
        serial_number=lock.get("serialnumber"),
        firmware=status.get("version") or lock.get("version"),
        online=online,
        battery=_as_int(status.get("battery")),
        is_locked=_as_int(status.get("is_locked")),
        work_mode=_as_int(status.get("work_mode")),
        door_sensor=_as_int(status.get("door_sensor")),
        address_name=address.get("name"),
        room_name=room.get("name"),
        user_total=_as_int(users.get("total")),
        user_max=_as_int(users.get("max")),
        timezone_id=_as_int(lock.get("timezone_id")),
        allow_work_modes=_work_modes(lock.get("allow_workmodel")),
    )


def parse_lock_access(item: Mapping[str, Any]) -> LockAccess:
    """Parse a ``user/device/page`` row."""
    lock = item.get("lock") if isinstance(item.get("lock"), dict) else {}
    access = item.get("access") if isinstance(item.get("access"), dict) else {}
    online_raw = lock.get("online")
    online = None if online_raw is None else bool(int(online_raw))
    user_type = _as_int(access.get("user_type")) or 0
    return LockAccess(
        uuid=str(lock.get("uuid") or ""),
        name=lock.get("name"),
        model=lock.get("model"),
        online=online,
        user_type=user_type,
        enabled=int(access.get("status") or 0) == 1,
        is_app=int(access.get("is_app") or 0) == 1,
        is_remote=int(access.get("is_remote") or 0) == 1,
        is_notification=int(access.get("is_notification") or 0) == 1,
        start_date=access.get("start_date"),
        end_date=access.get("end_date"),
        start_time=access.get("start_time"),
        end_time=access.get("end_time"),
        weeks=[int(day) for day in access.get("weeks") or []],
        times=int(access.get("times") or 0),
        fingerprints=int(access.get("finger") or 0),
    )


def grant_spec_from_mapping(data: Mapping[str, Any]) -> AccessSpec:
    """Build a full access body for a new grant, applying documented defaults."""
    user_type = parse_user_type(data.get("user_type", "normal"))
    if user_type == USER_TYPE_TEMPORARY and (
        not data.get("start_date") or not data.get("end_date")
    ):
        raise InvalidInputError(
            "Temporary access needs start_date and end_date (YYYY-MM-DD, lock-local)"
        )
    weeks = (
        parse_weeks(list(data["weeks"]), user_type=user_type)
        if "weeks" in data
        else [0, 1, 2, 3, 4, 5, 6]
    )
    notify = list(data.get("notify") or [])
    if any(item not in {"email", "phone"} for item in notify):
        raise InvalidInputError("notify must be email, phone, or both")
    times = int(data.get("times") or 0)
    if times < 0:
        raise InvalidInputError("times cannot be negative")
    return AccessSpec(
        user_type=user_type,
        start_date=data.get("start_date"),
        end_date=data.get("end_date"),
        start_time=data.get("start_time"),
        end_time=data.get("end_time"),
        weeks=weeks,
        times=times,
        is_app=bool(data.get("is_app")),
        is_remote=bool(data.get("is_remote")),
        is_notification=bool(data.get("is_notification")),
        notify=notify,
    )


_SCHEDULE_KEYS = frozenset(
    {
        "user_type",
        "start_date",
        "end_date",
        "start_time",
        "end_time",
        "weeks",
        "times",
        "is_app",
        "is_remote",
        "is_notification",
        "notify",
    }
)


def access_changes_from_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    """Copy only the access fields the caller actually sent."""
    changes: dict[str, Any] = {}
    for key in _SCHEDULE_KEYS:
        if key in data:
            changes[key] = data[key]
    if "enabled" in data:
        changes["enabled"] = bool(data["enabled"])
    if "notify" in changes and any(
        item not in {"email", "phone"} for item in changes["notify"]
    ):
        raise InvalidInputError("notify must be email, phone, or both")
    if "times" in changes and int(changes["times"]) < 0:
        raise InvalidInputError("times cannot be negative")
    if "user_type" in changes:
        changes["user_type"] = parse_user_type(changes["user_type"])
    if "weeks" in changes:
        user_type = changes.get("user_type", USER_TYPE_NORMAL)
        changes["weeks"] = parse_weeks(list(changes["weeks"]), user_type=user_type)
    return changes


def merge_access(base: LockAccess, changes: Mapping[str, Any]) -> AccessSpec:
    """Overlay a partial update on the access the cloud currently stores."""
    user_type = changes.get("user_type", base.user_type)
    if "weeks" in changes:
        weeks = list(changes["weeks"])
    elif base.weeks:
        weeks = list(base.weeks)
    else:
        weeks = [0, 1, 2, 3, 4, 5, 6]
    start_date = changes.get("start_date", base.start_date)
    end_date = changes.get("end_date", base.end_date)
    if user_type == USER_TYPE_TEMPORARY and (
        not start_date or str(start_date).startswith("1970-01-01")
    ):
        raise InvalidInputError(
            "Temporary access needs start_date and end_date (YYYY-MM-DD, lock-local)"
        )
    notify = list(changes.get("notify") or [])
    return AccessSpec(
        user_type=user_type,
        start_date=start_date,
        end_date=end_date,
        start_time=changes.get("start_time", base.start_time),
        end_time=changes.get("end_time", base.end_time),
        weeks=weeks,
        times=int(changes["times"]) if "times" in changes else base.times,
        is_app=bool(changes["is_app"]) if "is_app" in changes else base.is_app,
        is_remote=bool(changes["is_remote"])
        if "is_remote" in changes
        else base.is_remote,
        is_notification=(
            bool(changes["is_notification"])
            if "is_notification" in changes
            else base.is_notification
        ),
        notify=notify,
    )


def access_matches(current: LockAccess, spec: AccessSpec, *, enabled: bool) -> bool:
    """Compare a follow-up read with what we sent.

    Normal and admin schedules are stored as 1970 placeholders and empty
    weeks even when the request sent a full week, so only user type and
    enabled state are compared for those. Temporary schedules are compared
    on the fields the capture showed the server echoing back.
    """
    if current.user_type != spec.user_type or current.enabled != enabled:
        return False
    if spec.user_type != USER_TYPE_TEMPORARY:
        return True
    wanted = spec.to_api()
    return (
        sorted(current.weeks) == sorted(wanted["weeks"])
        and current.times == wanted["times"]
        and _date_part(current.start_date) == _date_part(wanted["start_date"])
        and _date_part(current.end_date) == _date_part(wanted["end_date"])
        and _clock_part(current.start_time) == _clock_part(wanted["start_time"])
        and _clock_part(current.end_time) == _clock_part(wanted["end_time"])
    )


class UltraloqClient:
    """Serialized aiohttp client with a short pause between cloud calls."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        *,
        token: str | None = None,
        token_exp: float | None = None,
        on_token: TokenCallback | None = None,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        now: Clock | None = None,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._token = token
        self._token_exp = token_exp
        self._on_token = on_token
        self._min_interval = min_interval
        self._clock = clock or time.monotonic
        self._sleep = sleeper or asyncio.sleep
        self._now = now or time.time
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    def __repr__(self) -> str:
        return (
            f"<UltraloqClient email={self._email!r} authenticated={bool(self._token)}>"
        )

    @property
    def token(self) -> str | None:
        return self._token

    @property
    def email(self) -> str:
        return self._email

    @property
    def session(self) -> aiohttp.ClientSession:
        return self._session

    async def async_login(self) -> LoginResult:
        async with self._lock:
            return await self._login_locked()

    async def async_list_locks(self) -> list[LockInfo]:
        async with self._lock:
            return await self._list_locks_locked()

    async def async_get_device_status(self, device_uuid: str) -> dict[str, Any]:
        """Live status for one lock. The cloud key is the lock uuid."""
        async with self._lock:
            data = await self._request_locked(
                "device/status/get",
                {"device_uuid": device_uuid},
                authenticated=True,
                retry=True,
            )
        if not isinstance(data, dict):
            return {}
        status = data.get(device_uuid)
        if isinstance(status, dict):
            return status
        for value in data.values():
            if isinstance(value, dict) and "is_locked" in value:
                return value
        return {}

    async def async_lock_command(self, device_uuid: str) -> None:
        """Queue a lock. ``code`` 200 means accepted, not finished."""
        async with self._lock:
            await self._request_locked(
                "device/lock/command/lock",
                {"device_uuid": [device_uuid]},
                authenticated=True,
                retry=True,
            )

    async def async_unlock_command(self, device_uuid: str) -> None:
        """Queue an unlock. ``code`` 200 means accepted, not finished."""
        async with self._lock:
            await self._request_locked(
                "device/lock/command/unlock",
                {"device_uuid": [device_uuid]},
                authenticated=True,
                retry=True,
            )

    async def async_work_mode_command(self, device_uuid: str, mode: int) -> None:
        """Queue a work-mode change.

        ``device/lock/command/worktype`` is known from the Air bundle, not from
        a captured call. The body matches that description: ``device_uuid`` is
        an array and ``type`` is 0 normal, 1 passage, or 2 lockout.
        """
        async with self._lock:
            await self._request_locked(
                "device/lock/command/worktype",
                {"device_uuid": [device_uuid], "type": mode},
                authenticated=True,
                retry=True,
            )

    async def async_list_user_summaries(self) -> list[UserSummary]:
        async with self._lock:
            users = await self._list_public_users_locked()
        return [user.summary() for user in users]

    async def async_list_users_with_access(self) -> list[dict[str, Any]]:
        async with self._lock:
            users = await self._list_public_users_locked()
            payload: list[dict[str, Any]] = []
            for user in users:
                locks = await self._list_user_access_locked(user.user_id)
                item = user.as_dict()
                item["locks"] = [lock.as_dict() for lock in locks]
                payload.append(item)
        return payload

    async def async_add_user(
        self,
        *,
        name: str,
        pin: str,
        email: str = "",
        phone: str = "",
        phone_prefix: str = "+1",
        address: str = "",
        tag: str = "Guest",
        extra_tags: list[str] | None = None,
        lock_uuids: list[str] | None = None,
        spec: AccessSpec | None = None,
    ) -> MutationResult:
        async with self._lock:
            return await self._add_user_locked(
                name=name,
                pin=pin,
                email=email,
                phone=phone,
                phone_prefix=phone_prefix,
                address=address,
                tag=tag,
                extra_tags=extra_tags or [],
                lock_uuids=lock_uuids or [],
                spec=spec or AccessSpec(),
            )

    async def async_update_user(
        self, user_id: int, changes: Mapping[str, Any]
    ) -> MutationResult:
        async with self._lock:
            return await self._update_user_locked(user_id, changes)

    async def async_set_user_enabled(
        self, user_id: int, *, enabled: bool
    ) -> MutationResult:
        async with self._lock:
            return await self._set_user_enabled_locked(user_id, enabled=enabled)

    async def async_delete_user(self, user_id: int) -> MutationResult:
        async with self._lock:
            return await self._delete_user_locked(user_id)

    async def async_grant_access(
        self, user_id: int, lock_uuids: list[str], spec: AccessSpec
    ) -> MutationResult:
        async with self._lock:
            uuids = validate_lock_uuids(lock_uuids)
            await self._post_access_locked(
                "user/device/access/lock/add", user_id, uuids, spec
            )
            return await self._confirm_access_locked(user_id, uuids, spec, enabled=True)

    async def async_update_access(
        self, user_id: int, lock_uuids: list[str], changes: Mapping[str, Any]
    ) -> MutationResult:
        async with self._lock:
            return await self._update_access_locked(user_id, lock_uuids, changes)

    async def async_revoke_access(
        self, user_id: int, lock_uuids: list[str]
    ) -> MutationResult:
        async with self._lock:
            uuids = validate_lock_uuids(lock_uuids)
            await self._request_locked(
                "user/device/access/lock/delete",
                {"device_uuid": uuids, "user_id": user_id},
                authenticated=True,
                retry=True,
            )
            refreshed = await self._list_user_access_locked(user_id)
            remaining = {item.uuid for item in refreshed}
            confirmed = all(uuid not in remaining for uuid in uuids)
            return MutationResult(
                user_id=user_id,
                cloud_confirmed=confirmed,
                locks=refreshed,
            )

    async def async_get_logs(
        self,
        *,
        lock_uuid: str | None = None,
        user_id: int | None = None,
        page: int = 1,
        limit: int = 30,
        start: str | None = None,
        end: str | None = None,
        access_type: int | None = None,
    ) -> LogPage:
        async with self._lock:
            return await self._get_logs_locked(
                lock_uuid=lock_uuid,
                user_id=user_id,
                page=page,
                limit=limit,
                start=start,
                end=end,
                access_type=access_type,
            )

    async def async_collect_activity(
        self,
        *,
        seen: set[str],
        seeded: bool,
        max_pages: int = ACTIVITY_MAX_PAGES,
        limit: int = ACTIVITY_PAGE_LIMIT,
    ) -> list[Activity]:
        """Return recent log and event rows.

        Before the cursor is seeded, only the newest page of each feed is
        read so history is not replayed. After that, paging continues until a
        known id or ``max_pages``.
        """
        async with self._lock:
            logs = await self._collect_source_locked(
                seen,
                seeded,
                max_pages,
                limit,
                kind="logs",
            )
            events = await self._collect_source_locked(
                seen,
                seeded,
                max_pages,
                limit,
                kind="events",
            )
        return logs + events

    async def _login_locked(self) -> LoginResult:
        data = await self._request_locked(
            "login",
            {
                "email": self._email,
                "password": self._password,
                "check": 0,
                "areaCode": "+1",
            },
            authenticated=False,
            retry=False,
        )
        if not isinstance(data, dict):
            raise UltraloqError(-1, "ULTRALOQ returned an unexpected login response")
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        try:
            two_fa = int(data.get("2fa", user.get("2fa", 0)) or 0)
        except TypeError, ValueError:
            two_fa = 0
        token = data.get("token")
        if two_fa != 0 or not token:
            if two_fa != 0:
                raise UltraloqTwoFactorError
            raise UltraloqError(-1, "ULTRALOQ login did not return a token")
        expires_at = jwt_expiry(str(token))
        if expires_at is None:
            try:
                expires_at = self._now() + float(data.get("expires") or TOKEN_LIFETIME)
            except TypeError, ValueError:
                expires_at = self._now() + TOKEN_LIFETIME
        self._token = str(token)
        self._token_exp = expires_at
        if self._on_token is not None:
            self._on_token(self._token, expires_at)
        return LoginResult(
            token=self._token,
            expires_at=expires_at,
            user_uuid=str(user.get("uuid") or ""),
            email=str(user.get("email") or self._email),
            two_factor=two_fa,
        )

    async def _ensure_token_locked(self) -> None:
        if (
            self._token
            and self._token_exp is not None
            and self._token_exp - self._now() > TOKEN_REFRESH_MARGIN
        ):
            return
        await self._login_locked()

    async def _pace(self) -> None:
        if self._min_interval <= 0:
            return
        now = self._clock()
        delay = self._next_at - now
        if delay > 0:
            await self._sleep(delay)
            now = self._clock()
        self._next_at = now + self._min_interval

    async def _request_locked(
        self,
        path: str,
        body: Mapping[str, Any],
        *,
        authenticated: bool,
        retry: bool,
    ) -> Any:
        if authenticated and not _is_login_path(path):
            await self._ensure_token_locked()
        await self._pace()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "HomeAssistant-ULTRALOQCloud/1.0",
            "X-Api-Version": "2.0",
            "X-Language": "en_us",
        }
        if authenticated and self._token and not _is_login_path(path):
            headers["X-Token"] = self._token
        try:
            async with self._session.post(
                f"{API_BASE}{path}",
                json=dict(body),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                status = response.status
                text = await response.text()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise UltraloqConnectionError from err
        if status != 200:
            raise UltraloqError(status, f"ULTRALOQ returned HTTP {status}")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as err:
            raise UltraloqError(-1, "ULTRALOQ returned invalid JSON") from err
        if not isinstance(payload, dict):
            raise UltraloqError(-1, "ULTRALOQ returned an unexpected response")
        try:
            code = int(payload.get("code"))
        except TypeError, ValueError:
            code = -1
        if code in SUCCESS_CODES:
            _LOGGER.debug("ULTRALOQ %s completed", path)
            return payload.get("data")
        _LOGGER.debug("ULTRALOQ %s returned code %s", path, code)
        if (
            code in TOKEN_ERROR_CODES
            and authenticated
            and retry
            and not _is_login_path(path)
        ):
            await self._login_locked()
            return await self._request_locked(
                path, body, authenticated=True, retry=False
            )
        raise error_from_code(code)

    async def _paginate_locked(
        self, path: str, extra: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, 51):
            body: dict[str, Any] = {"query": {}}
            if extra:
                body.update(extra)
            body["paginator"] = {"currentPage": page, "limit": 30}
            data = await self._request_locked(
                path, body, authenticated=True, retry=True
            )
            number_pages = 1
            if isinstance(data, dict):
                raw_chunk = data.get("data") or []
                paginator = data.get("paginator") or {}
                number_pages = int(
                    paginator.get("numberPages") or paginator.get("lastPage") or 0
                )
            elif isinstance(data, list):
                raw_chunk = data
            else:
                break
            if not isinstance(raw_chunk, list):
                break
            chunk = [item for item in raw_chunk if isinstance(item, dict)]
            items.extend(chunk)
            if not chunk:
                break
            if number_pages and page >= number_pages:
                break
            if not number_pages and len(chunk) < 30:
                break
        return items

    async def _list_locks_locked(self) -> list[LockInfo]:
        rows = await self._paginate_locked(
            "device/page",
            {
                "query": {"address_id": [], "keyword": ""},
                "sort": ["address.id", "DESC"],
            },
        )
        return [
            parse_lock_item(row) for row in rows if row.get("lock") or row.get("uuid")
        ]

    async def _list_public_users_locked(self) -> list[PublicUser]:
        rows = await self._paginate_locked("user/page", {"query": {}})
        return [parse_public_user(row) for row in rows if row.get("id") is not None]

    async def _find_user_raw_locked(self, user_id: int) -> dict[str, Any] | None:
        """Return the cloud's user record, including secret fields.

        Callers may put those fields in the next update body and must not log
        or return them.
        """
        for page in range(1, 51):
            data = await self._request_locked(
                "user/page",
                {"paginator": {"currentPage": page, "limit": 30}, "query": {}},
                authenticated=True,
                retry=True,
            )
            if not isinstance(data, dict):
                return None
            rows = data.get("data") or []
            if not isinstance(rows, list):
                return None
            for row in rows:
                if isinstance(row, dict) and _as_int(row.get("id")) == user_id:
                    return row
            paginator = data.get("paginator") or {}
            number_pages = int(
                paginator.get("numberPages") or paginator.get("lastPage") or 0
            )
            if (
                not rows
                or (number_pages and page >= number_pages)
                or (not number_pages and len(rows) < 30)
            ):
                return None
        return None

    async def _list_user_access_locked(self, user_id: int) -> list[LockAccess]:
        rows = await self._paginate_locked(
            "user/device/page",
            {"query": {"keyword": ""}, "user_id": user_id, "sort": []},
        )
        return [
            parse_lock_access(row) for row in rows if isinstance(row.get("lock"), dict)
        ]

    async def _add_user_locked(
        self,
        *,
        name: str,
        pin: str,
        email: str,
        phone: str,
        phone_prefix: str,
        address: str,
        tag: str,
        extra_tags: list[str],
        lock_uuids: list[str],
        spec: AccessSpec,
    ) -> MutationResult:
        username = name.strip()
        if not username:
            raise InvalidInputError("A user name is required")
        if len(extra_tags) > 5:
            raise InvalidInputError("A user can have at most 5 extra tags")
        secret = validate_pin(pin)
        created = await self._request_locked(
            "user/add",
            {
                "username": username,
                "password": secret,
                "email": email,
                "phone_prex": phone_prefix or "+1",
                "phone": phone,
                "address": address,
                "cardid": "",
                "tag1": tag or "Guest",
                "tag2": ",".join(extra_tags),
            },
            authenticated=True,
            retry=True,
        )
        if not isinstance(created, dict) or created.get("id") is None:
            raise UltraloqError(-1, "ULTRALOQ did not return a user id")
        user_id = int(created["id"])
        locks: list[LockAccess] = []
        confirmed = True
        uuids: list[str] = []
        if lock_uuids:
            uuids = validate_lock_uuids(lock_uuids)
            await self._post_access_locked(
                "user/device/access/lock/add", user_id, uuids, spec
            )
            locks = await self._list_user_access_locked(user_id)
            confirmed = all(
                access_matches(item, spec, enabled=True)
                for uuid in uuids
                for item in locks
                if item.uuid == uuid
            ) and {item.uuid for item in locks}.issuperset(uuids)
        return MutationResult(
            user_id=user_id,
            username=str(created.get("username") or username),
            cloud_confirmed=confirmed,
            locks=locks if uuids else None,
        )

    async def _update_user_locked(
        self, user_id: int, changes: Mapping[str, Any]
    ) -> MutationResult:
        raw = await self._find_user_raw_locked(user_id)
        if raw is None:
            raise UltraloqError(66002)
        username = str(changes.get("name", raw.get("username") or "")).strip()
        if not username:
            raise InvalidInputError("A user name is required")
        extra_tags = changes.get("extra_tags")
        if extra_tags is not None and len(list(extra_tags)) > 5:
            raise InvalidInputError("A user can have at most 5 extra tags")
        pin_value = changes.get("pin")
        if pin_value is not None:
            secret = validate_pin(str(pin_value))
        else:
            secret = str(raw.get("password") or "")
            if not secret:
                raise UltraloqError(
                    20001,
                    "ULTRALOQ did not return the current PIN, so the user record "
                    "cannot be updated safely",
                )
        tag = (
            str(changes["tag"]).strip()
            if changes.get("tag")
            else _first_tag(raw.get("tag1"))
        )
        tag2 = (
            ",".join(str(item) for item in extra_tags if item)
            if extra_tags is not None
            else ",".join(_tag_list(raw.get("tag2")))
        )
        await self._request_locked(
            "user/update",
            {
                "id": user_id,
                "username": username,
                "password": secret,
                "email": changes.get("email", raw.get("email") or ""),
                "phone_prex": changes.get(
                    "phone_prefix", raw.get("phone_prex") or "+1"
                ),
                "phone": changes.get("phone", raw.get("phone") or ""),
                "address": changes.get("address", raw.get("address") or ""),
                "cardid": _cardid_for_update(raw.get("cardid")),
                "tag1": tag or "Guest",
                "tag2": tag2,
            },
            authenticated=True,
            retry=True,
        )
        refreshed = await self._find_user_raw_locked(user_id)
        pin_updated: bool | None = None
        confirmed = False
        if refreshed is not None:
            confirmed = str(refreshed.get("username") or "") == username
            if pin_value is not None:
                pin_updated = str(refreshed.get("password") or "") == secret
                confirmed = confirmed and bool(pin_updated)
        return MutationResult(
            user_id=user_id,
            username=username,
            cloud_confirmed=confirmed,
            pin_updated=pin_updated,
        )

    async def _set_user_enabled_locked(
        self, user_id: int, *, enabled: bool
    ) -> MutationResult:
        await self._request_locked(
            "user/update/status",
            {"id": user_id, "status": 1 if enabled else 0},
            authenticated=True,
            retry=True,
        )
        refreshed = await self._find_user_raw_locked(user_id)
        confirmed = False
        username = None
        if refreshed is not None:
            username = str(refreshed.get("username") or "")
            confirmed = (int(refreshed.get("status") or 0) == 1) is enabled
        return MutationResult(
            user_id=user_id,
            username=username,
            enabled=enabled,
            cloud_confirmed=confirmed,
        )

    async def _delete_user_locked(self, user_id: int) -> MutationResult:
        await self._request_locked(
            "user/delete",
            {"id": [user_id]},
            authenticated=True,
            retry=True,
        )
        refreshed = await self._find_user_raw_locked(user_id)
        return MutationResult(
            user_id=user_id,
            deleted=refreshed is None,
            cloud_confirmed=refreshed is None,
        )

    async def _post_access_locked(
        self, path: str, user_id: int, lock_uuids: list[str], spec: AccessSpec
    ) -> None:
        body = spec.to_api()
        body["device_uuid"] = lock_uuids
        body["user_id"] = user_id
        await self._request_locked(path, body, authenticated=True, retry=True)

    async def _confirm_access_locked(
        self,
        user_id: int,
        lock_uuids: list[str],
        spec: AccessSpec,
        *,
        enabled: bool,
    ) -> MutationResult:
        refreshed = await self._list_user_access_locked(user_id)
        by_uuid = {item.uuid: item for item in refreshed}
        confirmed = all(
            uuid in by_uuid and access_matches(by_uuid[uuid], spec, enabled=enabled)
            for uuid in lock_uuids
        )
        return MutationResult(
            user_id=user_id,
            cloud_confirmed=confirmed,
            locks=refreshed,
            enabled=enabled,
        )

    async def _update_access_locked(
        self, user_id: int, lock_uuids: list[str], changes: Mapping[str, Any]
    ) -> MutationResult:
        uuids = validate_lock_uuids(lock_uuids)
        if not changes:
            raise InvalidInputError("Nothing to update")
        current = await self._list_user_access_locked(user_id)
        by_uuid = {item.uuid: item for item in current}
        missing = [uuid for uuid in uuids if uuid not in by_uuid]
        if missing:
            raise UltraloqError(
                10002,
                "That user does not have access to " + ", ".join(missing),
            )
        schedule_changes = {
            key: value for key, value in changes.items() if key in _SCHEDULE_KEYS
        }
        enabled = bool(changes["enabled"]) if "enabled" in changes else None
        spec: AccessSpec | None = None
        if schedule_changes:
            spec = merge_access(by_uuid[uuids[0]], schedule_changes)
            await self._post_access_locked(
                "user/device/access/lock/update", user_id, uuids, spec
            )
        if enabled is not None:
            for uuid in uuids:
                await self._request_locked(
                    "device/lock/access/user/status",
                    {
                        "user_id": user_id,
                        "device_uuid": uuid,
                        "status": 1 if enabled else 0,
                    },
                    authenticated=True,
                    retry=True,
                )
        refreshed = await self._list_user_access_locked(user_id)
        by_uuid = {item.uuid: item for item in refreshed}
        if spec is None:
            spec = merge_access(current_for(by_uuid, uuids[0], current), {})
        want_enabled = (
            enabled
            if enabled is not None
            else by_uuid.get(uuids[0], current[0]).enabled
        )
        confirmed = all(
            uuid in by_uuid
            and access_matches(by_uuid[uuid], spec, enabled=want_enabled)
            for uuid in uuids
        )
        return MutationResult(
            user_id=user_id,
            cloud_confirmed=confirmed,
            locks=refreshed,
            enabled=want_enabled,
        )

    async def _get_logs_locked(
        self,
        *,
        lock_uuid: str | None,
        user_id: int | None,
        page: int,
        limit: int,
        start: str | None,
        end: str | None,
        access_type: int | None,
    ) -> LogPage:
        if page < 1:
            raise InvalidInputError("page must be 1 or greater")
        if limit < 1 or limit > 100:
            raise InvalidInputError("limit must be between 1 and 100")
        query: dict[str, Any] = {"keyword": ""}
        body: dict[str, Any] = {
            "paginator": {"currentPage": page, "limit": limit},
            "query": query,
            "sort": [],
        }
        if lock_uuid:
            uuid = validate_lock_uuids([lock_uuid])[0]
            query["device_uuid"] = uuid
            body["device_uuid"] = uuid
        if user_id is not None:
            query["user_id"] = user_id
            body["user_id"] = user_id
        if access_type is not None:
            query["access_type"] = int(access_type)
        if start or end:
            # events/scroll uses query.dateRange. The logs date field was named
            # only as "a date range" in the bundle, so this key is inferred.
            query["dateRange"] = [start or "", end or ""]
        data = await self._request_locked("logs", body, authenticated=True, retry=True)
        entries: list[Activity] = []
        total = None
        if isinstance(data, dict):
            total = _as_int((data.get("paginator") or {}).get("totalItems"))
            for row in data.get("data") or []:
                if isinstance(row, dict):
                    activity = parse_activity(row, source="logs")
                    if activity is not None:
                        entries.append(activity)
        return LogPage(entries=entries, page=page, limit=limit, total_items=total)

    async def _collect_source_locked(
        self,
        seen: set[str],
        seeded: bool,
        max_pages: int,
        limit: int,
        *,
        kind: str,
    ) -> list[Activity]:
        found: list[Activity] = []
        scroll = ""
        for page in range(1, max_pages + 1):
            if kind == "logs":
                log_page = await self._get_logs_locked(
                    lock_uuid=None,
                    user_id=None,
                    page=page,
                    limit=limit,
                    start=None,
                    end=None,
                    access_type=None,
                )
                batch = log_page.entries
                next_scroll = ""
            else:
                next_scroll, batch = await self._scroll_events_locked(scroll)
            found.extend(batch)
            if not seeded or not batch:
                break
            if any(item.log_id in seen for item in batch):
                break
            if kind == "logs":
                if len(batch) < limit:
                    break
            else:
                if not next_scroll or next_scroll == scroll:
                    break
                scroll = next_scroll
        return found

    async def _scroll_events_locked(self, scroll_id: str) -> tuple[str, list[Activity]]:
        data = await self._request_locked(
            "events/scroll",
            {"scroll_id": scroll_id, "query": {"dateRange": [], "keyword": ""}},
            authenticated=True,
            retry=True,
        )
        if not isinstance(data, dict):
            return "", []
        entries: list[Activity] = []
        for row in data.get("data") or []:
            if isinstance(row, dict):
                activity = parse_activity(row, source="events")
                if activity is not None:
                    entries.append(activity)
        return str(data.get("scroll_id") or ""), entries


def current_for(
    by_uuid: Mapping[str, LockAccess], uuid: str, fallback: list[LockAccess]
) -> LockAccess:
    if uuid in by_uuid:
        return by_uuid[uuid]
    return fallback[0]
