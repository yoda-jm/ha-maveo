"""Config flow against the fake Cognito server."""

from __future__ import annotations

import dataclasses

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.maveo import config as maveo_config
from custom_components.maveo.const import DOMAIN

from .conftest import add_entry_via_flow
from .fakes import EMAIL, PASSWORD, FakeMaveoApi


async def test_user_flow_creates_entry(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    result = await add_entry_via_flow(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == EMAIL
    assert result["data"] == {"email": EMAIL, "password": PASSWORD, "region": "EU"}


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


async def test_same_account_twice_aborts(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    first = await add_entry_via_flow(hass)
    assert first["type"] is FlowResultType.CREATE_ENTRY

    second = await add_entry_via_flow(hass)

    assert second["type"] is FlowResultType.ABORT
    assert second["reason"] == "already_configured"
