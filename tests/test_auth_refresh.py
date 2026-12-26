"""Credential renewal shared by the coordinators of one account (#7, #8).

Renewal uses the Cognito refresh token and falls back to the password; the
reauth flow starts only when the password is rejected. The refresh-token
approach follows the one Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/yoda-jm/ha-maveo/pull/17.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import session as maveo_session
from custom_components.maveo.api.auth import AuthError, authenticate
from custom_components.maveo.api.auth import refresh as refresh_credentials
from custom_components.maveo.const import DEVICE_POLL_INTERVAL, DOMAIN

from .conftest import add_entry_via_flow
from .fakes import EMAIL, CognitoPool, FakeMaveoApi, FakeStick

NEW_PASSWORD = "Changed-horse-2"


@dataclass
class CognitoCalls:
    """Cognito sign-ins the coordinators make; each still reaches moto."""

    logins: list[str] = field(default_factory=list)
    refreshes: list[str] = field(default_factory=list)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> CognitoCalls:
    recorded = CognitoCalls()

    async def login(http: Any, email: str, password: str, config: Any) -> Any:
        recorded.logins.append(email)
        return await authenticate(http, email, password, config)

    async def refresh(http: Any, refresh_token: str, config: Any) -> Any:
        recorded.refreshes.append(refresh_token)
        return await refresh_credentials(http, refresh_token, config)

    monkeypatch.setattr(maveo_session, "authenticate", login)
    monkeypatch.setattr(maveo_session, "refresh", refresh)
    return recorded


async def next_poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=DEVICE_POLL_INTERVAL + 1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
async def two_stick_entry(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> ConfigEntry:
    cloud.devices.append({"id": "1002", "name": "Carport", "devicetype": 1})
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    return entry


def revoke_refresh_token(hass: HomeAssistant, entry: ConfigEntry) -> None:
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "refresh_token": "revoked-refresh-token"}
    )


def expire_soon(hass: HomeAssistant, entry: ConfigEntry) -> Any:
    """Five minutes left: under the 10-minute margin, so the next poll renews."""
    auth = entry.runtime_data.session.auth
    auth.expiration = datetime.now(UTC) + timedelta(minutes=5)
    return auth


def doors(hass: HomeAssistant) -> list[str]:
    return [
        door.state
        for entity_id in ("cover.garage_garage_door", "cover.carport_garage_door")
        if (door := hass.states.get(entity_id)) is not None
    ]


def reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_fresh_credentials_are_not_renewed(
    hass: HomeAssistant, two_stick_entry: ConfigEntry, calls: CognitoCalls
) -> None:
    await next_poll(hass)

    assert calls == CognitoCalls()


async def test_expiring_credentials_use_the_refresh_token_once(
    hass: HomeAssistant, two_stick_entry: ConfigEntry, calls: CognitoCalls
) -> None:
    old_auth = expire_soon(hass, two_stick_entry)

    await next_poll(hass)

    # Both coordinators poll on the same tick; one renews, without the password.
    assert calls.refreshes == [old_auth.refresh_token]
    assert calls.logins == []
    new_auth = two_stick_entry.runtime_data.session.auth
    assert new_auth is not old_auth
    assert new_auth.refresh_token == old_auth.refresh_token
    assert doors(hass) == ["closed", "closed"]


async def test_rejected_refresh_token_falls_back_to_the_password(
    hass: HomeAssistant, two_stick_entry: ConfigEntry, calls: CognitoCalls
) -> None:
    expire_soon(hass, two_stick_entry)
    revoke_refresh_token(hass, two_stick_entry)

    await next_poll(hass)

    assert calls.refreshes == ["revoked-refresh-token"]
    assert calls.logins == [EMAIL]
    assert two_stick_entry.data["refresh_token"] not in ("", "revoked-refresh-token")
    assert doors(hass) == ["closed", "closed"]
    assert not reauth_flows(hass)


async def test_restart_does_not_send_the_password(
    hass: HomeAssistant, two_stick_entry: ConfigEntry, calls: CognitoCalls
) -> None:
    token = two_stick_entry.data["refresh_token"]
    assert await hass.config_entries.async_reload(two_stick_entry.entry_id)
    assert calls == CognitoCalls(refreshes=[token])


async def test_entry_made_before_the_token_was_stored_gets_one(
    hass: HomeAssistant, two_stick_entry: ConfigEntry, calls: CognitoCalls
) -> None:
    data = dict(two_stick_entry.data)
    del data["refresh_token"]
    hass.config_entries.async_update_entry(two_stick_entry, data=data)

    assert await hass.config_entries.async_reload(two_stick_entry.entry_id)
    assert calls == CognitoCalls(logins=[EMAIL])
    assert two_stick_entry.data["refresh_token"]


async def test_command_with_a_rejected_password_starts_reauth(
    hass: HomeAssistant,
    two_stick_entry: ConfigEntry,
    cognito: CognitoPool,
    stick: FakeStick,
) -> None:
    expire_soon(hass, two_stick_entry)
    revoke_refresh_token(hass, two_stick_entry)
    cognito.set_password(EMAIL, NEW_PASSWORD)
    stick.commands.clear()

    with pytest.raises(HomeAssistantError, match="rejected the stored password"):
        await hass.services.async_call(
            "cover",
            "open_cover",
            {"entity_id": "cover.garage_garage_door"},
            blocking=True,
        )
    assert stick.commands == []
    await hass.async_block_till_done()
    assert len(reauth_flows(hass)) == 1


async def test_changed_password_starts_reauth(
    hass: HomeAssistant,
    two_stick_entry: ConfigEntry,
    cognito: CognitoPool,
    calls: CognitoCalls,
) -> None:
    expire_soon(hass, two_stick_entry)
    revoke_refresh_token(hass, two_stick_entry)
    cognito.set_password(EMAIL, NEW_PASSWORD)

    await next_poll(hass)
    await next_poll(hass)

    # One rejected password is enough: no coordinator and no later poll
    # retries it, which could lock the account.
    assert calls.logins == [EMAIL]
    (flow,) = reauth_flows(hass)
    assert flow["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"password": "Still-wrong-3"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"password": NEW_PASSWORD}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert two_stick_entry.data["password"] == NEW_PASSWORD
    assert two_stick_entry.state is ConfigEntryState.LOADED
    assert doors(hass) == ["closed", "closed"]


async def test_changed_password_at_startup_starts_reauth(
    hass: HomeAssistant, entry: ConfigEntry, cognito: CognitoPool
) -> None:
    cognito.set_password(EMAIL, NEW_PASSWORD)
    revoke_refresh_token(hass, entry)

    assert not await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1


@pytest.mark.parametrize(("minutes_left", "works"), [(5, True), (-1, False)])
async def test_cognito_outage_matters_only_once_the_credentials_expired(
    hass: HomeAssistant,
    two_stick_entry: ConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    minutes_left: int,
    works: bool,
) -> None:
    async def down(*_: object) -> None:
        raise AuthError("Cognito is down")

    monkeypatch.setattr(maveo_session, "refresh", down)
    session = two_stick_entry.runtime_data.session
    session.auth.expiration = datetime.now(UTC) + timedelta(minutes=minutes_left)

    if works:
        await session.async_ensure_valid_for_action()
        await next_poll(hass)
        assert doors(hass) == ["closed", "closed"]
    else:
        with pytest.raises(HomeAssistantError, match="Cognito is down"):
            await session.async_ensure_valid_for_action()
