"""Write the cloud user onto a linked Matter lock's changed_by attribute.

Matter only reports a source such as Manual or Keypad. When a new cloud
activity row agrees with the lock's current state and is close in time, this
overlays ``changed_by`` without changing the state. Matter replaces the
attribute the next time it writes the entity.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from homeassistant.core import HomeAssistant, State

from .api import Activity
from .const import CHANGED_BY_WINDOW, CONF_MATTER_CHANGED_BY

_STATE_FOR_ACTION = {"lock": "locked", "unlock": "unlocked"}


def async_overlay_changed_by(hass: HomeAssistant, entry, activity: Activity) -> bool:
    """Set changed_by when the Matter lock already shows this action.

    Returns True when the attribute was written.
    """
    if not bool(entry.options.get(CONF_MATTER_CHANGED_BY, True)):
        return False
    expected = _STATE_FOR_ACTION.get(activity.action or "")
    if expected is None:
        return False
    runtime = getattr(entry, "runtime_data", None)
    linker = getattr(runtime, "linker", None)
    if linker is None:
        return False
    entity_id = linker.lock_entity_id(activity.lock_uuid)
    if not entity_id:
        return False
    state = hass.states.get(entity_id)
    if state is None or state.state != expected:
        return False
    event_at = _parse_timestamp(activity.timestamp)
    if event_at is None or not _within_window(state, event_at):
        return False
    who = activity.user_name or "Unknown"
    how = activity.method or "unknown"
    attributes = dict(state.attributes)
    attributes["changed_by"] = f"{who} ({how})"
    hass.states.async_set(entity_id, state.state, attributes)
    return True


def _within_window(state: State, event_at: datetime) -> bool:
    changed = state.last_changed
    if changed is None:
        return False
    if changed.tzinfo is None:
        changed = changed.replace(tzinfo=UTC)
    if event_at.tzinfo is None:
        event_at = event_at.replace(tzinfo=UTC)
    return abs(changed - event_at) <= timedelta(seconds=CHANGED_BY_WINDOW)


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed
