"""Matter changed_by overlay from a matching cloud activity row."""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ultraloq_cloud.api import Activity
from custom_components.ultraloq_cloud.changed_by import async_overlay_changed_by
from custom_components.ultraloq_cloud.const import CONF_MATTER_CHANGED_BY, DOMAIN
from tests.common import Cloud
from tests.test_device_link import (
    FRONT_SERIAL,
    FRONT_UUID,
    SHED_UUID,
    _matter_lock,
    _setup,
)


def _activity(
    *,
    action: str = "unlock",
    timestamp: str,
    lock_uuid: str = FRONT_UUID,
    user_name: str | None = "Roman Carr",
    method: str = "pin",
) -> Activity:
    return Activity(
        log_id="row",
        lock_uuid=lock_uuid,
        lock_name="Front Door",
        user_id=50104,
        user_name=user_name,
        action=action,
        method=method,
        timestamp=timestamp,
        topic=f"lock/{action}",
        access_type=128,
        source="log",
    )


async def test_matching_unlock_sets_changed_by_and_keeps_the_state(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    _device, lock = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    events = []
    hass.bus.async_listen("ultraloq_cloud_activity", lambda event: events.append(event))
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        hass.states.async_set(
            lock.entity_id,
            "unlocked",
            {"changed_by": "Manual", "keep": "yes"},
        )
        changed = hass.states.get(lock.entity_id).last_changed
        fresh = deepcopy(cloud.routes["logs"])
        fresh["data"]["data"][0]["id"] = "new-log"
        fresh["data"]["data"][0]["eventtime"] = changed.isoformat()
        cloud.routes["logs"] = fresh
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()
    state = hass.states.get(lock.entity_id)
    assert state.state == "unlocked"
    assert state.attributes["changed_by"] == "Roman Carr (pin)"
    assert state.attributes["keep"] == "yes"
    user_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{FRONT_UUID}_last_user"
    )
    assert hass.states.get(user_id).state == "Roman Carr"
    assert events[-1].data["user_name"] == "Roman Carr"
    assert events[-1].data["method"] == "pin"


async def test_overlay_skips_a_mismatch_a_stale_row_and_a_disabled_option(
    hass,
) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    _device, lock = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        hass.states.async_set(
            lock.entity_id, "locked", {"changed_by": "Manual", "keep": "yes"}
        )
        stamp = hass.states.get(lock.entity_id).last_changed.isoformat()
        assert (
            async_overlay_changed_by(
                hass, entry, _activity(action="unlock", timestamp=stamp)
            )
            is False
        )
        assert hass.states.get(lock.entity_id).attributes["changed_by"] == "Manual"

        hass.states.async_set(
            lock.entity_id, "unlocked", {"changed_by": "Keypad", "keep": "yes"}
        )
        changed = hass.states.get(lock.entity_id).last_changed
        stale = (changed - timedelta(minutes=6)).isoformat()
        assert (
            async_overlay_changed_by(
                hass, entry, _activity(action="unlock", timestamp=stale)
            )
            is False
        )
        assert hass.states.get(lock.entity_id).attributes["changed_by"] == "Keypad"

        assert (
            async_overlay_changed_by(
                hass,
                entry,
                _activity(action="door_olt", timestamp=changed.isoformat()),
            )
            is False
        )
        assert (
            async_overlay_changed_by(
                hass,
                entry,
                _activity(
                    action="unlock", timestamp=changed.isoformat(), lock_uuid=SHED_UUID
                ),
            )
            is False
        )

        class _Disabled:
            options = {CONF_MATTER_CHANGED_BY: False}
            runtime_data = entry.runtime_data

        assert (
            async_overlay_changed_by(
                hass,
                _Disabled(),
                _activity(action="unlock", timestamp=changed.isoformat()),
            )
            is False
        )
        state = hass.states.get(lock.entity_id)
        assert state.state == "unlocked"
        assert state.attributes["changed_by"] == "Keypad"
        assert state.attributes["keep"] == "yes"
