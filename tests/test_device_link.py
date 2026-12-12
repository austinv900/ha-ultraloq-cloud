"""Matter device linking, migration, and activity attribution."""

from __future__ import annotations

from copy import deepcopy

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ultraloq_cloud.api import LockInfo
from custom_components.ultraloq_cloud.const import (
    CONF_AUTO_LINK,
    CONF_LOCK_OVERRIDES,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    EVENT_ACTIVITY,
)
from custom_components.ultraloq_cloud.device_link import LockLinker
from custom_components.ultraloq_cloud.logbook import async_describe_events
from tests.common import PIN, Cloud, entry_data

FRONT_UUID = "0C:7F:ED:15:AA:71"
FRONT_SERIAL = "8030308826410045"
SHED_UUID = "0C:7F:ED:10:A8:C1"
SHED_SERIAL = "8030307925290333"


def _lock(uuid: str, name: str, serial: str) -> LockInfo:
    return LockInfo(
        uuid=uuid,
        name=name,
        model="Bolt-Pro",
        serial_number=serial,
        firmware="01.56.0071",
        online=True,
        battery=3,
        is_locked=2,
        work_mode=0,
        door_sensor=1,
        address_name="Home",
        room_name="Hall",
        user_total=1,
        user_max=50,
        timezone_id=6,
    )


def _page(locks: list[dict[str, str]]) -> dict:
    return {
        "code": 200,
        "data": {
            "paginator": {"numberPages": 1, "totalItems": len(locks), "currentPage": 1},
            "data": [
                {
                    "address": {"name": "Home"},
                    "room": {"name": "Hall"},
                    "lock": {
                        "uuid": lock["uuid"],
                        "name": lock["name"],
                        "model": "Bolt-Pro",
                        "serialnumber": lock["serial"],
                        "version": "01.56.0071",
                        "online": 1,
                        "status": {
                            "is_locked": 2,
                            "battery": 3,
                            "work_mode": 0,
                            "door_sensor": 1,
                            "version": "01.56.0071",
                        },
                        "users": {"max": 50, "total": 1},
                    },
                }
                for lock in locks
            ],
        },
    }


def _logs(lock_uuid: str, log_id: str = "seed-log") -> dict:
    return {
        "code": 200,
        "data": {
            "paginator": {"numberPages": 1, "totalItems": 1, "currentPage": 1},
            "data": [
                {
                    "id": log_id,
                    "topic": "lock/unlock",
                    "access_type": 128,
                    "eventtime": "2026-12-12T18:00:00+00:00",
                    "device": {
                        "uuid": lock_uuid,
                        "name": "Front Door",
                        "model": "Bolt-Pro",
                    },
                    "lockuser": {
                        "id": 50104,
                        "username": "Roman Carr",
                        "email": "",
                        "uuid": "",
                    },
                }
            ],
        },
    }


def _matter_lock(hass, entry, *, serial: str, object_id: str, identifiers=None):
    device_reg = dr.async_get(hass)
    entity_reg = er.async_get(hass)
    device = device_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=identifiers or {("matter", f"serial_{serial}")},
        manufacturer="Xthings Industry LLC",
        name=object_id,
        serial_number=serial,
    )
    lock = entity_reg.async_get_or_create(
        "lock",
        "matter",
        f"matter-lock-{serial}",
        suggested_object_id=object_id,
        config_entry=entry,
        device_id=device.id,
    )
    return device, lock


async def _setup(hass, cloud: Cloud, *, options=None, prepare=True):
    if prepare:
        cloud.routes["device/page"] = _page(
            [
                {"uuid": FRONT_UUID, "name": "Front Door", "serial": FRONT_SERIAL},
                {"uuid": SHED_UUID, "name": "Shed Door", "serial": SHED_SERIAL},
            ]
        )
        cloud.routes["logs"] = _logs(FRONT_UUID)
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
    return entry


