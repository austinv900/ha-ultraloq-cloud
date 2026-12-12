"""Shared lock-device entity."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import LockInfo
from .coordinator import UltraloqCoordinator, UltraloqData


class UltraloqLockEntity(CoordinatorEntity[UltraloqCoordinator]):
    """A read-only entity attached to one lock."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str, key: str
    ) -> None:
        super().__init__(coordinator)
        self._uuid = uuid
        self._entry_id = entry_id
        self._attr_unique_id = f"{uuid}_{key}"

    def _lock(self) -> LockInfo | None:
        data: UltraloqData | None = self.coordinator.data
        if data is None:
            return None
        return data.locks.get(self._uuid)

    @property
    def available(self) -> bool:
        return super().available and self._lock() is not None

    @property
    def device_info(self) -> DeviceInfo | None:
        lock = self._lock()
        if lock is None:
            return None
        runtime = self.coordinator.config_entry.runtime_data
        return runtime.linker.device_info(lock)
