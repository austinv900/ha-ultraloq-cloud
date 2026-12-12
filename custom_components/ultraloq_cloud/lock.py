"""Cloud lock entities for locks that Matter does not already control."""

from __future__ import annotations

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .commands import async_run_command
from .const import CONF_CREATE_CLOUD_LOCKS
from .coordinator import UltraloqCoordinator
from .entity import UltraloqLockEntity


def _want_cloud_lock(entry: ConfigEntry, lock_uuid: str) -> bool:
    runtime = entry.runtime_data
    if not runtime.linker.is_linked(lock_uuid):
        return True
    return bool(entry.options.get(CONF_CREATE_CLOUD_LOCKS, False))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: UltraloqCoordinator = entry.runtime_data.coordinator
    added: dict[str, UltraloqCloudLock] = {}

    def _sync() -> None:
        if coordinator.data is None:
            return
        wanted = {
            lock.uuid
            for lock in coordinator.data.locks.values()
            if _want_cloud_lock(entry, lock.uuid)
        }
        for lock_uuid, entity in list(added.items()):
            if lock_uuid in wanted:
                continue
            hass.async_create_task(entity.async_remove())
            added.pop(lock_uuid, None)
        fresh: list[UltraloqCloudLock] = []
        for lock_uuid in wanted:
            if lock_uuid in added:
                continue
            entity = UltraloqCloudLock(coordinator, entry.entry_id, lock_uuid)
            added[lock_uuid] = entity
            fresh.append(entity)
        if fresh:
            async_add_entities(fresh)
        _drop_unwanted_registry_entries(hass, entry)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


def _drop_unwanted_registry_entries(hass: HomeAssistant, entry: ConfigEntry) -> None:
    registry = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.domain != "lock" or not reg_entry.unique_id.endswith(
            "_cloud_lock"
        ):
            continue
        lock_uuid = reg_entry.unique_id[: -len("_cloud_lock")]
        if _want_cloud_lock(entry, lock_uuid):
            continue
        registry.async_remove(reg_entry.entity_id)


class UltraloqCloudLock(UltraloqLockEntity, LockEntity):
    """Lock or unlock through the ULTRALOQ cloud."""

    _attr_translation_key = "cloud_lock"

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str
    ) -> None:
        super().__init__(coordinator, entry_id, uuid, "cloud_lock")

    def _pending(self) -> str | None:
        gate = self.coordinator.config_entry.runtime_data.commands
        return gate.pending.get(self._uuid)

    @property
    def is_locked(self) -> bool | None:
        lock = self._lock()
        if lock is None or lock.is_locked is None:
            return None
        if lock.is_locked == 2:
            return True
        if lock.is_locked == 1:
            return False
        return None

    @property
    def is_locking(self) -> bool:
        return self._pending() == "locking"

    @property
    def is_unlocking(self) -> bool:
        return self._pending() == "unlocking"

    @property
    def is_jammed(self) -> bool:
        lock = self._lock()
        return bool(lock and lock.is_locked == 3)

    async def async_lock(self, **kwargs: object) -> None:
        await async_run_command(
            self.hass, self.coordinator.config_entry, self._uuid, "lock"
        )

    async def async_unlock(self, **kwargs: object) -> None:
        await async_run_command(
            self.hass, self.coordinator.config_entry, self._uuid, "unlock"
        )
