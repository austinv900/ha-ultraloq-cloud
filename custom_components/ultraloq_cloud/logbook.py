"""Describe ULTRALOQ activity events for the Home Assistant logbook."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components.logbook import (
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
)
from homeassistant.core import Event, HomeAssistant, callback

from .const import DOMAIN, EVENT_ACTIVITY

_PHRASE = {
    "unlock": "unlocked",
    "lock": "locked",
    "disconnect": "disconnected",
    "door_olt": "reported a door alert",
}


@callback
def async_describe_events(hass: HomeAssistant, async_describe_event: Callable) -> None:
    """Describe ultraloq_cloud_activity for the logbook."""

    @callback
    def _describe(event: Event) -> dict[str, str]:
        data = event.data
        action = str(data.get("action") or "activity")
        phrase = _PHRASE.get(action, action.replace("_", " "))
        user = data.get("user_name")
        method = data.get("method")
        message = f"{user} {phrase}" if user else phrase
        if method and method != "unknown":
            message = f"{message} via {method}"
        described = {
            LOGBOOK_ENTRY_NAME: data.get("lock_name") or "ULTRALOQ",
            LOGBOOK_ENTRY_MESSAGE: message,
        }
        if data.get("entity_id"):
            described[LOGBOOK_ENTRY_ENTITY_ID] = data["entity_id"]
        return described

    async_describe_event(DOMAIN, EVENT_ACTIVITY, _describe)
