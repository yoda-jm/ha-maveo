"""Availability when the stick or AWS IoT misbehaves (issues #4, #7, #14, #15)."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo.const import DEVICE_POLL_INTERVAL

from .conftest import add_entry_via_flow
from .fakes import FakeMaveoApi, FakeStick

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


async def test_unreachable_stick_then_recovery(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    assert state(hass, COVER) == "closed"

    stick.reachable = False
    await next_poll(hass)
    assert state(hass, COVER) == "unavailable"
    assert state(hass, CONNECTIVITY) == "off"

    stick.reachable = True
    await next_poll(hass)
    assert state(hass, COVER) == "closed"
    assert state(hass, CONNECTIVITY) == "on"


async def test_refused_mqtt_connection_is_unavailable(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    stick.connack_code = 5  # not authorized
    await next_poll(hass)

    assert state(hass, COVER) == "unavailable"


async def test_silent_stick_is_unavailable(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """A stick that accepts the connection but never answers the status.

    Issue #15 describes a stick that only answers ~20 s after connect.
    """
    del stick.replies["AtoS_s"]
    await next_poll(hass)

    assert state(hass, COVER) == "unavailable"


async def test_stopped_door_is_unknown(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    """Current behaviour from issue #14: a stopped door has no open/closed state."""
    stick.replies["AtoS_s"] = {"StoA_s": 0}
    await add_entry_via_flow(hass)

    cover = hass.states.get(COVER)
    assert cover is not None
    assert cover.state == "unknown"
    assert cover.attributes["position_name"] == "Stopped"
