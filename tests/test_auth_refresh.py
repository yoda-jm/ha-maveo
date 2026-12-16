"""Credential refresh shared by the coordinators of one account (#7, #8)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import coordinator as maveo_coordinator
from custom_components.maveo.const import DEVICE_POLL_INTERVAL, DOMAIN

from .conftest import add_entry_via_flow
from .fakes import FakeMaveoApi, FakeStick


@pytest.fixture
def logins(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each Cognito login the coordinators make; the login still runs."""
    calls: list[str] = []
    real = maveo_coordinator.authenticate

    def counting(email: str, password: str, config: object) -> object:
        calls.append(email)
        return real(email, password, config)

    monkeypatch.setattr(maveo_coordinator, "authenticate", counting)
    return calls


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


async def test_fresh_credentials_are_not_renewed(
    hass: HomeAssistant, two_stick_entry: ConfigEntry, logins: list[str]
) -> None:
    await next_poll(hass)

    assert logins == []


async def test_expiring_credentials_are_renewed_once_per_account(
    hass: HomeAssistant,
    two_stick_entry: ConfigEntry,
    stick: FakeStick,
    logins: list[str],
) -> None:
    edata = hass.data[DOMAIN][two_stick_entry.entry_id]
    assert len(edata["coordinators"]) == 2
    old_auth = edata["auth"]
    # Five minutes left: under the 10-minute margin, so the next poll renews.
    old_auth.expiration = datetime.now(UTC) + timedelta(minutes=5)

    await next_poll(hass)

    # Both coordinators poll on the same tick; only one of them logs in.
    assert len(logins) == 1
    assert edata["auth"] is not old_auth
    assert hass.states.get("cover.garage_garage_door").state == "closed"
    assert hass.states.get("cover.carport_garage_door").state == "closed"
