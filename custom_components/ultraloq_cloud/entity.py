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
        self._attach_existing_device()

    def _attach_existing_device(self) -> None:
        """Point a linked lock at the Matter device, not a copy of its id."""
        runtime = getattr(self.coordinator.config_entry, "runtime_data", None)
        if runtime is None:
            return
        device = runtime.linker.attached_device(self._uuid)
        if device is not None:
            self.device_entry = device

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
        runtime = self.coordinator.config_entry.runtime_data
        if runtime.linker.is_linked(self._uuid):
            if self.device_entry is None:
                self._attach_existing_device()
            # Returning the Matter identifier would register a new device on
            # this config entry. Home Assistant names that device after the
            # account, which is what produced "austin@… Last activity".
            return None
        lock = self._lock()
        if lock is None:
            return None
        return runtime.linker.device_info(lock)
