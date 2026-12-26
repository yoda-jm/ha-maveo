"""Door states the stick publishes on its own, in the middle of a poll.

The stick sends StoA_s at each change of door state, without a request
(seen live on 2026-12-16). The protocol has no request id, so a reply is
matched to its request by its key: AtoS_v is answered by StoA_v, and so on.
"""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant

from .conftest import add_entry_via_flow
from .fakes import FakeMaveoApi, FakeStick

pytestmark = pytest.mark.usefixtures("all_entities_enabled")


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None
    return current.state


@pytest.mark.parametrize(
    "before", ["AtoS_v", "AtoS_l_r", "AtoS_ttc_r", "AtoS_wifi_ap", "AtoS_gps_req"]
)
async def test_pushed_door_state_does_not_shift_replies(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick, before: str
) -> None:
    """The door starts opening while the poll is reading other values."""
    stick.pushes[before] = [{"StoA_s": 1}]
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_firmware") == "1.2.0"
    assert state(hass, "light.garage_light") == "on"
    assert state(hass, "sensor.garage_time_to_close") == "5"
    assert state(hass, "sensor.garage_wifi_signal") == "-61"
    location = hass.states.get("device_tracker.garage_location")
    assert location is not None
    assert location.attributes["latitude"] == 51.5
    # The pushed state is the newest one: the door is now opening.
    assert state(hass, "cover.garage_garage_door") == "opening"


@pytest.mark.parametrize(
    ("before", "light"),
    [
        # Pushed just before the light reply: the reply is newer and wins.
        ("AtoS_l_r", "on"),
        # The light goes off after its reply: the pushed state is newer.
        ("AtoS_ttc_r", "off"),
    ],
)
async def test_pushed_light_state_latest_wins(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick, before: str, light: str
) -> None:
    """The light reports its own changes (StoA_l_r), like the door does."""
    stick.pushes[before] = [{"StoA_l_r": 0}]
    await add_entry_via_flow(hass)

    assert state(hass, "light.garage_light") == light
    assert state(hass, "sensor.garage_time_to_close") == "5"
    assert state(hass, "sensor.garage_firmware") == "1.2.0"


async def test_unanswered_request_only_loses_its_value(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    """After 3 s without its reply, the poll moves on to the next request."""
    del stick.replies["AtoS_v"]
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_firmware") == "unknown"
    assert state(hass, "light.garage_light") == "on"
    assert state(hass, "sensor.garage_time_to_close") == "5"
    assert state(hass, "sensor.garage_wifi_signal") == "-61"
    assert state(hass, "cover.garage_garage_door") == "closed"


async def test_late_reply_is_still_stored(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    """A reply that comes after its request timed out is kept by its key."""
    del stick.replies["AtoS_v"]
    stick.pushes["AtoS_l_r"] = [{"StoA_v": "1.2.0"}]
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_firmware") == "1.2.0"
    assert state(hass, "light.garage_light") == "on"
