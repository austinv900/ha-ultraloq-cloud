"""Diagnostics with PINs, key cards, passwords, and tokens removed."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN_EXP
from .coordinator import scan_interval_for
from .redact import redact


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return a redacted snapshot of the account."""
    runtime = entry.runtime_data
    data = runtime.coordinator.data
    payload: dict[str, Any] = {
        "config_entry_id": entry.entry_id,
        "title": entry.title,
        "unique_id": entry.unique_id,
        "scan_interval": scan_interval_for(entry.options),
        "session_expires_at": entry.data.get(CONF_TOKEN_EXP),
        "websocket_running": runtime.websocket.running,
        "user_count": None if data is None else data.user_count,
        "users": [] if data is None else [user.as_dict() for user in data.users],
        "locks": []
        if data is None
        else [lock.as_dict() for lock in data.locks.values()],
    }
    return redact(payload)
