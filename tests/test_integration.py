"""Setup, activity events, sensors, diagnostics, and logbook."""

from __future__ import annotations

import json
from copy import deepcopy

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ultraloq_cloud.const import (
    CONF_SCAN_INTERVAL,
    DOMAIN,
    EVENT_ACTIVITY,
)
from custom_components.ultraloq_cloud.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.ultraloq_cloud.logbook import async_describe_events
from tests.common import Cloud, assert_no_secrets, entry_data


def _listen(hass):
    events = []

    def _capture(event):
        events.append(event)

    hass.bus.async_listen(EVENT_ACTIVITY, _capture)
    return events


async def _setup(hass, cloud: Cloud, **data_updates):
    data = entry_data()
    data.update(data_updates)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        unique_id="f8ecac2f118793a9a2deb9d3dcd87426",
        title="owner@example.com",
        options={CONF_SCAN_INTERVAL: 120},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_seeds_history_and_creates_read_only_entities(hass) -> None:
    events = _listen(hass)
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        await hass.async_block_till_done()
        assert events == []
        lock_ids = hass.states.async_entity_ids("lock")
        assert lock_ids
        assert all(entity_id.endswith("_cloud_lock") for entity_id in lock_ids)
        uuid = cloud.lock_uuid()
        activity_states = [
            state
            for state in hass.states.async_all("sensor")
            if state.attributes.get("lock_uuid") == uuid
            or state.entity_id.endswith("last_activity")
        ]
        assert activity_states
        blob = json.dumps(
            [
                {"state": state.state, "attributes": dict(state.attributes)}
                for state in hass.states.async_all()
            ]
        )
        assert_no_secrets(blob)
        assert any(
            state.state == "2" or state.state == "high"
            for state in hass.states.async_all("sensor")
        )
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        assert_no_secrets(json.dumps(diagnostics))
        assert diagnostics["user_count"] == 2
        assert diagnostics["scan_interval"] == 120
        assert entry.runtime_data.coordinator.update_interval.total_seconds() == 120


async def test_new_log_row_fires_one_event_and_is_not_repeated(hass) -> None:
    events = _listen(hass)
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        await hass.async_block_till_done()
        assert events == []

        fresh = deepcopy(cloud.recorded["log_entries"])
        pin_row = next(row for row in fresh if row["access_type"] == 128)
        pin_row = deepcopy(pin_row)
        pin_row["id"] = "new-log-id"
        pin_row["eventtime"] = "2026-12-12T18:00:00+00:00"
        pin_row["device"] = dict(pin_row["device"])
        pin_row["device"]["uuid"] = cloud.lock_uuid()
        pin_row["device"]["name"] = "Front Door"
        cloud.routes["logs"] = {
            "code": 200,
            "data": {
                "paginator": {
                    "currentPage": 1,
                    "numberPages": 1,
                    "totalItems": 1,
                    "limit": 30,
                },
                "data": [pin_row],
            },
        }
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()
        assert len(events) == 1
        data = events[0].data
        assert data["action"] == "unlock"
        assert data["method"] == "pin"
        assert data["user_name"] == "Roman Carr"
        assert data["user_id"] == 50104
        assert data["lock_uuid"] == cloud.lock_uuid()
        assert data["log_id"] == "new-log-id"
        assert_no_secrets(json.dumps(data))

        state = hass.states.get(data["entity_id"]) if data.get("entity_id") else None
        if state is not None:
            assert state.state == "unlock"
            assert state.attributes["user_name"] == "Roman Carr"
            assert state.attributes["method"] == "pin"

        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()
        assert len(events) == 1

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(events) == 1


def test_logbook_message() -> None:
    described = {}

    def _register(domain, event_type, callback):
        described[event_type] = callback

    async_describe_events(None, _register)

    class Event:
        data = {
            "lock_name": "Front Door",
            "user_name": "Roman Carr",
            "action": "unlock",
            "method": "pin",
            "entity_id": "sensor.front_door_last_activity",
        }

    result = described[EVENT_ACTIVITY](Event())
    assert result["name"] == "Front Door"
    assert result["message"] == "Roman Carr unlocked via pin"
    assert result["entity_id"] == "sensor.front_door_last_activity"

    class Door:
        data = {"lock_name": "Back Door", "action": "door_olt", "method": "unknown"}

    assert "door alert" in described[EVENT_ACTIVITY](Door())["message"]