async def test_serial_match_uses_only_the_matter_identifier(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    device, lock = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    linker = LockLinker(hass, entry)
    lock_info = _lock(FRONT_UUID, "Front Door", FRONT_SERIAL)
    linker.rebuild({lock_info.uuid: lock_info})
    info = linker.device_info(lock_info)
    assert info["identifiers"] == {("matter", f"serial_{FRONT_SERIAL}")}
    assert "name" not in info
    assert "manufacturer" not in info
    assert "model" not in info
    assert linker.lock_entity_id(FRONT_UUID) == lock.entity_id
    assert device.manufacturer == "Xthings Industry LLC"


async def test_fallback_matches_serial_number_on_a_lock_device(hass) -> None:
    other = MockConfigEntry(domain="other_lock")
    other.add_to_hass(hass)
    device, lock = _matter_lock(
        hass,
        other,
        serial=FRONT_SERIAL,
        object_id="front_door",
        identifiers={("other_lock", "node-1")},
    )
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    linker = LockLinker(hass, entry)
    lock_info = _lock(FRONT_UUID, "Front Door", FRONT_SERIAL)
    linker.rebuild({lock_info.uuid: lock_info})
    assert linker.is_linked(FRONT_UUID)
    assert linker.device_info(lock_info)["identifiers"] == {("other_lock", "node-1")}
    assert linker.lock_entity_id(FRONT_UUID) == lock.entity_id
    assert device.serial_number == FRONT_SERIAL


async def test_serial_without_a_lock_entity_is_not_a_fallback(hass) -> None:
    other = MockConfigEntry(domain="sensor_only")
    other.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id,
        identifiers={("sensor_only", "node-1")},
        serial_number=FRONT_SERIAL,
    )
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    linker = LockLinker(hass, entry)
    lock_info = _lock(FRONT_UUID, "Front Door", FRONT_SERIAL)
    linker.rebuild({lock_info.uuid: lock_info})
    assert linker.is_linked(FRONT_UUID) is False
    assert linker.device_info(lock_info)["identifiers"] == {(DOMAIN, FRONT_UUID)}
    assert linker.device_info(lock_info)["name"] == "Front Door"


