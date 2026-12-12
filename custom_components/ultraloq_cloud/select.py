"""Cloud work mode, including on locks that Matter already controls."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .commands import WORK_MODE_OPTIONS, async_run_command, parse_work_mode
from .coordinator import UltraloqCoordinator
from .entity import UltraloqLockEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: UltraloqCoordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    def _sync() -> None:
        if coordinator.data is None:
            return
        fresh: list[CloudWorkModeSelect] = []
        for lock in coordinator.data.locks.values():
            if lock.uuid in known:
                continue
            known.add(lock.uuid)
            fresh.append(CloudWorkModeSelect(coordinator, entry.entry_id, lock.uuid))
        if fresh:
            async_add_entities(fresh)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class CloudWorkModeSelect(UltraloqLockEntity, SelectEntity):
    """Normal, passage, or lockout, sent with device/lock/command/worktype."""

    _attr_translation_key = "cloud_work_mode"
    _attr_options = ["Normal", "Passage", "Lockout"]

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str
    ) -> None:
        super().__init__(coordinator, entry_id, uuid, "cloud_work_mode")

    @property
    def options(self) -> list[str]:
        lock = self._lock()
        modes = lock.allow_work_modes if lock else [0, 1, 2]
        return [WORK_MODE_OPTIONS[mode] for mode in modes if mode in WORK_MODE_OPTIONS]

    @property
    def current_option(self) -> str | None:
        lock = self._lock()
        if lock is None or lock.work_mode is None:
            return None
        label = WORK_MODE_OPTIONS.get(lock.work_mode)
        if label in self.options:
            return label
        return None

    async def async_select_option(self, option: str) -> None:
        mode = parse_work_mode(option)
        await async_run_command(
            self.hass,
            self.coordinator.config_entry,
            self._uuid,
            "work_mode",
            mode=mode,
        )
