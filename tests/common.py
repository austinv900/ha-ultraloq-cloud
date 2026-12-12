"""Shared fixtures and HTTP doubles built from the scrubbed capture."""

from __future__ import annotations

import base64
import json
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import aiohttp

from custom_components.ultraloq_cloud.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_TOKEN_EXP,
)

API = "https://air.ultraloq.com/api/"
FIXTURES = Path(__file__).parent / "fixtures" / "recorded.json"
ACCOUNT_UUID = "f8ecac2f118793a9a2deb9d3dcd87426"
EMAIL = "owner@example.com"
PASSWORD = "S3cret-Password"
PIN = "135790"
CARD = "99887766"


def load_recorded() -> dict[str, Any]:
    return json.loads(FIXTURES.read_text())


def make_jwt(exp: int, *, user_uuid: str = ACCOUNT_UUID) -> str:
    """Build an unsigned JWT whose exp claim the client can read."""

    def _b64(payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    header = _b64({"typ": "JWT", "alg": "HS256"})
    body = _b64(
        {
            "iss": "cloud.u-tec.com",
            "user_uuid": user_uuid,
            "iat": exp - 604800,
            "exp": exp,
        }
    )
    return f"{header}.{body}.test-signature"


def login_payload(
    token: str, *, two_factor: int = 0, expires: int = 604790
) -> dict[str, Any]:
    """Login body for an account with 2FA off, shaped like the captured 2FA response."""
    return {
        "code": 200,
        "data": {
            "client_id": "air-test",
            "token": token,
            "expires": expires,
            "next": 1,
            "user": {
                "uuid": ACCOUNT_UUID,
                "email": EMAIL,
                "first_name": "Ada",
                "last_name": "Lock",
                "2fa": two_factor,
            },
        },
    }


def entry_data(*, expires_in: int = 7 * 86400) -> dict[str, Any]:
    exp = int(time.time()) + expires_in
    return {
        CONF_EMAIL: EMAIL,
        CONF_PASSWORD: PASSWORD,
        CONF_TOKEN: make_jwt(exp),
        CONF_TOKEN_EXP: exp,
    }


def _page(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "code": 200,
        "data": {
            "paginator": {
                "currentPage": 1,
                "numberPages": 1,
                "lastPage": 1,
                "totalItems": len(rows),
                "limit": 30,
            },
            "data": rows,
        },
    }


def device_payload(recorded: dict[str, Any]) -> dict[str, Any]:
    body = deepcopy(recorded["device_page"]["response"])
    rows = body["data"]["data"]
    body["data"]["paginator"]["totalItems"] = len(rows)
    body["data"]["paginator"]["numberPages"] = 1
    return body


def user_payload(
    recorded: dict[str, Any], *, password: str = PIN, cardid: str = CARD
) -> dict[str, Any]:
    """User page with a known fake PIN so tests can prove it is stripped."""
    body = deepcopy(recorded["user_page"]["response"])
    for row in body["data"]["data"]:
        row["password"] = password
        row["cardid"] = cardid
    body["data"]["paginator"]["totalItems"] = len(body["data"]["data"])
    body["data"]["paginator"]["numberPages"] = 1
    return body


def logs_payload(entries: list[dict[str, Any]]) -> dict[str, Any]:
    return _page(entries)


def events_payload(entries: list[dict[str, Any]]) -> dict[str, Any]:
    return {"code": 200, "data": {"scroll_id": "scroll-test", "data": entries}}


class _Response:
    """Minimal stand-in for an aiohttp response body."""

    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        self.status = status
        self._text = json.dumps(payload)

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class Cloud:
    """In-process ULTRALOQ HTTP routes. Payloads can be replaced between calls."""

    def __init__(self, recorded: dict[str, Any] | None = None) -> None:
        self.recorded = recorded or load_recorded()
        self.routes: dict[str, Any] = {
            "device/page": device_payload(self.recorded),
            "user/page": user_payload(self.recorded),
            "logs": logs_payload(self.recorded["log_entries"][:1]),
            "events/scroll": events_payload(self.recorded["event_entries"][:1]),
        }
        self.calls: list[tuple[str, Any]] = []
        self._original = None

    def __enter__(self) -> Cloud:
        self._original = aiohttp.ClientSession.post

        def post(session, url, *, json=None, headers=None, timeout=None, **kwargs):
            path = str(url).split("/api/", 1)[-1]
            self.calls.append((path, json))
            payload = self.routes.get(path)
            if callable(payload):
                payload = payload(url, {"json": json, "headers": headers})
            if payload is None:
                payload = {"code": 10002, "data": []}
            status = 200
            if isinstance(payload, tuple):
                status, payload = payload
            return _Response(status, payload)

        aiohttp.ClientSession.post = post  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc: object) -> None:
        if self._original is not None:
            aiohttp.ClientSession.post = self._original  # type: ignore[method-assign]

    def lock_uuid(self) -> str:
        return self.recorded["device_page"]["response"]["data"]["data"][0]["lock"][
            "uuid"
        ]

    def user_id(self) -> int:
        return int(self.recorded["user_page"]["response"]["data"]["data"][0]["id"])


def assert_no_secrets(blob: str) -> None:
    assert PIN not in blob
    assert CARD not in blob
    assert PASSWORD not in blob
    assert "eyJ" not in blob
