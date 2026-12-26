"""Sticks that join or leave the account while Home Assistant runs.

Adapted from the tests Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo/pull/2.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import async_remove_config_entry_device
from custom_components.maveo.const import ACCOUNT_POLL_INTERVAL, DOMAIN

from .conftest import add_entry_via_flow
from .fakes import DEVICE_ID, FakeMaveoApi

SECOND = {"id": "2002", "name": "Shed", "devicetype": 1}


async def account_polls(hass: HomeAssistant, count: int = 1) -> None:
    for _ in range(count):
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=ACCOUNT_POLL_INTERVAL + 1)
        )
        await hass.async_block_till_done(wait_background_tasks=True)


def loaded_sticks(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    return set(entry.runtime_data.devices)


async def test_new_stick_is_added(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    cloud.devices.append(dict(SECOND))
    await account_polls(hass)

    assert loaded_sticks(hass, entry) == {DEVICE_ID, "2002"}
    door = hass.states.get("cover.shed_garage_door")
    assert door is not None
    assert door.state == "closed"


async def test_first_stick_of_an_empty_account_is_added(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    devices = list(cloud.devices)
    cloud.devices.clear()
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    # Nothing else renews the credentials of an account without a stick.
    auth = entry.runtime_data.session.auth
    auth.expiration = datetime.now(UTC)

    cloud.devices.extend(devices)
    await account_polls(hass)

    assert loaded_sticks(hass, entry) == {DEVICE_ID}


async def test_stick_missing_from_one_poll_is_kept(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    devices = list(cloud.devices)
    for _ in range(2):
        cloud.devices.clear()
        await account_polls(hass)
        assert loaded_sticks(hass, entry) == {DEVICE_ID}
        cloud.devices.extend(devices)
        await account_polls(hass)


@pytest.mark.parametrize("status", [500, 503])
async def test_failed_polls_keep_the_sticks(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi, status: int
) -> None:
    cloud.fail_with = status
    await account_polls(hass, 3)

    assert entry.state is ConfigEntryState.LOADED
    assert loaded_sticks(hass, entry) == {DEVICE_ID}


async def test_stick_missing_twice_is_removed(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    registry = dr.async_get(hass)
    assert len(dr.async_entries_for_config_entry(registry, entry.entry_id)) == 1

    cloud.devices.clear()
    await account_polls(hass, 2)

    assert loaded_sticks(hass, entry) == set()
    assert not dr.async_entries_for_config_entry(registry, entry.entry_id)


async def test_stick_gone_while_stopped_can_be_deleted(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), entry.entry_id
    )
    assert device is not None
    assert not await async_remove_config_entry_device(hass, entry, device)

    cloud.devices.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await async_remove_config_entry_device(hass, entry, device)
