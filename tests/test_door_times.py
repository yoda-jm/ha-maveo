"""Door travel times, openings, and quick polls while the door moves.

Adapted from the tests Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo/pull/3.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import coordinator as maveo_coordinator
from custom_components.maveo import sensor as maveo_sensor
from custom_components.maveo.api.iot import (
    DOOR_CLOSED,
    DOOR_CLOSING,
    DOOR_OPEN,
    DOOR_OPENING,
    DOOR_STOPPED,
)
from custom_components.maveo.const import DEVICE_POLL_INTERVAL
from custom_components.maveo.door import Direction, DoorTracker, Move, Travel

from .fakes import FakeStick

T0 = datetime(2026, 1, 1, tzinfo=UTC)
COVER = "cover.garage_garage_door"
OPENING = "sensor.garage_opening_time"
CLOSING = "sensor.garage_closing_time"
OPENINGS = "sensor.garage_openings"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def last_travel(positions: list[tuple[int, float]], move: Move | None) -> Travel | None:
    tracker = DoorTracker()
    travel = None
    for position, seconds in positions:
        travel = tracker.update(position, at(seconds), move)
    return travel


def test_full_travel_from_a_command_is_timed() -> None:
    positions = [(DOOR_CLOSED, 0), (DOOR_OPENING, 12), (DOOR_OPEN, 28.3)]
    move = Move(Direction.OPEN, at(10))
    assert last_travel(positions, move) == Travel(Direction.OPEN, 18)


@pytest.mark.parametrize(
    ("positions", "move"),
    [
        # Wall button: no command.
        ([(DOOR_CLOSED, 0), (DOOR_OPENING, 12), (DOOR_OPEN, 28)], None),
        # Stopped on the way.
        (
            [(DOOR_CLOSED, 0), (DOOR_OPENING, 2), (DOOR_STOPPED, 4), (DOOR_OPEN, 20)],
            Move(Direction.OPEN, at(10)),
        ),
        # An old command, then the wall button.
        ([(DOOR_CLOSED, 0), (DOOR_OPEN, 600)], Move(Direction.OPEN, at(10))),
        # The last command went the other way.
        ([(DOOR_CLOSED, 0), (DOOR_OPEN, 30)], Move(Direction.CLOSE, at(10))),
    ],
)
def test_other_travels_count_but_are_not_timed(
    positions: list[tuple[int, float]], move: Move | None
) -> None:
    assert last_travel(positions, move) == Travel(Direction.OPEN, None)


def test_first_position_is_not_a_travel() -> None:
    assert last_travel([(DOOR_OPEN, 0)], None) is None


class Clock:
    """The time the integration reads.

    freezegun would also stop the event loop's clock, and with it the
    timeouts of the stick's connection.
    """

    def __init__(self) -> None:
        self.now = T0

    def utcnow(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(maveo_coordinator, "dt_util", clock)
    monkeypatch.setattr(maveo_sensor, "dt_util", clock)
    monkeypatch.setattr(maveo_coordinator, "_AFTER_COMMAND_DELAY", 0)
    return clock


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None, entity_id
    return current.state


def status_reads(stick: FakeStick) -> int:
    return sum("AtoS_s" in c for c in stick.commands)


async def tick(
    hass: HomeAssistant, clock: Clock, seconds: float = 2
) -> None:
    """Run the timers due within `seconds` (they have up to 0.5 s of jitter)."""
    clock.now += timedelta(seconds=seconds)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds + 0.6))
    await hass.async_block_till_done(wait_background_tasks=True)


async def move(
    hass: HomeAssistant,
    clock: Clock,
    stick: FakeStick,
    service: str,
    positions: list[int],
) -> None:
    """Send a command; the door then takes `positions`, 2 s apart."""
    stick.replies["AtoS_s"] = {"StoA_s": positions[0]}
    await hass.services.async_call(
        "cover", service, {"entity_id": COVER}, blocking=True
    )
    for position in positions[1:]:
        stick.replies["AtoS_s"] = {"StoA_s": position}
        await tick(hass, clock)


async def test_travels_from_home_assistant(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
) -> None:
    assert state(hass, OPENING) == "unknown"
    assert state(hass, OPENINGS) == "0"

    await move(hass, clock, stick, "open_cover", [DOOR_OPENING] * 3 + [DOOR_OPEN])
    assert state(hass, COVER) == "open"
    await move(hass, clock, stick, "close_cover", [DOOR_CLOSING] * 5 + [DOOR_CLOSED])
    assert state(hass, COVER) == "closed"

    assert float(state(hass, OPENING)) == 6
    assert float(state(hass, CLOSING)) == 10
    assert state(hass, OPENINGS) == "1"

    # Kept across a reload, which is not a new opening.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(state(hass, OPENING)) == 6
    assert state(hass, OPENINGS) == "1"


async def test_wall_button_is_counted_but_not_timed(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
) -> None:
    stick.replies["AtoS_s"] = {"StoA_s": DOOR_OPENING}
    await tick(hass, clock, DEVICE_POLL_INTERVAL + 1)
    assert state(hass, COVER) == "opening"
    stick.replies["AtoS_s"] = {"StoA_s": DOOR_OPEN}
    await tick(hass, clock)

    assert state(hass, COVER) == "open"
    assert state(hass, OPENINGS) == "1"
    assert state(hass, OPENING) == "unknown"


async def test_quick_polls_read_only_the_door_and_stop_with_it(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
) -> None:
    stick.commands.clear()
    await move(hass, clock, stick, "open_cover", [DOOR_OPENING, DOOR_OPENING, DOOR_OPEN])
    assert stick.commands == [{"AtoS_g": 1}] + [{"AtoS_s": 0}] * 3
    assert state(hass, "light.garage_light") == "on"

    for _ in range(10):
        await tick(hass, clock)
    assert status_reads(stick) == 3


@pytest.mark.parametrize("position", [DOOR_CLOSED, DOOR_OPENING])
async def test_quick_polls_end_when_the_door_does_not(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
    position: int,
) -> None:
    """A door that ignores the command, or a stick stuck on "opening"."""
    await move(hass, clock, stick, "open_cover", [position] * 65)
    reads = status_reads(stick)
    for _ in range(10):
        await tick(hass, clock)
    assert status_reads(stick) <= reads + 1


async def test_missed_quick_poll_keeps_the_state(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
) -> None:
    await move(hass, clock, stick, "open_cover", [DOOR_OPENING])
    await stick.disconnect()
    stick.reachable = False
    await tick(hass, clock)
    assert state(hass, COVER) == "opening"

    stick.reachable = True
    stick.replies["AtoS_s"] = {"StoA_s": DOOR_OPEN}
    await tick(hass, clock, DEVICE_POLL_INTERVAL + 1)
    assert state(hass, COVER) == "open"


async def test_light_command_while_the_door_moves_reads_the_light(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
) -> None:
    await move(hass, clock, stick, "open_cover", [DOOR_OPENING])
    stick.replies["AtoS_l_r"] = {"StoA_l_r": 0}
    await hass.services.async_call(
        "light", "turn_off", {"entity_id": "light.garage_light"}, blocking=True
    )
    await hass.async_block_till_done()
    assert state(hass, "light.garage_light") == "off"
