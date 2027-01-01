"""Config flow against the fake Cognito server."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import TextSelector, TextSelectorType

from custom_components.maveo import config_flow
from custom_components.maveo.api import config as maveo_config
from custom_components.maveo.const import DOMAIN

from .conftest import add_entry_via_flow
from .fakes import EMAIL, PASSWORD, FakeMaveoApi


async def test_user_flow_creates_entry(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    result = await add_entry_via_flow(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == EMAIL
    data = dict(result["data"])
    assert data.pop("refresh_token")
    assert data == {"email": EMAIL, "password": PASSWORD, "region": "EU"}


async def test_wrong_password_shows_invalid_auth(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    result = await add_entry_via_flow(hass, password="Wrong-password-1")

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_unknown_user_shows_invalid_auth(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    result = await add_entry_via_flow(hass, email="nobody@example.com")

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_unreachable_cognito_shows_cannot_connect(
    hass: HomeAssistant, cloud: FakeMaveoApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    eu = maveo_config.Region.EU
    configs = dict(maveo_config._CONFIGS)
    # Port 9 (discard) is closed on the test host: the connection is refused.
    configs[eu] = dataclasses.replace(
        configs[eu], cognito_endpoint_url="http://127.0.0.1:9"
    )
    monkeypatch.setattr(maveo_config, "_CONFIGS", configs)

    result = await add_entry_via_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_no_network_at_startup_is_retried(
    hass: HomeAssistant, cloud: FakeMaveoApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    eu = maveo_config.Region.EU
    configs = dict(maveo_config._CONFIGS)
    configs[eu] = dataclasses.replace(
        configs[eu], cognito_endpoint_url="http://127.0.0.1:9"
    )
    monkeypatch.setattr(maveo_config, "_CONFIGS", configs)

    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unexpected_error_is_logged(
    hass: HomeAssistant,
    cloud: FakeMaveoApi,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(*_: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(config_flow, "authenticate", broken)
    result = await add_entry_via_flow(hass)
    assert result["errors"] == {"base": "unknown"}
    assert "RuntimeError: bug" in caplog.text


async def test_same_account_twice_aborts(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    first = await add_entry_via_flow(hass)
    assert first["type"] is FlowResultType.CREATE_ENTRY

    second = await add_entry_via_flow(hass)

    assert second["type"] is FlowResultType.ABORT
    assert second["reason"] == "already_configured"


async def test_reconfigure_changes_the_region(
    hass: HomeAssistant, cloud: FakeMaveoApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    configs = dict(maveo_config._CONFIGS)
    configs[maveo_config.Region.US] = configs[maveo_config.Region.EU]
    monkeypatch.setattr(maveo_config, "_CONFIGS", configs)
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)

    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    assert form["step_id"] == "reconfigure"
    wrong = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"password": "Wrong-password-1", "region": "US"}
    )
    assert wrong["errors"] == {"base": "invalid_auth"}
    assert entry.data["region"] == "EU"

    done = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"password": PASSWORD, "region": "US"}
    )
    await hass.async_block_till_done()
    assert done["reason"] == "reconfigure_successful"
    assert entry.data["region"] == "US"
    assert entry.data["password"] == PASSWORD
    assert entry.data["refresh_token"]
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "schema",
    [
        config_flow.STEP_USER_SCHEMA,
        config_flow._reconfigure_schema("EU"),
        config_flow.STEP_REAUTH_SCHEMA,
    ],
    ids=["user", "reconfigure", "reauth"],
)
def test_password_is_masked(schema: Any) -> None:
    field = schema.schema["password"]
    assert isinstance(field, TextSelector)
    assert field.config["type"] == TextSelectorType.PASSWORD
