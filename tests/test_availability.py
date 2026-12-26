"""Availability when the stick or AWS IoT misbehaves (issues #4, #7, #14, #15).

A poll without a door status keeps the last known state; the device shows
offline only after _MISSED_POLLS_BEFORE_OFFLINE polls in a row (#14).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo.const import DEVICE_POLL_INTERVAL
from custom_components.maveo.coordinator import _MISSED_POLLS_BEFORE_OFFLINE

from .conftest import add_entry_via_flow
from .fakes import HT_SENSOR_REPLY, FakeMaveoApi, FakeStick

COVER = "cover.garage_garage_door"
CONNECTIVITY = "binary_sensor.garage_cloud_connectivity"


async def next_poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=DEVICE_POLL_INTERVAL + 1)
    )
    # Scheduled coordinator refreshes run as background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None
    return current.state


type Fault = Callable[[FakeStick], Awaitable[None]]


async def _unreachable(stick: FakeStick) -> None:
    stick.reachable = False
    await stick.disconnect()


async def _refused(stick: FakeStick) -> None:
    stick.connack_code = 5  # not authorized
    await stick.disconnect()


async def _silent(stick: FakeStick) -> None:
    """Keeps the connection but never answers the status (issue #15)."""
    del stick.replies["AtoS_s"]


@pytest.mark.parametrize("fault", [_unreachable, _refused, _silent])
async def test_missed_polls_keep_last_state_then_go_offline(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick, fault: Fault
) -> None:
    assert state(hass, COVER) == "closed"

    await fault(stick)
    for _ in range(_MISSED_POLLS_BEFORE_OFFLINE - 1):
        await next_poll(hass)
        assert state(hass, COVER) == "closed"
        assert state(hass, CONNECTIVITY) == "on"
        assert state(hass, "sensor.garage_firmware") == "1.2.0"

    await next_poll(hass)
    assert state(hass, COVER) == "unavailable"
    assert state(hass, CONNECTIVITY) == "off"


async def test_recovery_after_going_offline(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    await _unreachable(stick)
    for _ in range(_MISSED_POLLS_BEFORE_OFFLINE):
        await next_poll(hass)
    assert state(hass, COVER) == "unavailable"

    stick.reachable = True
    stick.replies["AtoS_s"] = {"StoA_s": 3}
    await next_poll(hass)
    assert state(hass, COVER) == "open"
    assert state(hass, CONNECTIVITY) == "on"


async def test_one_answered_poll_resets_the_count(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    for _ in range(2):
        await _unreachable(stick)
        for _ in range(_MISSED_POLLS_BEFORE_OFFLINE - 1):
            await next_poll(hass)
        stick.reachable = True
        await next_poll(hass)
        assert state(hass, COVER) == "closed"


async def test_unreachable_at_startup_is_unavailable(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    """With no state known yet, there is nothing to keep."""
    stick.reachable = False
    await add_entry_via_flow(hass)

    assert state(hass, COVER) == "unavailable"
    assert state(hass, CONNECTIVITY) == "off"


async def test_unanswered_read_keeps_its_last_value(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    del stick.replies["AtoS_v"]
    stick.replies["AtoS_l_r"] = {"StoA_l_r": 0}
    await next_poll(hass)

    assert state(hass, "sensor.garage_firmware") == "1.2.0"
    # The values that were answered are updated as usual.
    assert state(hass, "light.garage_light") == "off"


async def test_unpaired_indoor_sensor_drops_its_readings(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    stick.ht_sensor = dict(HT_SENSOR_REPLY)
    await add_entry_via_flow(hass)
    assert state(hass, "sensor.garage_indoor_temperature") == "21.5"

    stick.ht_sensor = None
    await next_poll(hass)

    assert state(hass, "sensor.garage_indoor_sensor") == "not_paired"
    assert state(hass, "sensor.garage_indoor_temperature") == "unavailable"
    sensor = hass.states.get("sensor.garage_indoor_sensor")
    assert sensor is not None
    assert "temperature" not in sensor.attributes


@pytest.mark.parametrize("fault", [_unreachable, _silent])
async def test_outage_is_logged_once_each_way(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    caplog: pytest.LogCaptureFixture,
    fault: Fault,
) -> None:
    """Adapted from Mark Wallsgrove's fork, which logs changes only."""
    status = stick.replies["AtoS_s"]
    caplog.clear()
    await fault(stick)
    for _ in range(_MISSED_POLLS_BEFORE_OFFLINE + 3):
        await next_poll(hass)
    stick.reachable = True
    stick.replies["AtoS_s"] = status
    for _ in range(2):
        await next_poll(hass)

    messages = [
        (r.levelname, r.getMessage())
        for r in caplog.records
        if r.name.startswith("custom_components.maveo") and r.levelname != "DEBUG"
    ]
    assert [level for level, _ in messages] == ["WARNING", "INFO"], messages
    assert "does not answer" in messages[0][1]
    assert "answers again" in messages[1][1]


async def test_device_page_shows_firmware_and_serial(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    def details() -> tuple[str | None, str | None]:
        (device,) = dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        return device.sw_version, device.serial_number

    assert details() == ("1.2.0", "SN0001")
    stick.replies["AtoS_v"] = {"StoA_v": "1.3.0"}
    await next_poll(hass)
    assert details() == ("1.3.0", "SN0001")
