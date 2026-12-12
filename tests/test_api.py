"""Client, models, and redaction tests against the scrubbed capture."""

from __future__ import annotations

import json
import logging
import time

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.ultraloq_cloud.api import (
    AccessSpec,
    InvalidInputError,
    LockAccess,
    UltraloqAuthError,
    UltraloqClient,
    UltraloqConnectionError,
    UltraloqTwoFactorError,
    access_matches,
    decode_action,
    decode_method,
    grant_spec_from_mapping,
    jwt_expiry,
    parse_activity,
    parse_lock_access,
    parse_lock_item,
    parse_public_user,
    validate_pin,
)
from custom_components.ultraloq_cloud.const import USER_TYPE_NORMAL, USER_TYPE_TEMPORARY
from custom_components.ultraloq_cloud.redact import redact, redact_text
from tests.common import (
    API,
    CARD,
    PASSWORD,
    PIN,
    assert_no_secrets,
    load_recorded,
    login_payload,
    make_jwt,
)


def test_recorded_logs_decode_without_secrets() -> None:
    recorded = load_recorded()
    seen = set()
    for raw in recorded["log_entries"]:
        activity = parse_activity(raw, source="logs")
        assert activity is not None
        seen.add((activity.action, activity.method, activity.user_name))
        blob = json.dumps(activity.as_dict())
        assert "password" not in blob
        assert PIN not in blob
    assert ("unlock", "pin", "Roman Carr") in seen
    assert ("unlock", "fingerprint", "Austin Vandersluis") in seen
    assert ("unlock", "card", "Anna Gravatt") in seen
    assert ("lock", "manual", None) in seen or ("lock", "manual", "") in seen


def test_recorded_events_and_devices() -> None:
    recorded = load_recorded()
    topics = set()
    for raw in recorded["event_entries"]:
        activity = parse_activity(raw, source="events")
        assert activity is not None
        topics.add(activity.action)
        assert activity.user_name is None
    assert topics == {"disconnect", "door_olt"}

    lock = parse_lock_item(recorded["device_page"]["response"]["data"]["data"][0])
    assert lock.uuid
    assert lock.address_name
    dumped = json.dumps(lock.as_dict())
    assert "lat" not in dumped
    assert "507 Carter" not in dumped

    access = parse_lock_access(
        recorded["user_device_page"]["response"]["data"]["data"][0]
    )
    assert access.user_type == USER_TYPE_TEMPORARY
    assert access.weeks == [0, 1, 2, 3, 4, 5, 6]
    assert access.enabled is True


def test_public_user_drops_pin_and_card() -> None:
    recorded = load_recorded()
    raw = dict(recorded["user_page"]["response"]["data"]["data"][0])
    raw["password"] = PIN
    raw["cardid"] = CARD
    user = parse_public_user(raw)
    blob = json.dumps(user.as_dict())
    assert_no_secrets(blob)
    assert user.username == "Anna Gravatt"
    assert user.tags == ["Staff"]
    assert "password" not in user.as_dict()
    assert "cardid" not in user.as_dict()


def test_pin_validation_matches_the_ui_rule() -> None:
    assert validate_pin("135790") == "135790"
    assert validate_pin(" 0123 ") == "0123"
    for bad in ("123", "123456789", "12ab", ""):
        try:
            validate_pin(bad)
        except InvalidInputError as err:
            assert "4 to 8" in str(err)
            if bad:
                assert bad not in str(err)
        else:
            raise AssertionError(bad)


def test_normal_access_confirmation_ignores_placeholder_weeks() -> None:
    """Normal users are stored with empty weeks even if the request sent all week."""
    current = LockAccess(
        uuid="0C:7F:ED:10:A8:C1",
        name="Shed Door",
        model="Latch5-F6",
        online=False,
        user_type=USER_TYPE_NORMAL,
        enabled=True,
        is_app=False,
        is_remote=False,
        is_notification=False,
        start_date="1970-01-01T00:00:00+00:00",
        end_date="1970-01-01T00:00:00+00:00",
        start_time="1970-01-01T00:00:00+00:00",
        end_time="1970-01-01T00:00:00+00:00",
        weeks=[],
        times=0,
        fingerprints=0,
    )
    spec = AccessSpec(user_type=USER_TYPE_NORMAL, weeks=[0, 1, 2, 3, 4, 5, 6])
    assert access_matches(current, spec, enabled=True) is True
    assert access_matches(current, spec, enabled=False) is False


def test_grant_body_matches_captured_access_request() -> None:
    recorded = load_recorded()
    captured = recorded["access_add"]["request"]
    spec = grant_spec_from_mapping(
        {
            "user_type": "temporary",
            "start_date": "2026-12-12",
            "end_date": "2026-12-12",
            "weeks": captured["weeks"],
            "times": captured["times"],
        }
    )
    body = spec.to_api()
    body["device_uuid"] = captured["device_uuid"]
    body["user_id"] = captured["user_id"]
    assert set(body) == set(captured)
    assert body["start_date"] == "2026-12-12T00:00:00Z"
    assert body["end_time"] == "1970-01-01T23:59:59Z"
    assert body["is_remote"] == 0


def test_decode_table() -> None:
    assert decode_action("lock/unlock") == "unlock"
    assert decode_action("lock/manual_lock") == "lock"
    assert decode_action("lock/auto_lock") == "lock"
    assert decode_action("lock/disconnect") == "disconnect"
    assert decode_action("door/olt") == "door_olt"
    assert decode_method(128) == "pin"
    assert decode_method(130) == "card"
    assert decode_method(136) == "api"
    assert decode_method(138) == "homekit"
    assert decode_method(139) == "homekit"
    assert decode_method(0) == "unknown"
    assert decode_method(None) == "unknown"


