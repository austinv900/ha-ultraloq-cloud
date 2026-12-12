"""Config flow for ULTRALOQ Cloud."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    UltraloqAuthError,
    UltraloqClient,
    UltraloqConnectionError,
    UltraloqError,
    UltraloqTwoFactorError,
)
from .const import (
    CONF_EMAIL,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_TOKEN_EXP,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): selector.TextSelector({"type": "email"}),
        vol.Required(CONF_PASSWORD): selector.TextSelector({"type": "password"}),
    }
)
_REAUTH_SCHEMA = vol.Schema(
    {vol.Required(CONF_PASSWORD): selector.TextSelector({"type": "password"})}
)


async def _login(hass: HomeAssistant, email: str, password: str):
    client = UltraloqClient(
        async_get_clientsession(hass),
        email,
        password,
        min_interval=0,
    )
    return await client.async_login()


def _error_key(err: Exception) -> str:
    if isinstance(err, UltraloqTwoFactorError):
        return "two_factor_enabled"
    if isinstance(err, UltraloqConnectionError):
        return "cannot_connect"
    if isinstance(err, UltraloqAuthError):
        if err.code == 21021:
            return "account_disabled"
        if err.code in {21023, 62001}:
            return "account_not_activated"
        return "invalid_auth"
    return "unknown"


class UltraloqOptionsFlow(OptionsFlow):
    """Let the account owner choose the activity poll interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])}
            )
        current = int(
            self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current): vol.All(
                        selector.NumberSelector(
                            {
                                "min": MIN_SCAN_INTERVAL,
                                "max": MAX_SCAN_INTERVAL,
                                "step": 1,
                                "mode": "box",
                                "unit_of_measurement": "s",
                            }
                        ),
                        vol.Coerce(int),
                    )
                }
            ),
        )


class UltraloqConfigFlow(ConfigFlow, domain=DOMAIN):
    """Email and password login. 2FA must be off."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> UltraloqOptionsFlow:
        return UltraloqOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            try:
                result = await _login(self.hass, email, password)
            except UltraloqError as err:
                _LOGGER.debug(
                    "ULTRALOQ login failed with code %s", getattr(err, "code", None)
                )
                errors["base"] = _error_key(err)
            else:
                await self.async_set_unique_id(result.user_uuid or email.lower())
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=email,
                    data=_entry_data(email, password, result.token, result.expires_at),
                )
        return self.async_show_form(
            step_id="user", data_schema=_USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        email = str(entry.data[CONF_EMAIL])
        if user_input is not None:
            password = str(user_input[CONF_PASSWORD])
            try:
                result = await _login(self.hass, email, password)
            except UltraloqError as err:
                _LOGGER.debug(
                    "ULTRALOQ reauth failed with code %s", getattr(err, "code", None)
                )
                errors["base"] = _error_key(err)
            else:
                if (
                    result.user_uuid
                    and entry.unique_id
                    and result.user_uuid != entry.unique_id
                ):
                    errors["base"] = "account_mismatch"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates=_entry_data(
                            email, password, result.token, result.expires_at
                        ),
                    )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"email": email},
        )


def _entry_data(
    email: str, password: str, token: str, expires_at: float
) -> dict[str, Any]:
    return {
        CONF_EMAIL: email,
        CONF_PASSWORD: password,
        CONF_TOKEN: token,
        CONF_TOKEN_EXP: int(expires_at),
    }
