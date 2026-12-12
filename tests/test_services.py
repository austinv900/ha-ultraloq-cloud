"""Service tests. Responses must not contain PINs or key cards."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ultraloq_cloud.const import DOMAIN
from tests.common import CARD, PIN, Cloud, assert_no_secrets, entry_data


async def _setup(hass, cloud: Cloud):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data(),
        unique_id="f8ecac2f118793a9a2deb9d3dcd87426",
        title="owner@example.com",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _ok_empty():
    return {"code": 200, "data": []}


async def test_list_users_and_locks_omit_secrets(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        access = deepcopy(cloud.recorded["user_device_page"]["response"])
        cloud.routes["user/device/page"] = access
        users = await hass.services.async_call(
            DOMAIN,
            "list_users",
            {"config_entry_id": entry.entry_id},
            blocking=True,
            return_response=True,
        )
        locks = await hass.services.async_call(
            DOMAIN,
            "list_locks",
            {"config_entry_id": entry.entry_id},
            blocking=True,
            return_response=True,
        )
    assert_no_secrets(json.dumps(users))
    assert_no_secrets(json.dumps(locks))
    assert users["users"][0]["username"] == "Anna Gravatt"
    assert users["users"][0]["locks"]
    assert "password" not in json.dumps(users)
    assert locks["locks"]


async def test_add_user_confirms_and_hides_pin(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        created = deepcopy(cloud.recorded["user_add"]["response"])
        created["data"]["password"] = 8702231
        cloud.routes["user/add"] = created
        cloud.routes["user/device/access/lock/add"] = _ok_empty()
        access_row = deepcopy(
            cloud.recorded["user_device_page"]["response"]["data"]["data"][0]
        )
        access_row["access"]["user_type"] = 0
        access_row["access"]["status"] = 1
        access_row["access"]["weeks"] = []
        access_row["lock"]["uuid"] = cloud.lock_uuid()
        cloud.routes["user/device/page"] = {
            "code": 200,
            "data": {
                "paginator": {"numberPages": 1, "totalItems": 1},
                "data": [access_row],
            },
        }
        result = await hass.services.async_call(
            DOMAIN,
            "add_user",
            {
                "config_entry_id": entry.entry_id,
                "name": "API Test User",
                "pin": PIN,
                "lock_uuids": [cloud.lock_uuid().lower()],
            },
            blocking=True,
            return_response=True,
        )
        add_body = next(body for path, body in cloud.calls if path == "user/add")
        grant_body = next(
            body for path, body in cloud.calls if path == "user/device/access/lock/add"
        )
    assert add_body["password"] == PIN
    assert grant_body["device_uuid"] == [cloud.lock_uuid()]
    assert grant_body["user_id"] == 77220
    assert result["user_id"] == 77220
    assert result["cloud_confirmed"] is True
    assert "note" in result
    assert_no_secrets(json.dumps(result))


async def test_add_user_rejects_a_bad_pin_before_the_request(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        before = len(cloud.calls)
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                "add_user",
                {"config_entry_id": entry.entry_id, "name": "Nope", "pin": "12"},
                blocking=True,
                return_response=True,
            )
        assert not any(path == "user/add" for path, _ in cloud.calls[before:])


async def test_update_user_sends_existing_pin_without_returning_it(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        page = cloud.routes["user/page"]
        page["data"]["data"][0]["username"] = "Anna Edited"
        cloud.routes["user/update"] = _ok_empty()
        result = await hass.services.async_call(
            DOMAIN,
            "update_user",
            {
                "config_entry_id": entry.entry_id,
                "user_id": cloud.user_id(),
                "name": "Anna Edited",
            },
            blocking=True,
            return_response=True,
        )
        body = next(
            body for path, body in reversed(cloud.calls) if path == "user/update"
        )
    assert body["password"] == PIN
    assert body["cardid"] == CARD
    assert body["username"] == "Anna Edited"
    assert result["cloud_confirmed"] is True
    assert "pin_updated" not in result
    assert_no_secrets(json.dumps(result))


async def test_disable_delete_grant_and_logs(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        disabled = deepcopy(cloud.routes["user/page"])
        disabled["data"]["data"][0]["status"] = 0
        cloud.routes["user/update/status"] = _ok_empty()

        def after_disable(url, kwargs):
            cloud.routes["user/page"] = disabled
            return _ok_empty()

        cloud.routes["user/update/status"] = after_disable
        disabled_result = await hass.services.async_call(
            DOMAIN,
            "set_user_enabled",
            {
                "config_entry_id": entry.entry_id,
                "user_id": cloud.user_id(),
                "enabled": False,
            },
            blocking=True,
            return_response=True,
        )
        assert disabled_result["cloud_confirmed"] is True
        assert "warning" in disabled_result
        assert_no_secrets(json.dumps(disabled_result))

        empty_users = {
            "code": 200,
            "data": {"paginator": {"numberPages": 1, "totalItems": 0}, "data": []},
        }
        cloud.routes["user/delete"] = _ok_empty()

        def after_delete(url, kwargs):
            cloud.routes["user/page"] = empty_users
            return _ok_empty()

        cloud.routes["user/delete"] = after_delete
        deleted = await hass.services.async_call(
            DOMAIN,
            "delete_user",
            {"config_entry_id": entry.entry_id, "user_id": cloud.user_id()},
            blocking=True,
            return_response=True,
        )
        assert deleted["deleted"] is True
        assert deleted["cloud_confirmed"] is True

        cloud.routes["user/page"] = deepcopy(cloud.recorded["user_page"]["response"])
        # The user has to exist for a grant that only re-reads access, not the user row.
        cloud.routes["user/device/access/lock/add"] = _ok_empty()
        cloud.routes["user/device/page"] = {
            "code": 200,
            "data": {"paginator": {"numberPages": 1}, "data": []},
        }
        granted = await hass.services.async_call(
            DOMAIN,
            "grant_lock_access",
            {
                "config_entry_id": entry.entry_id,
                "user_id": cloud.user_id(),
                "lock_uuids": [cloud.lock_uuid()],
                "user_type": "temporary",
                "start_date": "2026-12-12",
                "end_date": "2026-12-20",
                "weeks": ["1", "2", "3", "4", "5"],
            },
            blocking=True,
            return_response=True,
        )
        assert granted["cloud_confirmed"] is False
        grant_body = next(
            body
            for path, body in reversed(cloud.calls)
            if path == "user/device/access/lock/add"
        )
        assert grant_body["user_type"] == 2
        assert grant_body["weeks"] == [1, 2, 3, 4, 5]
        assert grant_body["is_remote"] == 0
        assert_no_secrets(json.dumps(granted))

        logs = await hass.services.async_call(
            DOMAIN,
            "get_logs",
            {
                "config_entry_id": entry.entry_id,
                "lock_uuid": cloud.lock_uuid(),
                "page": 1,
                "limit": 10,
                "start": "2026-12-01T00:00:00Z",
                "end": "2026-12-12T00:00:00Z",
            },
            blocking=True,
            return_response=True,
        )
        assert logs["entries"]
        assert_no_secrets(json.dumps(logs))
        log_body = next(body for path, body in reversed(cloud.calls) if path == "logs")
        assert log_body["query"]["dateRange"][0] == "2026-12-01T00:00:00Z"
        assert log_body["device_uuid"] == cloud.lock_uuid()