async def test_override_wins_and_auto_link_can_be_disabled(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    _matter_lock(hass, matter, serial=FRONT_SERIAL, object_id="front_door")
    side_device, side_lock = _matter_lock(
        hass,
        matter,
        serial="8030308826400006",
        object_id="side_door",
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={CONF_LOCK_OVERRIDES: {FRONT_UUID: side_lock.entity_id}},
    )
    entry.add_to_hass(hass)
    linker = LockLinker(hass, entry)
    lock_info = _lock(FRONT_UUID, "Front Door", FRONT_SERIAL)
    linker.rebuild({lock_info.uuid: lock_info})
    assert linker.lock_entity_id(FRONT_UUID) == side_lock.entity_id
    assert linker.device_info(lock_info)["identifiers"] == set(side_device.identifiers)

    entry2 = MockConfigEntry(domain=DOMAIN, options={CONF_AUTO_LINK: False})
    entry2.add_to_hass(hass)
    linker2 = LockLinker(hass, entry2)
    linker2.rebuild({lock_info.uuid: lock_info})
    assert linker2.is_linked(FRONT_UUID) is False


async def test_setup_attaches_entities_and_disables_duplicate_battery(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    device, lock = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
    entity_reg = er.async_get(hass)
    device_reg = dr.async_get(hass)
    activity_id = entity_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{FRONT_UUID}_last_activity"
    )
    user_id = entity_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{FRONT_UUID}_last_user"
    )
    battery_id = entity_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{FRONT_UUID}_battery"
    )
    shed_id = entity_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{SHED_UUID}_last_activity"
    )
    assert entity_reg.async_get(activity_id).device_id == device.id
    assert entity_reg.async_get(user_id).device_id == device.id
    assert (
        entity_reg.async_get(battery_id).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert device_reg.async_get_devices(identifiers={(DOMAIN, FRONT_UUID)}) == []
    shed_device_id = entity_reg.async_get(shed_id).device_id
    assert shed_device_id != device.id
    shed_device = device_reg.async_get(shed_device_id)
    assert (DOMAIN, SHED_UUID) in shed_device.identifiers
    assert hass.states.get(user_id).state == "Roman Carr"
    assert hass.states.get(user_id).attributes["method"] == "pin"
    assert hass.states.get(user_id).attributes["action"] == "unlock"
    assert PIN not in str(hass.states.get(user_id).attributes)
    assert device_reg.async_get(device.id).manufacturer == "Xthings Industry LLC"
    assert lock.entity_id.startswith("lock.")
    assert user_id == "sensor.front_door_last_user"
    assert activity_id == "sensor.front_door_last_activity"
    assert shed_id == "sensor.shed_door_last_activity"
    user_state = hass.states.get(user_id)
    assert user_state.attributes["friendly_name"] == "front_door Last user"
    work_mode = entity_reg.async_get_entity_id(
        "select", DOMAIN, f"{FRONT_UUID}_cloud_work_mode"
    )
    assert work_mode == "select.front_door_cloud_work_mode"
    assert (
        hass.states.get(work_mode).attributes["friendly_name"]
        == "front_door Cloud work mode"
    )
    shadows = [
        candidate
        for candidate in device_reg.devices
        if candidate.config_entry_id == entry.entry_id
        and any(domain == "matter" for domain, _identifier in candidate.identifiers)
    ]
    assert shadows == []


async def test_migration_keeps_entity_id_and_moves_the_device(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    device, _lock_entry = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data(),
        unique_id="account",
        title="owner@example.com",
        options={CONF_SCAN_INTERVAL: 60},
    )
    entry.add_to_hass(hass)
    device_reg = dr.async_get(hass)
    entity_reg = er.async_get(hass)
    old = device_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, FRONT_UUID)},
        name="Front Door",
    )
    entity_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{FRONT_UUID}_last_activity",
        suggested_object_id="front_door_last_activity_2",
        config_entry=entry,
        device_id=old.id,
    )
    with Cloud() as cloud:
        cloud.routes["device/page"] = _page(
            [{"uuid": FRONT_UUID, "name": "Front Door", "serial": FRONT_SERIAL}]
        )
        cloud.routes["logs"] = _logs(FRONT_UUID)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    moved = entity_reg.async_get_entity_id(
        "sensor", DOMAIN, f"{FRONT_UUID}_last_activity"
    )
    assert moved == "sensor.front_door_last_activity_2"
    assert entity_reg.async_get(moved).unique_id == f"{FRONT_UUID}_last_activity"
    assert entity_reg.async_get(moved).device_id == device.id
    assert device_reg.async_get_devices(identifiers={(DOMAIN, FRONT_UUID)}) == []


