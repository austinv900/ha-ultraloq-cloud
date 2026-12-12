"""Config flow tests."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ultraloq_cloud.api import jwt_expiry
from custom_components.ultraloq_cloud.const import (
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    DOMAIN,
)
from tests.common import (
    ACCOUNT_UUID,
    EMAIL,
    PASSWORD,
    Cloud,
    entry_data,
    load_recorded,
    login_payload,
    make_jwt,
)


async def test_user_flow_creates_entry_when_two_factor_is_off(hass) -> None:
    token = make_jwt(2_000_000_000)
    with Cloud() as cloud:
        cloud.routes["login"] = login_payload(token)
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        assert result["type"] == "form"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": EMAIL, "password": PASSWORD},
        )
    assert result["type"] == "create_entry"
    assert result["title"] == EMAIL
    assert result["data"][CONF_PASSWORD] == PASSWORD
    assert result["data"][CONF_TOKEN] == token
    assert jwt_expiry(result["data"][CONF_TOKEN]) == 2_000_000_000
    assert result["result"].unique_id == ACCOUNT_UUID
    assert PASSWORD not in result["reason"] if "reason" in result else True


async def test_user_flow_rejects_two_factor(hass) -> None:
    recorded = load_recorded()
    with Cloud(recorded) as cloud:
        cloud.routes["login"] = recorded["login_2fa_on"]["response"]
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": EMAIL, "password": PASSWORD},
        )
    assert result["type"] == "form"
    assert result["errors"]["base"] == "two_factor_enabled"
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_user_flow_rejects_bad_password_and_duplicate(hass) -> None:
    with Cloud() as cloud:
        cloud.routes["login"] = {"code": 21013, "data": []}
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": EMAIL, "password": PASSWORD},
        )
        assert result["errors"]["base"] == "invalid_auth"

        cloud.routes["login"] = login_payload(make_jwt(2_000_000_000))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": EMAIL, "password": PASSWORD},
        )
        assert result["type"] == "create_entry"

        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": EMAIL, "password": PASSWORD},
        )
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_reauth_updates_password_and_token(hass) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data=entry_data(), unique_id=ACCOUNT_UUID, title=EMAIL
    )
    entry.add_to_hass(hass)
    token = make_jwt(2_100_000_000)
    with Cloud() as cloud:
        cloud.routes["login"] = login_payload(token)
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": "reauth",
                "entry_id": entry.entry_id,
                "unique_id": ACCOUNT_UUID,
            },
        )
        assert result["type"] == "form"
        assert result["step_id"] == "reauth_confirm"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_PASSWORD: "new-password"},
        )
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_TOKEN] == token


async def test_options_flow_sets_poll_interval(hass) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(), unique_id=ACCOUNT_UUID)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_SCAN_INTERVAL: 120},
    )
    assert result["type"] == "create_entry"
    assert entry.options[CONF_SCAN_INTERVAL] == 120
