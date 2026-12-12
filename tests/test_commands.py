"""Cloud lock, unlock, and work-mode commands."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ultraloq_cloud.const import (
    CONF_CREATE_CLOUD_LOCKS,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    EVENT_ACTIVITY,
)
from tests.common import Cloud, entry_data
from tests.test_device_link import (
    FRONT_SERIAL,
    FRONT_UUID,
    SHED_SERIAL,
    SHED_UUID,
    _logs,
    _matter_lock,
    _page,
)

STATUS = "device/status/get"


def _status(uuid: str, *, is_locked: int, work_mode: int = 0) -> dict:
    return {
        "code": 200,
        "data": {
            uuid: {
                "is_locked": is_locked,
                "battery": 3,
                "work_mode": work_mode,
                "door_sensor": 1,
            }
        },
    }


async def _setup(hass, cloud: Cloud, *, options=None, locked: int = 2, modes=None):
    page = _page(
        [
            {"uuid": FRONT_UUID, "name": "Front Door", "serial": FRONT_SERIAL},
            {"uuid": SHED_UUID, "name": "Shed Door", "serial": SHED_SERIAL},
        ]
    )
    for row in page["data"]["data"]:
        row["lock"]["status"]["is_locked"] = locked
        if modes is not None and row["lock"]["uuid"] == SHED_UUID:
            row["lock"]["allow_workmodel"] = modes
    cloud.routes["device/page"] = page
    cloud.routes["logs"] = _logs(SHED_UUID)
    cloud.routes["device/lock/command/lock"] = {"code": 200, "data": []}
    cloud.routes["device/lock/command/unlock"] = {"code": 200, "data": []}
    cloud.routes["device/lock/command/worktype"] = {"code": 200, "data": []}
    cloud.routes[STATUS] = _status(SHED_UUID, is_locked=locked)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data(),
        unique_id="account",
        title="owner@example.com",
        options=options or {CONF_SCAN_INTERVAL: 60},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.commands.confirm_delay = 0
    entry.runtime_data.commands.confirm_attempts = 1
    return entry


def _entity(hass, domain: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id
    return entity_id


async def test_unlinked_lock_gets_a_cloud_lock_and_work_mode(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    _matter_lock(hass, matter, serial=FRONT_SERIAL, object_id="front_door")
    with Cloud() as cloud:
        await _setup(hass, cloud)
    assert _entity(hass, "lock", f"{SHED_UUID}_cloud_lock")
    assert (
        er.async_get(hass).async_get_entity_id(
            "lock", DOMAIN, f"{FRONT_UUID}_cloud_lock"
        )
        is None
    )
    assert _entity(hass, "select", f"{SHED_UUID}_cloud_work_mode")
    assert _entity(hass, "select", f"{FRONT_UUID}_cloud_work_mode")
    shed_lock = er.async_get(hass).async_get(
        _entity(hass, "lock", f"{SHED_UUID}_cloud_lock")
    )
    identifiers = dr.async_get(hass).async_get(shed_lock.device_id).identifiers
    assert (DOMAIN, SHED_UUID) in identifiers


async def test_option_adds_a_cloud_lock_on_the_matter_device(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    device, _lock = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    with Cloud() as cloud:
        await _setup(
            hass, cloud, options={CONF_SCAN_INTERVAL: 60, CONF_CREATE_CLOUD_LOCKS: True}
        )
    entity_id = _entity(hass, "lock", f"{FRONT_UUID}_cloud_lock")
    assert er.async_get(hass).async_get(entity_id).device_id == device.id


async def test_unlock_confirms_from_status_and_emits_an_api_event(hass) -> None:
    events = []
    hass.bus.async_listen(EVENT_ACTIVITY, lambda event: events.append(event))
    with Cloud() as cloud:
        entry = await _setup(hass, cloud, locked=2)
        cloud.routes[STATUS] = _status(SHED_UUID, is_locked=1)
        result = await hass.services.async_call(
            DOMAIN,
            "unlock",
            {"config_entry_id": entry.entry_id, "device_uuid": SHED_UUID},
            blocking=True,
            return_response=True,
        )
    assert result["accepted"] is True
    assert result["confirmed"] is True
    assert result["final_state"]["state"] == "unlocked"
    body = next(
        body for path, body in cloud.calls if path == "device/lock/command/unlock"
    )
    assert body == {"device_uuid": [SHED_UUID]}
    assert (
        hass.states.get(_entity(hass, "lock", f"{SHED_UUID}_cloud_lock")).state
        == "unlocked"
    )
    assert len(events) == 1
    assert events[0].data["method"] == "api"
    assert events[0].data["action"] == "unlock"
    assert events[0].data["access_type"] == 136


async def test_pending_lock_state_and_debounce(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud, locked=1)
        cloud.routes[STATUS] = _status(SHED_UUID, is_locked=1)
        first = await hass.services.async_call(
            DOMAIN,
            "lock",
            {"config_entry_id": entry.entry_id, "device_uuid": SHED_UUID},
            blocking=True,
            return_response=True,
        )
        second = await hass.services.async_call(
            DOMAIN,
            "lock",
            {"config_entry_id": entry.entry_id, "device_uuid": SHED_UUID},
            blocking=True,
            return_response=True,
        )
        forced = await hass.services.async_call(
            DOMAIN,
            "lock",
            {
                "config_entry_id": entry.entry_id,
                "device_uuid": SHED_UUID,
                "force": True,
            },
            blocking=True,
            return_response=True,
        )
    assert first["accepted"] is True
    assert first["confirmed"] is False
    assert second["accepted"] is False
    assert second["debounced"] is True
    assert forced["accepted"] is True
    assert forced["confirmed"] is False
    commands = [
        body for path, body in cloud.calls if path == "device/lock/command/lock"
    ]
    assert commands == [{"device_uuid": [SHED_UUID]}, {"device_uuid": [SHED_UUID]}]
    assert (
        hass.states.get(_entity(hass, "lock", f"{SHED_UUID}_cloud_lock")).state
        == "locking"
    )


async def test_work_mode_payload_and_rejection(hass) -> None:
    with Cloud() as cloud:
        entry = await _setup(hass, cloud, modes=[0, 2])
        cloud.routes[STATUS] = _status(SHED_UUID, is_locked=2, work_mode=2)
        result = await hass.services.async_call(
            DOMAIN,
            "set_work_mode",
            {
                "config_entry_id": entry.entry_id,
                "entity_id": _entity(hass, "select", f"{SHED_UUID}_cloud_work_mode"),
                "mode": "lockout",
            },
            blocking=True,
            return_response=True,
        )
        assert result["confirmed"] is True
        assert result["final_state"]["work_mode"] == "lockout"
        body = next(
            body for path, body in cloud.calls if path == "device/lock/command/worktype"
        )
        assert body == {"device_uuid": [SHED_UUID], "type": 2}
        assert (
            hass.states.get(
                _entity(hass, "select", f"{SHED_UUID}_cloud_work_mode")
            ).state
            == "Lockout"
        )
        assert (
            "Passage"
            not in hass.states.get(
                _entity(hass, "select", f"{SHED_UUID}_cloud_work_mode")
            ).attributes["options"]
        )
        cloud.routes["device/lock/command/worktype"] = {"code": 10002, "data": []}
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                "set_work_mode",
                {
                    "config_entry_id": entry.entry_id,
                    "device_uuid": SHED_UUID,
                    "mode": "passage",
                },
                blocking=True,
                return_response=True,
            )
        cloud.routes["device/lock/command/worktype"] = {"code": 20002, "data": []}
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                DOMAIN,
                "set_work_mode",
                {
                    "config_entry_id": entry.entry_id,
                    "device_id": er.async_get(hass)
                    .async_get(_entity(hass, "select", f"{SHED_UUID}_cloud_work_mode"))
                    .device_id,
                    "mode": "normal",
                    "force": True,
                },
                blocking=True,
                return_response=True,
            )
