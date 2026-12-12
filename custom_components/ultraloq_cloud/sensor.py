"""Sensors for last activity, battery, and user count."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import battery_label
from .const import BATTERY_OPTIONS, DOMAIN, MANUFACTURER
from .coordinator import UltraloqCoordinator
from .entity import UltraloqLockEntity

_BATTERY_ICONS = {
    "high": "mdi:battery-high",
    "medium": "mdi:battery-medium",
    "low": "mdi:battery-low",
    "alert": "mdi:battery-alert",
    "halt": "mdi:battery-off",
    "unknown": "mdi:battery-unknown",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: UltraloqCoordinator = entry.runtime_data.coordinator
    async_add_entities([UserCountSensor(coordinator, entry)])
    known: set[str] = set()

    def _add_locks() -> None:
        if coordinator.data is None:
            return
        additions: list[SensorEntity] = []
        for lock in coordinator.data.locks.values():
            if lock.uuid in known:
                continue
            known.add(lock.uuid)
            additions.append(LastActivitySensor(coordinator, entry.entry_id, lock.uuid))
            additions.append(LastUserSensor(coordinator, entry.entry_id, lock.uuid))
            additions.append(BatterySensor(coordinator, entry.entry_id, lock.uuid))
        if additions:
            async_add_entities(additions)

    _add_locks()
    entry.async_on_unload(coordinator.async_add_listener(_add_locks))


class LastActivitySensor(UltraloqLockEntity, SensorEntity):
    """State is the last decoded action. The user and method are attributes."""

    _attr_translation_key = "last_activity"
    _attr_icon = "mdi:history"

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str
    ) -> None:
        super().__init__(coordinator, entry_id, uuid, "last_activity")

    @property
    def native_value(self) -> str | None:
        lock = self._lock()
        if lock is None or lock.last_activity is None:
            return None
        return lock.last_activity.action

    @property
    def extra_state_attributes(self) -> dict:
        lock = self._lock()
        if lock is None or lock.last_activity is None:
            return {}
        activity = lock.last_activity
        attributes = {
            "method": activity.method,
            "timestamp": activity.timestamp,
            "topic": activity.topic,
            "lock_uuid": lock.uuid,
        }
        if activity.user_name:
            attributes["user_name"] = activity.user_name
        if activity.user_id is not None:
            attributes["user_id"] = activity.user_id
        if activity.access_type is not None:
            attributes["access_type"] = activity.access_type
        return attributes

    @property
    def icon(self) -> str:
        lock = self._lock()
        action = (
            None
            if lock is None or lock.last_activity is None
            else lock.last_activity.action
        )
        if action == "unlock":
            return "mdi:lock-open-variant"
        if action == "lock":
            return "mdi:lock"
        if action == "disconnect":
            return "mdi:lan-disconnect"
        return "mdi:history"


class LastUserSensor(UltraloqLockEntity, SensorEntity):
    """Who last used the lock. State is the name; method and action are attributes."""

    _attr_translation_key = "last_user"
    _attr_icon = "mdi:account"

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str
    ) -> None:
        super().__init__(coordinator, entry_id, uuid, "last_user")

    @property
    def native_value(self) -> str | None:
        lock = self._lock()
        if lock is None or lock.last_activity is None:
            return None
        return lock.last_activity.user_name

    @property
    def extra_state_attributes(self) -> dict:
        lock = self._lock()
        if lock is None or lock.last_activity is None:
            return {}
        activity = lock.last_activity
        attributes = {
            "action": activity.action,
            "method": activity.method,
            "timestamp": activity.timestamp,
        }
        if activity.user_id is not None:
            attributes["user_id"] = activity.user_id
        return attributes


class BatterySensor(UltraloqLockEntity, SensorEntity):
    """Battery level as the cloud reports it (high, medium, low, alert, halt)."""

    _attr_translation_key = "battery"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = BATTERY_OPTIONS

    def __init__(
        self, coordinator: UltraloqCoordinator, entry_id: str, uuid: str
    ) -> None:
        super().__init__(coordinator, entry_id, uuid, "battery")

    @property
    def entity_registry_enabled_default(self) -> bool:
        """Hide the cloud battery when Matter already reports one on this device."""
        runtime = self.coordinator.config_entry.runtime_data
        return not runtime.linker.is_linked(self._uuid)

    @property
    def native_value(self) -> str | None:
        lock = self._lock()
        if lock is None or lock.battery is None:
            return None
        return battery_label(lock.battery)

    @property
    def icon(self) -> str | None:
        label = self.native_value
        if label is None:
            return "mdi:battery-unknown"
        return _BATTERY_ICONS.get(label, "mdi:battery-unknown")

    @property
    def extra_state_attributes(self) -> dict:
        lock = self._lock()
        if lock is None or lock.battery is None:
            return {}
        return {"battery_code": lock.battery}


class UserCountSensor(CoordinatorEntity[UltraloqCoordinator], SensorEntity):
    """How many users the account currently has."""

    _attr_has_entity_name = True
    _attr_translation_key = "user_count"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "users"
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:account-group"

    def __init__(self, coordinator: UltraloqCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_user_count"

    @property
    def native_value(self) -> int | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.user_count

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name=self._entry.title,
            manufacturer=MANUFACTURER,
            model="ULTRALOQ Cloud",
            configuration_url="https://air.ultraloq.com/",
        )
