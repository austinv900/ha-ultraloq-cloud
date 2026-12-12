"""Services for ULTRALOQ user management and activity lookup."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .api import (
    InvalidInputError,
    UltraloqAuthError,
    UltraloqError,
    UltraloqTwoFactorError,
    access_changes_from_mapping,
    grant_spec_from_mapping,
)
from .commands import async_run_command, parse_work_mode, resolve_command_target
from .const import CLOUD_ACCEPT_NOTE, DISABLE_USER_WARNING, DOMAIN, TOKEN_ERROR_CODES

_ACCOUNT = vol.Required("config_entry_id")
_USER = vol.Required("user_id")
_LOCKS = vol.Required("lock_uuids")


def _strings() -> list:
    return vol.All(cv.ensure_list, [cv.string])


def _schedule_schema() -> dict:
    return {
        vol.Optional("user_type"): cv.string,
        vol.Optional("start_date"): cv.string,
        vol.Optional("end_date"): cv.string,
        vol.Optional("start_time"): cv.string,
        vol.Optional("end_time"): cv.string,
        vol.Optional("weeks"): _strings(),
        vol.Optional("times"): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional("is_app"): cv.boolean,
        vol.Optional("is_remote"): cv.boolean,
        vol.Optional("is_notification"): cv.boolean,
        vol.Optional("notify"): _strings(),
    }


_LIST_USERS = vol.Schema({_ACCOUNT: cv.string})
_LIST_LOCKS = vol.Schema({_ACCOUNT: cv.string})
_GET_LOGS = vol.Schema(
    {
        _ACCOUNT: cv.string,
        vol.Optional("lock_uuid"): cv.string,
        vol.Optional("user_id"): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional("page", default=1): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional("limit", default=30): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=100)
        ),
        vol.Optional("start"): cv.string,
        vol.Optional("end"): cv.string,
        vol.Optional("access_type"): vol.All(vol.Coerce(int), vol.Range(min=0)),
    }
)
_ADD_USER = vol.Schema(
    {
        _ACCOUNT: cv.string,
        vol.Required("name"): cv.string,
        vol.Required("pin"): cv.string,
        vol.Optional("email", default=""): cv.string,
        vol.Optional("phone", default=""): cv.string,
        vol.Optional("phone_prefix", default="+1"): cv.string,
        vol.Optional("address", default=""): cv.string,
        vol.Optional("tag", default="Guest"): cv.string,
        vol.Optional("extra_tags"): _strings(),
        vol.Optional("lock_uuids"): _strings(),
        **_schedule_schema(),
    }
)
_UPDATE_USER = vol.Schema(
    {
        _ACCOUNT: cv.string,
        _USER: vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional("name"): cv.string,
        vol.Optional("pin"): cv.string,
        vol.Optional("email"): cv.string,
        vol.Optional("phone"): cv.string,
        vol.Optional("phone_prefix"): cv.string,
        vol.Optional("address"): cv.string,
        vol.Optional("tag"): cv.string,
        vol.Optional("extra_tags"): _strings(),
    }
)
_SET_ENABLED = vol.Schema(
    {
        _ACCOUNT: cv.string,
        _USER: vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Required("enabled"): cv.boolean,
    }
)
_DELETE_USER = vol.Schema(
    {
        _ACCOUNT: cv.string,
        _USER: vol.All(vol.Coerce(int), vol.Range(min=1)),
    }
)
_GRANT = vol.Schema(
    {
        _ACCOUNT: cv.string,
        _USER: vol.All(vol.Coerce(int), vol.Range(min=1)),
        _LOCKS: _strings(),
        **_schedule_schema(),
    }
)
_UPDATE_ACCESS = vol.Schema(
    {
        _ACCOUNT: cv.string,
        _USER: vol.All(vol.Coerce(int), vol.Range(min=1)),
        _LOCKS: _strings(),
        vol.Optional("enabled"): cv.boolean,
        **_schedule_schema(),
    }
)
_COMMAND = {
    vol.Optional("config_entry_id"): cv.string,
    vol.Optional("device_uuid"): cv.string,
    vol.Optional("entity_id"): cv.entity_id,
    vol.Optional("device_id"): cv.string,
    vol.Optional("force", default=False): cv.boolean,
}
_LOCK = vol.Schema(_COMMAND)
_UNLOCK = vol.Schema(_COMMAND)
_SET_WORK_MODE = vol.Schema(
    {
        **_COMMAND,
        vol.Required("mode"): vol.Any(cv.string, int),
    }
)
_REVOKE = vol.Schema(
    {
        _ACCOUNT: cv.string,
        _USER: vol.All(vol.Coerce(int), vol.Range(min=1)),
        _LOCKS: _strings(),
    }
)


def async_setup_services(hass: HomeAssistant) -> None:
    """Register services once. Handlers look up the config entry on each call."""
    if hass.services.has_service(DOMAIN, "list_users"):
        return

    async def _guard(call: ServiceCall, coro):
        entry = _entry(hass, call)
        try:
            return await coro
        except InvalidInputError as err:
            raise ServiceValidationError(str(err)) from err
        except UltraloqTwoFactorError as err:
            entry.async_start_reauth(hass)
            raise HomeAssistantError(str(err)) from err
        except UltraloqAuthError as err:
            if err.code in TOKEN_ERROR_CODES:
                entry.async_start_reauth(hass)
            raise HomeAssistantError(str(err)) from err
        except UltraloqError as err:
            raise HomeAssistantError(str(err)) from err

    def _client(call: ServiceCall):
        return _entry(hass, call).runtime_data.client

    async def list_users(call: ServiceCall) -> ServiceResponse:
        users = await _guard(call, _client(call).async_list_users_with_access())
        return {"users": users}

    async def list_locks(call: ServiceCall) -> ServiceResponse:
        locks = await _guard(call, _client(call).async_list_locks())
        return {"locks": [lock.as_dict() for lock in locks]}

    async def get_logs(call: ServiceCall) -> ServiceResponse:
        data = call.data
        page = await _guard(
            call,
            _client(call).async_get_logs(
                lock_uuid=data.get("lock_uuid"),
                user_id=data.get("user_id"),
                page=data["page"],
                limit=data["limit"],
                start=data.get("start"),
                end=data.get("end"),
                access_type=data.get("access_type"),
            ),
        )
        return page.as_dict()

    async def add_user(call: ServiceCall) -> ServiceResponse:
        data = call.data

        async def _run():
            spec = grant_spec_from_mapping(data)
            return await _client(call).async_add_user(
                name=data["name"],
                pin=data["pin"],
                email=data.get("email") or "",
                phone=data.get("phone") or "",
                phone_prefix=data.get("phone_prefix") or "+1",
                address=data.get("address") or "",
                tag=data.get("tag") or "Guest",
                extra_tags=list(data.get("extra_tags") or []),
                lock_uuids=list(data.get("lock_uuids") or []),
                spec=spec,
            )

        result = await _guard(call, _run())
        return _with_note(result.as_dict(), confirmed=result.cloud_confirmed)

    async def update_user(call: ServiceCall) -> ServiceResponse:
        changes = {
            key: call.data[key]
            for key in (
                "name",
                "pin",
                "email",
                "phone",
                "phone_prefix",
                "address",
                "tag",
                "extra_tags",
            )
            if key in call.data
        }
        if not changes:
            raise ServiceValidationError("Provide a field to change")
        result = await _guard(
            call, _client(call).async_update_user(call.data["user_id"], changes)
        )
        return _with_note(result.as_dict(), confirmed=result.cloud_confirmed)

    async def set_user_enabled(call: ServiceCall) -> ServiceResponse:
        enabled = bool(call.data["enabled"])
        result = await _guard(
            call,
            _client(call).async_set_user_enabled(call.data["user_id"], enabled=enabled),
        )
        payload = _with_note(result.as_dict(), confirmed=result.cloud_confirmed)
        if not enabled:
            payload["warning"] = DISABLE_USER_WARNING
        return payload

    async def delete_user(call: ServiceCall) -> ServiceResponse:
        result = await _guard(
            call, _client(call).async_delete_user(call.data["user_id"])
        )
        return _with_note(result.as_dict(), confirmed=result.cloud_confirmed)

    async def grant_lock_access(call: ServiceCall) -> ServiceResponse:
        async def _run():
            spec = grant_spec_from_mapping(call.data)
            return await _client(call).async_grant_access(
                call.data["user_id"], list(call.data["lock_uuids"]), spec
            )

        result = await _guard(call, _run())
        return _with_note(result.as_dict(), confirmed=result.cloud_confirmed)

    async def update_lock_access(call: ServiceCall) -> ServiceResponse:
        async def _run():
            changes = access_changes_from_mapping(call.data)
            return await _client(call).async_update_access(
                call.data["user_id"], list(call.data["lock_uuids"]), changes
            )

        result = await _guard(call, _run())
        return _with_note(result.as_dict(), confirmed=result.cloud_confirmed)

    async def _command(
        call: ServiceCall, kind: str, mode: int | None = None
    ) -> ServiceResponse:
        entry, lock_uuid = resolve_command_target(hass, dict(call.data))
        try:
            return await async_run_command(
                hass,
                entry,
                lock_uuid,
                kind,
                force=bool(call.data.get("force")),
                mode=mode,
            )
        except InvalidInputError as err:
            raise ServiceValidationError(str(err)) from err
        except UltraloqAuthError as err:
            if err.code in TOKEN_ERROR_CODES:
                entry.async_start_reauth(hass)
            raise HomeAssistantError(str(err)) from err
        except UltraloqError as err:
            raise HomeAssistantError(str(err)) from err

    async def lock_device(call: ServiceCall) -> ServiceResponse:
        return await _command(call, "lock")

    async def unlock_device(call: ServiceCall) -> ServiceResponse:
        return await _command(call, "unlock")

    async def set_work_mode(call: ServiceCall) -> ServiceResponse:
        return await _command(call, "work_mode", parse_work_mode(call.data["mode"]))

    async def revoke_lock_access(call: ServiceCall) -> ServiceResponse:
        result = await _guard(
            call,
            _client(call).async_revoke_access(
                call.data["user_id"], list(call.data["lock_uuids"])
            ),
        )
        return _with_note(result.as_dict(), confirmed=result.cloud_confirmed)

    registrations: tuple[tuple[str, Any, vol.Schema, SupportsResponse], ...] = (
        ("list_users", list_users, _LIST_USERS, SupportsResponse.ONLY),
        ("list_locks", list_locks, _LIST_LOCKS, SupportsResponse.ONLY),
        ("get_logs", get_logs, _GET_LOGS, SupportsResponse.ONLY),
        ("add_user", add_user, _ADD_USER, SupportsResponse.OPTIONAL),
        ("update_user", update_user, _UPDATE_USER, SupportsResponse.OPTIONAL),
        ("set_user_enabled", set_user_enabled, _SET_ENABLED, SupportsResponse.OPTIONAL),
        ("delete_user", delete_user, _DELETE_USER, SupportsResponse.OPTIONAL),
        ("grant_lock_access", grant_lock_access, _GRANT, SupportsResponse.OPTIONAL),
        (
            "update_lock_access",
            update_lock_access,
            _UPDATE_ACCESS,
            SupportsResponse.OPTIONAL,
        ),
        ("revoke_lock_access", revoke_lock_access, _REVOKE, SupportsResponse.OPTIONAL),
        ("lock", lock_device, _LOCK, SupportsResponse.OPTIONAL),
        ("unlock", unlock_device, _UNLOCK, SupportsResponse.OPTIONAL),
        ("set_work_mode", set_work_mode, _SET_WORK_MODE, SupportsResponse.OPTIONAL),
    )
    for name, handler, schema, response in registrations:
        hass.services.async_register(
            DOMAIN,
            name,
            handler,
            schema=schema,
            supports_response=response,
        )


def _entry(hass: HomeAssistant, call: ServiceCall):
    from homeassistant.config_entries import ConfigEntryState

    entry_id = call.data["config_entry_id"]
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError("Unknown ULTRALOQ Cloud account")
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError("ULTRALOQ Cloud is not loaded")
    return entry


def _with_note(payload: dict[str, Any], *, confirmed: bool) -> dict[str, Any]:
    note = CLOUD_ACCEPT_NOTE
    if not confirmed:
        note = f"{note} A follow-up read did not show the change yet."
    payload["note"] = note
    return payload
