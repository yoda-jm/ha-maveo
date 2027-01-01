"""Diagnostics download, with credentials, location and network redacted.

Adapted from the test Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/yoda-jm/ha-maveo/pull/17.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.maveo.const import DOMAIN, GUEST_POLL_INTERVAL
from custom_components.maveo.coordinator import _MISSED_POLLS_BEFORE_OFFLINE

from .conftest import add_entry_via_flow
from .fakes import DEVICE_ID, EMAIL, PASSWORD, FakeMaveoApi, FakeStick

GUEST = {
    "userid": "guest-0001",
    "token": "guest-secret",
    "rights": "0",
    "ttl": "4102444800",
    "nametag1": "Alice's phone",
    "nametag2": "Android",
    "nametag3": "fr",
}


async def diagnostics(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> dict[str, Any]:
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    return await get_diagnostics_for_config_entry(hass, hass_client, entry)


async def test_diagnostics_redact_secrets(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    cloud: FakeMaveoApi,
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    identity_id = entry.runtime_data.session.auth.identity_id

    diag = await diagnostics(hass, hass_client)

    text = json.dumps(diag)
    for secret in (
        EMAIL,
        PASSWORD,
        identity_id,
        entry.data["refresh_token"],
        "guest-0001",
        "guest-secret",
        "Alice's phone",
        "SN0001",
        "51.5",
        "192.168.0.50",
        "aa:bb",
    ):
        assert secret not in text

    device = diag["devices"][DEVICE_ID]
    assert device["device"]["name"] == "Garage"
    assert device["state"]["last_update_success"] is True
    assert device["state"]["last_error"] is None
    assert device["last_mqtt_error"] is None
    assert device["missed_polls"] == 0
    assert device["state"]["data"]["door_position"] == 4
    assert device["state"]["data"]["is_bluefi"] is False
    assert device["guests"]["data"][0]["user_id"] == REDACTED
    assert diag["entry"]["region"] == "EU"
    assert diag["credentials_expire_at"]


async def test_diagnostics_show_why_a_stick_is_unavailable(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    cloud: FakeMaveoApi,
    stick: FakeStick,
) -> None:
    """What a user can attach to an issue when the cloud fails."""
    await add_entry_via_flow(hass)
    stick.reachable = False
    await stick.disconnect()
    cloud.fail_with = 503
    # The device shows offline after a few polls in a row without an answer.
    now = dt_util.utcnow()
    for poll in range(1, _MISSED_POLLS_BEFORE_OFFLINE + 1):
        async_fire_time_changed(
            hass, now + timedelta(seconds=poll * (GUEST_POLL_INTERVAL + 1))
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    diag = await diagnostics(hass, hass_client)

    device = diag["devices"][DEVICE_ID]
    assert device["state"]["data"]["online"] is False
    assert device["missed_polls"] >= _MISSED_POLLS_BEFORE_OFFLINE
    assert "503" in device["last_mqtt_error"]
    assert device["guests"]["last_update_success"] is False
    assert "HTTP 503" in device["guests"]["last_error"]
    assert "guest-secret" not in json.dumps(diag)
    assert EMAIL not in json.dumps(diag)