async def test_activity_logbook_uses_the_matter_lock(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    _device, lock = _matter_lock(
        hass, matter, serial=FRONT_SERIAL, object_id="front_door"
    )
    events = []
    hass.bus.async_listen(EVENT_ACTIVITY, lambda event: events.append(event))
    with Cloud() as cloud:
        entry = await _setup(hass, cloud)
        fresh = deepcopy(cloud.routes["logs"])
        fresh["data"]["data"][0]["id"] = "new-log"
        fresh["data"]["data"][0]["eventtime"] = "2026-12-12T19:00:00+00:00"
        cloud.routes["logs"] = fresh
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["entity_id"] == lock.entity_id
    assert events[0].data["activity_entity_id"].endswith("last_activity")
    assert events[0].data["user_name"] == "Roman Carr"
    assert PIN not in str(events[0].data)
    described = {}
    async_describe_events(
        hass,
        lambda _domain, event_type, callback: described.setdefault(
            event_type, callback
        ),
    )
    result = described[EVENT_ACTIVITY](events[0])
    assert result["entity_id"] == lock.entity_id
    assert result["message"] == "Roman Carr unlocked via pin"


async def test_registry_update_links_a_lock_that_appears_later(hass) -> None:
    with Cloud() as cloud:
        await _setup(hass, cloud)
        entity_reg = er.async_get(hass)
        before = entity_reg.async_get_entity_id(
            "sensor", DOMAIN, f"{FRONT_UUID}_last_activity"
        )
        assert (DOMAIN, FRONT_UUID) in dr.async_get(hass).async_get(
            entity_reg.async_get(before).device_id
        ).identifiers
        matter = MockConfigEntry(domain="matter")
        matter.add_to_hass(hass)
        device, _lock_entry = _matter_lock(
            hass, matter, serial=FRONT_SERIAL, object_id="front_door"
        )
        await hass.async_block_till_done()
    moved = entity_reg.async_get(before)
    assert moved.device_id == device.id
    assert moved.unique_id == f"{FRONT_UUID}_last_activity"


async def test_account_slug_ids_are_renamed_when_the_target_is_free(hass) -> None:
    matter = MockConfigEntry(domain="matter")
    matter.add_to_hass(hass)
    _matter_lock(hass, matter, serial=FRONT_SERIAL, object_id="front_door")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=entry_data(),
        unique_id="account",
        title="owner@example.com",
        options={CONF_SCAN_INTERVAL: 60},
    )
    entry.add_to_hass(hass)
    entity_reg = er.async_get(hass)

    def _prior(domain: str, unique_id: str, object_id: str) -> str:
        created = entity_reg.async_get_or_create(
            domain,
            DOMAIN,
            unique_id,
            suggested_object_id=object_id,
            config_entry=entry,
        )
        return created.entity_id

    _prior("sensor", f"{FRONT_UUID}_last_user", "owner_example_com_last_user")
    _prior(
        "select",
        f"{FRONT_UUID}_cloud_work_mode",
        "owner_example_com_cloud_work_mode_3",
    )
    battery_id = _prior("sensor", f"{FRONT_UUID}_battery", "owner_example_com_battery")
    entity_reg.async_update_entity(battery_id, name="Custom battery")
    _prior("binary_sensor", "blocker", "front_door_online")
    _prior("binary_sensor", f"{FRONT_UUID}_online", "owner_example_com_online")
    _prior("sensor", f"{entry.entry_id}_user_count", "owner_example_com_user_count")
    _prior("sensor", f"{SHED_UUID}_last_activity", "owner_example_com_last_activity")
    with Cloud() as cloud:
        cloud.routes["device/page"] = _page(
            [
                {"uuid": FRONT_UUID, "name": "Front Door", "serial": FRONT_SERIAL},
                {"uuid": SHED_UUID, "name": "Shed Door", "serial": SHED_SERIAL},
            ]
        )
        cloud.routes["logs"] = _logs(FRONT_UUID)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert (
        entity_reg.async_get_entity_id("sensor", DOMAIN, f"{FRONT_UUID}_last_user")
        == "sensor.front_door_last_user"
    )
    assert (
        entity_reg.async_get_entity_id(
            "select", DOMAIN, f"{FRONT_UUID}_cloud_work_mode"
        )
        == "select.front_door_cloud_work_mode"
    )
    assert (
        entity_reg.async_get_entity_id("sensor", DOMAIN, f"{FRONT_UUID}_battery")
        == "sensor.owner_example_com_battery"
    )
    assert (
        entity_reg.async_get_entity_id("binary_sensor", DOMAIN, f"{FRONT_UUID}_online")
        == "binary_sensor.owner_example_com_online"
    )
    assert (
        entity_reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_user_count")
        == "sensor.owner_example_com_user_count"
    )
    assert (
        entity_reg.async_get_entity_id("sensor", DOMAIN, f"{SHED_UUID}_last_activity")
        == "sensor.owner_example_com_last_activity"
    )
