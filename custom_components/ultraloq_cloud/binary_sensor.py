"""Online status for each lock."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import UltraloqCoordinator
from .entity import UltraloqLockEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: UltraloqCoordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    def _add_locks() -> None:
        if coordinator.data is None:
            return
        additions: list[OnlineBinarySensor] = []
        for lock in coordinator.data.locks.values():
            if lock.uuid in known:
                continue
            known.add(lock.uuid)
            additions.append(OnlineBinarySensor(coordinator, entry.entry_id, lock.uuid))
        if additions:
            async_add_entities(additions)

    _add_locks()
    entry.async_on_unload(coordinator.async_add_listener(_add_locks))


class OnlineBinarySensor(UltraloqLockEntity, BinarySensorEntity):
    """Whether the cloud currently sees the lock online."""

    _attr_translation_key = "online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str
    ) -> None:
        super().__init__(coordinator, entry_id, uuid, "online")

    @property
    def is_on(self) -> bool | None:
        lock = self._lock()
        if lock is None or lock.online is None:
            return None
        return lock.online
