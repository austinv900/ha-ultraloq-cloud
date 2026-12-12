"""Shared lock-device entity."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import LockInfo
from .const import DOMAIN, MANUFACTURER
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
        self._device_name = uuid
        self._model: str | None = None
        self._firmware: str | None = None
        self._serial: str | None = None

    def _lock(self) -> LockInfo | None:
        data: UltraloqData | None = self.coordinator.data
        if data is None:
            return None
        lock = data.locks.get(self._uuid)
        if lock is not None:
            self._device_name = lock.name
            self._model = lock.model
            self._firmware = lock.firmware
            self._serial = lock.serial_number
        return lock

    @property
    def available(self) -> bool:
        return super().available and self._lock() is not None

    @property
    def device_info(self) -> DeviceInfo:
        self._lock()
        info: dict = {
            "identifiers": {(DOMAIN, self._uuid)},
            "name": self._device_name,
            "manufacturer": MANUFACTURER,
        }
        if self.hass is not None:
            hub = dr.async_get(self.hass).async_get_device(
                identifiers={(DOMAIN, self._entry_id)}
            )
            if hub is not None:
                info["via_device_id"] = hub.id
        if self._model:
            info["model"] = self._model
        if self._firmware:
            info["sw_version"] = self._firmware
        if self._serial:
            info["serial_number"] = self._serial
        return DeviceInfo(**info)
