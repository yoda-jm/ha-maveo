"""Door travel times, openings, and quick polls while the door moves.

Adapted from the tests Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo/pull/3.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import coordinator as maveo_coordinator
from custom_components.maveo.api.iot import (
    DOOR_CLOSED,
    DOOR_CLOSING,
    DOOR_OPEN,
    DOOR_OPENING,
    DOOR_STOPPED,
)
from custom_components.maveo.const import DEVICE_POLL_INTERVAL
from custom_components.maveo.door import Direction, DoorTracker, Origin, Travel

from .fakes import FakeStick

T0 = datetime(2026, 1, 1, tzinfo=UTC)
COVER = "cover.garage_garage_door"
OPENING = "sensor.garage_opening_time"
CLOSING = "sensor.garage_closing_time"
OPENINGS = "sensor.garage_openings"
ORIGIN = "sensor.garage_last_move_started_by"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


ACK = {"StoA_g_r": 1}
OPEN = {"AtoS_g": 1}
CLOSE = {"AtoS_g": 2}
ASK = {"AtoS_s": 0}


def follow(*events: tuple[float, dict[str, int]]) -> DoorTracker:
    """A door closed at first, then the messages sent (AtoS) and received (StoA)."""
    tracker = DoorTracker()
    for seconds, message in ((0, {"StoA_s": DOOR_CLOSED}), *events):
        if any(key.startswith("AtoS") for key in message):
            tracker.sent(message, at(seconds))
        else:
            tracker.received(message, at(seconds))
    return tracker


def door(position: int) -> dict[str, int]:
    return {"StoA_s": position}


@pytest.mark.parametrize(
    ("before", "origin"),
    [
        ([(10, OPEN), (10.3, ACK)], Origin.HOME_ASSISTANT),
        ([(10.3, ACK)], Origin.CLOUD),
        ([], Origin.LOCAL),
        # Another client's command that did not start this movement.
        ([(3, ACK)], Origin.LOCAL),
        # Home Assistant stopped a door at rest: its own acknowledgement.
        ([(10, {"AtoS_g": 0}), (10.3, ACK)], Origin.LOCAL),
        # Home Assistant asked for the other direction.
        ([(9, CLOSE), (9.3, ACK), (10.3, ACK)], Origin.CLOUD),
    ],
)
def test_full_travel_is_timed_whatever_started_it(
    before: list[tuple[float, dict[str, int]]], origin: Origin
) -> None:
    tracker = follow(*before, (10.7, door(DOOR_OPENING)), (23.5, door(DOOR_OPEN)))
    assert tracker.travels == {Direction.OPEN: Travel(Direction.OPEN, 13)}
    assert tracker.origin is origin


def test_start_found_by_a_poll_is_timed_from_the_command() -> None:
    tracker = follow(
        (10, OPEN), (12, ASK), (12.1, door(DOOR_OPENING)), (24, door(DOOR_OPEN))
    )
    assert tracker.travels[Direction.OPEN].seconds == 14
    assert tracker.origin is Origin.HOME_ASSISTANT


@pytest.mark.parametrize(
    "events",
    [
        # A poll found the door moving: it may have started long before.
        [(12, ASK), (12.1, door(DOOR_OPENING)), (20, door(DOOR_OPEN))],
        # The whole travel was missed, with an old command.
        [(10, OPEN), (600, ASK), (600.1, door(DOOR_OPEN))],
        # Stopped on the way.
        [
            (2, door(DOOR_OPENING)),
            (4, door(DOOR_STOPPED)),
            (6, door(DOOR_OPENING)),
            (16, door(DOOR_OPEN)),
        ],
        # Turned round twice on the way.
        [
            (2, door(DOOR_OPENING)),
            (9, door(DOOR_CLOSING)),
            (11, door(DOOR_OPENING)),
            (17, door(DOOR_OPEN)),
        ],
        # The last command went the other way.
        [(10, CLOSE), (12, ASK), (12.1, door(DOOR_OPENING)), (24, door(DOOR_OPEN))],
    ],
)
def test_other_travels_count_but_are_not_timed(
    events: list[tuple[float, dict[str, int]]],
) -> None:
    assert follow(*events).travels == {Direction.OPEN: Travel(Direction.OPEN, None)}


def test_origin_is_unknown_when_the_start_was_missed() -> None:
    assert follow((12, ASK), (12.1, door(DOOR_OPENING))).origin is None
    assert follow((12, ASK), (12.1, door(DOOR_OPEN))).origin is None


def test_first_position_is_not_a_travel() -> None:
    assert follow().travels == {}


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
    monkeypatch.setattr(maveo_coordinator, "_AFTER_COMMAND_DELAY", 0)
    return clock


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None, entity_id
    return current.state


async def wait_for(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.02)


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
    assert state(hass, ORIGIN) == "home_assistant"

    # Kept across a reload, which is not a new opening.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(state(hass, OPENING)) == 6
    assert state(hass, OPENINGS) == "1"


@pytest.mark.parametrize(
    ("messages", "origin"), [([ACK], "cloud"), ([], "local")]
)
async def test_travel_started_elsewhere(
    hass: HomeAssistant,
    clock: Clock,
    entry: ConfigEntry,
    stick: FakeStick,
    messages: list[dict[str, int]],
    origin: str,
) -> None:
    """The stick publishes the travel; no poll is needed to time it."""
    assert state(hass, ORIGIN) == "unknown"
    for message in [*messages, {"StoA_s": DOOR_OPENING}]:
        await stick.publish(message)
    await wait_for(lambda: state(hass, COVER) == "opening")
    assert state(hass, ORIGIN) == origin

    clock.now += timedelta(seconds=13)
    await stick.publish({"StoA_s": DOOR_OPEN})
    await wait_for(lambda: state(hass, COVER) == "open")
    assert float(state(hass, OPENING)) == 13
    assert state(hass, OPENINGS) == "1"

    stick.replies["AtoS_s"] = {"StoA_s": DOOR_OPEN}
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, ORIGIN) == origin


async def test_start_missed_by_the_connection_is_counted_but_not_timed(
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
    assert state(hass, ORIGIN) == "unknown"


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