def test_redact_text_and_mappings() -> None:
    token = make_jwt(1_800_000_000)
    raw = (
        f"{{'pin': '{PIN}', 'password': '{PASSWORD}', "
        f"'token': '{token}', 'cardid': '{CARD}'}}"
    )
    cleaned = redact_text(raw)
    assert_no_secrets(cleaned)
    assert "pin" in cleaned
    nested = redact({"user": {"password": PIN, "id": 71954}, "note": token})
    assert nested["user"]["password"] == "<redacted>"
    assert nested["user"]["id"] == 71954
    assert token not in json.dumps(nested)


def test_jwt_expiry_reads_claim_without_a_signature_check() -> None:
    exp = 1_800_000_000
    assert jwt_expiry(make_jwt(exp)) == exp
    assert jwt_expiry("not-a-jwt") is None


async def test_login_with_two_factor_off(hass, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    exp = int(time.time()) + 604800
    token = make_jwt(exp)
    session = async_get_clientsession(hass)
    from tests.common import Cloud

    with Cloud() as cloud:
        cloud.routes["login"] = login_payload(token)
        client = UltraloqClient(session, "owner@example.com", PASSWORD, min_interval=0)
        result = await client.async_login()
    assert result.two_factor == 0
    assert result.user_uuid
    assert result.token == token
    assert PASSWORD not in repr(client)
    assert PASSWORD not in caplog.text
    assert token not in caplog.text
    sent = cloud.calls[0][1]
    assert sent["password"] == PASSWORD
    assert "X-Token" not in sent


async def test_login_rejects_enabled_two_factor(hass) -> None:
    recorded = load_recorded()
    session = async_get_clientsession(hass)
    from tests.common import Cloud

    with Cloud(recorded) as cloud:
        cloud.routes["login"] = recorded["login_2fa_on"]["response"]
        client = UltraloqClient(session, "owner@example.com", PASSWORD, min_interval=0)
        try:
            await client.async_login()
        except UltraloqTwoFactorError as err:
            assert "2FA" in str(err)
            assert PASSWORD not in str(err)
        else:
            raise AssertionError("2FA login should fail")


async def test_token_error_logs_in_again_once(hass) -> None:
    exp = int(time.time()) + 604800
    token = make_jwt(exp)
    session = async_get_clientsession(hass)
    from tests.common import Cloud

    calls = {"page": 0}

    def user_page(url, kwargs):
        calls["page"] += 1
        if calls["page"] == 1:
            return {"code": 20011, "data": []}
        recorded = load_recorded()
        return recorded["user_page"]["response"]

    with Cloud() as cloud:
        cloud.routes["login"] = login_payload(token)
        cloud.routes["user/page"] = user_page
        client = UltraloqClient(
            session,
            "owner@example.com",
            PASSWORD,
            token="stale-token",
            token_exp=exp,
            min_interval=0,
        )
        users = await client.async_list_user_summaries()
    assert users
    assert calls["page"] == 2
    assert client.token == token
    assert [path for path, _ in cloud.calls].count("login") == 1


async def test_proactive_relogin_before_expiry(hass) -> None:
    session = async_get_clientsession(hass)
    from tests.common import Cloud

    soon = int(time.time()) + 60
    later = int(time.time()) + 604800
    with Cloud() as cloud:
        cloud.routes["login"] = login_payload(make_jwt(later))
        client = UltraloqClient(
            session,
            "owner@example.com",
            PASSWORD,
            token=make_jwt(soon),
            token_exp=soon,
            min_interval=0,
        )
        await client.async_list_locks()
    assert [path for path, _ in cloud.calls][0] == "login"


async def test_bad_password_and_connection_error(hass) -> None:
    session = async_get_clientsession(hass)
    from tests.common import Cloud

    with Cloud() as cloud:
        cloud.routes["login"] = {"code": 21013, "data": [], "description": ""}
        client = UltraloqClient(session, "owner@example.com", PASSWORD, min_interval=0)
        try:
            await client.async_login()
        except UltraloqAuthError as err:
            assert err.code == 21013
            assert PASSWORD not in str(err)
        else:
            raise AssertionError("expected auth error")

    def boom(url, kwargs):
        raise __import__("aiohttp").ClientConnectionError("down")

    with Cloud() as cloud:
        cloud.routes["login"] = boom
        client = UltraloqClient(session, "owner@example.com", PASSWORD, min_interval=0)
        try:
            await client.async_login()
        except UltraloqConnectionError as err:
            assert PASSWORD not in str(err)
        else:
            raise AssertionError("expected connection error")


async def test_rate_limiter_spaces_calls() -> None:
    class Clock:
        def __init__(self) -> None:
            self.now = 0.0

        def __call__(self) -> float:
            return self.now

    clock = Clock()

    async def sleeper(delay: float) -> None:
        clock.now += delay

    client = UltraloqClient(
        session=None,  # type: ignore[arg-type]
        email="owner@example.com",
        password=PASSWORD,
        min_interval=0.5,
        clock=clock,
        sleeper=sleeper,
    )
    await client._pace()  # noqa: SLF001
    await client._pace()  # noqa: SLF001
    await client._pace()  # noqa: SLF001
    assert clock.now == 1.0


def test_login_url_constant() -> None:
    assert API.endswith("/api/")
