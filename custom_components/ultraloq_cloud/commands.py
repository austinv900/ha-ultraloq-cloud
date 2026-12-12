"""Cloud lock, unlock, and work-mode commands.

A ``code`` 200 only means the cloud queued the command. The lock test showed
the bolt moving up to a couple of minutes later, and repeating the command
stacked more of them. Nothing here sends the same command again.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .api import LockInfo, lock_state_label, work_mode_label
from .const import (
    ATTR_ACTIVITY_ENTITY_ID,
    COMMAND_CONFIRM_ATTEMPTS,
    COMMAND_CONFIRM_DELAY,
    COMMAND_DEBOUNCE_SECONDS,
    COMMAND_PENDING_SECONDS,
    DOMAIN,
    EVENT_ACTIVITY,
)
from .device_link import _device_for_identifiers, _lock_uuid_from_unique_id

WORK_MODE_BY_NAME = {"normal": 0, "passage": 1, "lockout": 2}
WORK_MODE_OPTIONS = {0: "Normal", 1: "Passage", 2: "Lockout"}


def parse_work_mode(value: Any) -> int:
    """Map a service value to the worktype integer from the Air bundle."""
    if isinstance(value, bool):
        raise ServiceValidationError("Work mode must be normal, passage, or lockout")
    if isinstance(value, int) and value in WORK_MODE_OPTIONS:
        return value
    key = str(value).strip().lower()
    if key in WORK_MODE_BY_NAME:
        return WORK_MODE_BY_NAME[key]
    if key in {"0", "1", "2"}:
        return int(key)
    raise ServiceValidationError("Work mode must be normal, passage, or lockout")


def final_state(lock: LockInfo) -> dict[str, Any]:
    """Status snapshot safe to return from a service. No credentials."""
    return {
        "is_locked": lock.is_locked,
        "state": lock_state_label(lock.is_locked),
        "work_mode": work_mode_label(lock.work_mode),
        "work_mode_code": lock.work_mode,
    }


@dataclass
class CommandGate:
    """Debounce and pending flags for one account."""

    debounce_seconds: float = COMMAND_DEBOUNCE_SECONDS
    confirm_attempts: int = COMMAND_CONFIRM_ATTEMPTS
    confirm_delay: float = COMMAND_CONFIRM_DELAY
    pending_seconds: float = COMMAND_PENDING_SECONDS
    pending: dict[str, str] = field(default_factory=dict)
    _sent: dict[tuple[str, str], float] = field(default_factory=dict)
    _expiry: dict[str, int] = field(default_factory=dict)
    _clock: Any = time.monotonic

    def is_debounced(self, lock_uuid: str, action: str, *, force: bool) -> bool:
        if force:
            return False
        sent_at = self._sent.get((lock_uuid, action))
        if sent_at is None:
            return False
        return self._clock() - sent_at < self.debounce_seconds

    def mark(self, lock_uuid: str, action: str) -> None:
        self._sent[(lock_uuid, action)] = self._clock()

    def observe(self, locks: dict[str, LockInfo]) -> bool:
        """Clear pending flags once the cloud reports the requested state."""
        changed = False
        for lock_uuid, kind in list(self.pending.items()):
            lock = locks.get(lock_uuid)
            if lock is None:
                continue
            if kind == "locking" and lock.is_locked == 2:
                self.pending.pop(lock_uuid, None)
                changed = True
            elif kind == "unlocking" and lock.is_locked == 1:
                self.pending.pop(lock_uuid, None)
                changed = True
        return changed


def _action_key(kind: str, mode: int | None) -> str:
    if kind == "work_mode":
        return f"work_mode:{mode}"
    return kind


def _expected(kind: str, mode: int | None, lock: LockInfo) -> bool:
    if kind == "lock":
        return lock.is_locked == 2
    if kind == "unlock":
        return lock.is_locked == 1
    return lock.work_mode == mode


async def async_run_command(
    hass: HomeAssistant,
    entry: Any,
    lock_uuid: str,
    kind: str,
    *,
    force: bool = False,
    mode: int | None = None,
) -> dict[str, Any]:
    """Send one command, then look at status. Never resend it."""
    runtime = entry.runtime_data
    locks = runtime.coordinator.data.locks if runtime.coordinator.data else {}
    lock = locks.get(lock_uuid)
    if lock is None:
        raise ServiceValidationError("Unknown ULTRALOQ lock")
    gate: CommandGate = runtime.commands
    action = _action_key(kind, mode)
    if gate.is_debounced(lock_uuid, action, force=force):
        return {
            "accepted": False,
            "confirmed": False,
            "debounced": True,
            "device_uuid": lock_uuid,
            "final_state": final_state(lock),
        }
    if kind == "work_mode":
        if mode not in lock.allow_work_modes:
            raise ServiceValidationError(
                f"{lock.name} does not support that work mode. "
                "The cloud reports a different set of modes for this lock."
            )
    pending_kind = {"lock": "locking", "unlock": "unlocking"}.get(kind)
    if pending_kind:
        gate.pending[lock_uuid] = pending_kind
        runtime.coordinator.async_update_listeners()
    try:
        if kind == "lock":
            await runtime.client.async_lock_command(lock_uuid)
        elif kind == "unlock":
            await runtime.client.async_unlock_command(lock_uuid)
        else:
            await runtime.client.async_work_mode_command(lock_uuid, int(mode or 0))
    except Exception:
        if pending_kind:
            gate.pending.pop(lock_uuid, None)
            runtime.coordinator.async_update_listeners()
        raise
    gate.mark(lock_uuid, action)
    _fire_command_event(hass, entry, lock, kind, mode)
    confirmed = await _confirm(runtime, lock, kind, mode, gate)
    if confirmed and pending_kind:
        gate.pending.pop(lock_uuid, None)
    elif pending_kind:
        _arm_expiry(hass, entry, lock_uuid, pending_kind, gate)
    runtime.coordinator.async_update_listeners()
    return {
        "accepted": True,
        "confirmed": confirmed,
        "debounced": False,
        "device_uuid": lock_uuid,
        "final_state": final_state(lock),
    }


async def _confirm(
    runtime: Any, lock: LockInfo, kind: str, mode: int | None, gate: CommandGate
) -> bool:
    confirmed = False
    attempts = max(1, gate.confirm_attempts)
    for attempt in range(attempts):
        status = await runtime.client.async_get_device_status(lock.uuid)
        if status:
            lock.apply_reported_status(status)
        gate.observe(runtime.coordinator.data.locks)
        if _expected(kind, mode, lock):
            confirmed = True
            break
        if attempt + 1 < attempts and gate.confirm_delay > 0:
            await asyncio.sleep(gate.confirm_delay)
    return confirmed


def _arm_expiry(
    hass: HomeAssistant,
    entry: Any,
    lock_uuid: str,
    pending_kind: str,
    gate: CommandGate,
) -> None:
    token = gate._expiry.get(lock_uuid, 0) + 1
    gate._expiry[lock_uuid] = token

    async def _expire() -> None:
        await asyncio.sleep(gate.pending_seconds)
        if gate._expiry.get(lock_uuid) != token:
            return
        if gate.pending.get(lock_uuid) == pending_kind:
            gate.pending.pop(lock_uuid, None)
            entry.runtime_data.coordinator.async_update_listeners()

    hass.async_create_task(_expire(), name=f"ultraloq_cloud_pending_{lock_uuid}")


def _fire_command_event(
    hass: HomeAssistant,
    entry: Any,
    lock: LockInfo,
    kind: str,
    mode: int | None,
) -> None:
    registry = er.async_get(hass)
    linker = entry.runtime_data.linker
    sensor_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{lock.uuid}_last_activity"
    )
    lock_entity_id = linker.lock_entity_id(lock.uuid)
    if kind == "work_mode":
        action = "work_mode"
        topic = "lock/work_mode"
    else:
        action = kind
        topic = f"lock/{kind}"
    payload: dict[str, Any] = {
        "log_id": f"command:{lock.uuid}:{action}:{int(time.time())}",
        "lock_uuid": lock.uuid,
        "lock_name": lock.name,
        "action": action,
        "method": "api",
        "timestamp": datetime.now(UTC).isoformat(),
        "topic": topic,
        "access_type": 136,
        "source": "command",
    }
    if kind == "work_mode":
        payload["work_mode"] = WORK_MODE_OPTIONS.get(mode or 0, str(mode))
    cloud_lock = registry.async_get_entity_id("lock", DOMAIN, f"{lock.uuid}_cloud_lock")
    if lock_entity_id:
        payload["entity_id"] = lock_entity_id
    elif cloud_lock:
        payload["entity_id"] = cloud_lock
    if sensor_id:
        payload[ATTR_ACTIVITY_ENTITY_ID] = sensor_id
    hass.bus.async_fire(EVENT_ACTIVITY, payload)


def resolve_command_target(
    hass: HomeAssistant, data: dict[str, Any]
) -> tuple[Any, str]:
    """Find the config entry and cloud lock uuid for a command service call."""
    from homeassistant.config_entries import ConfigEntryState

    if data.get("config_entry_id"):
        entry = hass.config_entries.async_get_entry(data["config_entry_id"])
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
        ):
            raise ServiceValidationError("ULTRALOQ Cloud is not loaded")
        return entry, _uuid_for_entry(hass, entry, data)
    matches: list[tuple[Any, str]] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        try:
            matches.append((entry, _uuid_for_entry(hass, entry, data)))
        except ServiceValidationError:
            continue
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ServiceValidationError(
            "Provide a cloud lock uuid, a device id, or an entity id"
        )
    raise ServiceValidationError(
        "More than one ULTRALOQ account matches that lock. Pass config_entry_id."
    )


def _uuid_for_entry(hass: HomeAssistant, entry: Any, data: dict[str, Any]) -> str:
    locks = entry.runtime_data.coordinator.data.locks
    raw_uuid = data.get("device_uuid")
    if raw_uuid:
        uuid = str(raw_uuid).strip().upper()
        if uuid not in locks:
            raise ServiceValidationError("Unknown ULTRALOQ lock")
        return uuid
    if entity_id := data.get("entity_id"):
        found = _uuid_for_entity(hass, entry, str(entity_id), locks)
        if found:
            return found
        raise ServiceValidationError("That entity is not one of this account's locks")
    if device_id := data.get("device_id"):
        found = _uuid_for_device(hass, entry, str(device_id), locks)
        if found:
            return found
        raise ServiceValidationError("That device is not one of this account's locks")
    raise ServiceValidationError(
        "Provide a cloud lock uuid, a device id, or an entity id"
    )


def _uuid_for_entity(
    hass: HomeAssistant, entry: Any, entity_id: str, locks: dict[str, LockInfo]
) -> str | None:
    registry = er.async_get(hass)
    entity = registry.async_get(entity_id)
    if entity is None:
        return None
    if entity.platform == DOMAIN and entity.unique_id:
        lock_uuid = _lock_uuid_from_unique_id(entity.unique_id, entry.entry_id)
        if lock_uuid in locks:
            return lock_uuid
    if entity.device_id:
        return _uuid_for_device(hass, entry, entity.device_id, locks)
    return None


def _uuid_for_device(
    hass: HomeAssistant, entry: Any, device_id: str, locks: dict[str, LockInfo]
) -> str | None:
    from homeassistant.helpers import device_registry as dr

    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    for ident_domain, ident in device.identifiers:
        if ident_domain == DOMAIN and ident in locks:
            return ident
        if ident_domain == "matter" and str(ident).startswith("serial_"):
            serial = str(ident).removeprefix("serial_")
            for lock in locks.values():
                if (lock.serial_number or "").strip() == serial:
                    return lock.uuid
    serial = str(device.serial_number or "").strip()
    if serial:
        for lock in locks.values():
            if (lock.serial_number or "").strip() == serial:
                return lock.uuid
    linker = entry.runtime_data.linker
    dev_reg = dr.async_get(hass)
    for lock_uuid, attachment in linker.attachments.items():
        found = _device_for_identifiers(dev_reg, set(attachment.identifiers))
        if found is not None and found.id == device_id:
            return lock_uuid
    return None
