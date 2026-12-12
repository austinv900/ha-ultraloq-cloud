"""Polling coordinator and the persisted activity cursor."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    Activity,
    LockInfo,
    UltraloqAuthError,
    UltraloqClient,
    UltraloqConnectionError,
    UltraloqError,
    UserSummary,
)
from .changed_by import async_overlay_changed_by
from .const import (
    ACTIVITY_MAX_PAGES,
    ACTIVITY_PAGE_LIMIT,
    ATTR_ACTIVITY_ENTITY_ID,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_ACTIVITY,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    SEEN_ID_LIMIT,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class UltraloqData:
    """Snapshot used by sensors and diagnostics."""

    locks: dict[str, LockInfo]
    users: list[UserSummary]
    user_count: int


class ActivityMonitor:
    """De-duplicate log and event rows and fire ``ultraloq_cloud_activity``.

    The first successful poll records the ids it saw and does not emit them,
    so installing the integration does not replay history. Later polls emit
    only ids that were not stored. The stored id list is the cursor.
    """

    def __init__(
        self, hass: HomeAssistant, entry_id: str, client: UltraloqClient
    ) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._client = client
        self._store: Store[dict] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}_activity_{entry_id}"
        )
        self._seen: list[str] = []
        self._seen_set: set[str] = set()
        self._seeded = False
        self._loaded = False
        self._newest: str | None = None

    async def async_load(self) -> None:
        if self._loaded:
            return
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            raw_ids = stored.get("seen_ids") or []
            if isinstance(raw_ids, list):
                self._seen = [str(item) for item in raw_ids][-SEEN_ID_LIMIT:]
                self._seen_set = set(self._seen)
            self._seeded = bool(stored.get("seeded"))
            newest = stored.get("newest_eventtime")
            self._newest = str(newest) if newest else None
        self._loaded = True

    async def async_collect(self, locks: list[LockInfo]) -> list[Activity]:
        """Attach the newest row to each lock and return events to emit."""
        await self.async_load()
        activities = await self._client.async_collect_activity(
            seen=set(self._seen_set),
            seeded=self._seeded,
            max_pages=ACTIVITY_MAX_PAGES,
            limit=ACTIVITY_PAGE_LIMIT,
        )
        pending = self._absorb(locks, activities)
        await self._store.async_save(
            {
                "seen_ids": self._seen,
                "seeded": self._seeded,
                "newest_eventtime": self._newest,
            }
        )
        return pending

    def emit(self, activities: list[Activity]) -> None:
        registry = er.async_get(self._hass)
        entry = self._hass.config_entries.async_get_entry(self._entry_id)
        linker = getattr(getattr(entry, "runtime_data", None), "linker", None)
        for activity in activities:
            payload = activity.as_dict()
            sensor_id = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{activity.lock_uuid}_last_activity"
            )
            lock_entity_id = None
            if linker is not None:
                lock_entity_id = linker.lock_entity_id(activity.lock_uuid)
            if lock_entity_id:
                payload["entity_id"] = lock_entity_id
                if sensor_id:
                    payload[ATTR_ACTIVITY_ENTITY_ID] = sensor_id
            elif sensor_id:
                payload["entity_id"] = sensor_id
            self._hass.bus.async_fire(EVENT_ACTIVITY, payload)
            if entry is not None:
                async_overlay_changed_by(self._hass, entry, activity)

    def _absorb(
        self, locks: list[LockInfo], activities: list[Activity]
    ) -> list[Activity]:
        by_uuid = {lock.uuid: lock for lock in locks}
        newest: dict[str, Activity] = {}
        for item in activities:
            if not item.lock_uuid:
                continue
            current = newest.get(item.lock_uuid)
            if current is None or item.timestamp >= current.timestamp:
                newest[item.lock_uuid] = item
        for uuid, item in newest.items():
            lock = by_uuid.get(uuid)
            if lock is None:
                continue
            previous = lock.last_activity
            if previous is None or item.timestamp >= previous.timestamp:
                lock.last_activity = item

        was_seeded = self._seeded
        fresh: list[Activity] = []
        seen_this_batch: set[str] = set()
        for item in sorted(activities, key=lambda row: row.timestamp):
            if item.log_id in seen_this_batch:
                continue
            seen_this_batch.add(item.log_id)
            is_new = item.log_id not in self._seen_set
            self._remember(item.log_id)
            if item.timestamp and (
                self._newest is None or item.timestamp > self._newest
            ):
                self._newest = item.timestamp
            if was_seeded and is_new:
                fresh.append(item)
        if not was_seeded:
            self._seeded = True
        return fresh

    def _remember(self, log_id: str) -> None:
        if log_id in self._seen_set:
            return
        self._seen.append(log_id)
        self._seen_set.add(log_id)
        if len(self._seen) > SEEN_ID_LIMIT:
            overflow = len(self._seen) - SEEN_ID_LIMIT
            dropped = self._seen[:overflow]
            self._seen = self._seen[overflow:]
            for item in dropped:
                self._seen_set.discard(item)


class UltraloqCoordinator(DataUpdateCoordinator[UltraloqData]):
    """Poll locks, the user list, and activity."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: UltraloqClient,
        monitor: ActivityMonitor,
        *,
        scan_interval: int,
        config_entry,
    ) -> None:
        interval = min(MAX_SCAN_INTERVAL, max(MIN_SCAN_INTERVAL, scan_interval))
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
            config_entry=config_entry,
        )
        self.client = client
        self.monitor = monitor
        self._pending: list[Activity] = []

    async def _async_update_data(self) -> UltraloqData:
        try:
            locks = await self.client.async_list_locks()
            users = await self.client.async_list_user_summaries()
            pending = await self.monitor.async_collect(locks)
            _observe_locks(self, {lock.uuid: lock for lock in locks})
        except UltraloqAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except UltraloqConnectionError as err:
            raise UpdateFailed("Could not reach ULTRALOQ") from err
        except UltraloqError as err:
            raise UpdateFailed(str(err)) from err
        if pending:
            # Emit after this refresh publishes data so logbook and automations
            # see the updated sensor state.
            self.hass.loop.call_soon(self.monitor.emit, pending)
        return UltraloqData(
            locks={lock.uuid: lock for lock in locks},
            users=users,
            user_count=len(users),
        )

    def apply_ws_payload(self, payload: dict) -> None:
        """Apply a realtime status push without delaying the activity poll."""
        from .websocket import parse_ws_message

        if self.data is None:
            if any(update.kind == "event" for update in parse_ws_message(payload)):
                self.hass.async_create_task(self.async_request_refresh())
            return
        changed = False
        event_hint = False
        for update in parse_ws_message(payload):
            if update.kind == "event":
                event_hint = True
                continue
            lock = self.data.locks.get(update.uuid or "")
            if lock is None:
                continue
            if update.kind == "status" and update.status:
                lock.apply_reported_status(update.status)
                changed = True
            elif update.kind == "online" and update.online is not None:
                lock.online = bool(int(update.online))
                changed = True
        if self.data is not None and _observe_pending(self):
            changed = True
        if changed:
            self.async_update_listeners()
        if event_hint:
            self.hass.async_create_task(self.async_request_refresh())


def _observe_pending(coordinator: UltraloqCoordinator) -> bool:
    return _observe_locks(
        coordinator, coordinator.data.locks if coordinator.data else {}
    )


def _observe_locks(
    coordinator: UltraloqCoordinator, locks: dict[str, LockInfo]
) -> bool:
    entry = coordinator.config_entry
    runtime = getattr(entry, "runtime_data", None)
    gate = getattr(runtime, "commands", None)
    if gate is None:
        return False
    return bool(gate.observe(locks))


def scan_interval_for(options: dict) -> int:
    try:
        value = int(options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    except TypeError, ValueError:
        return DEFAULT_SCAN_INTERVAL
    return min(MAX_SCAN_INTERVAL, max(MIN_SCAN_INTERVAL, value))
