"""Door travels, worked out from what passes on a stick's MQTT connection.

Adapted from the travel tracker Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo/pull/3.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from .api.iot import DOOR_CLOSED, DOOR_CLOSING, DOOR_OPEN, DOOR_OPENING, Command

# A travel that seems to take longer was not followed from start to end.
MAX_TRAVEL = timedelta(minutes=2)
# How long after a command from Home Assistant the door may start moving.
MOVE_START_WINDOW = timedelta(seconds=20)
# The stick acknowledges a command, then the door starts: 0.3 s apart on
# 16 December 2026.
_ACK_TO_START = timedelta(seconds=5)
# How long the acknowledgement of a command from Home Assistant may take.
_OWN_ACK_WINDOW = timedelta(seconds=10)


class Direction(StrEnum):
    OPEN = "open"
    CLOSE = "close"


class Origin(StrEnum):
    """What started a movement of the door."""

    HOME_ASSISTANT = "home_assistant"
    # A command the stick received from the cloud, not sent by Home Assistant.
    CLOUD = "cloud"
    # No command through the cloud: remote, wall button, auto-close...
    LOCAL = "local"


_END = {DOOR_OPEN: Direction.OPEN, DOOR_CLOSED: Direction.CLOSE}
_MOVING = {DOOR_OPENING: Direction.OPEN, DOOR_CLOSING: Direction.CLOSE}
_COMMANDS: dict[int, Direction | None] = {
    Command.GARAGE_OPEN["AtoS_g"]: Direction.OPEN,
    Command.GARAGE_CLOSE["AtoS_g"]: Direction.CLOSE,
    # Up or down, depending on where the door is.
    Command.GARAGE_VENTILATE["AtoS_g"]: None,
}


@dataclass(frozen=True)
class Move:
    """A command Home Assistant sent to move the door."""

    direction: Direction | None
    sent_at: datetime


@dataclass(frozen=True)
class Travel:
    """The door reached an end position; `seconds` is None if not timed."""

    direction: Direction
    seconds: int | None


class DoorTracker:
    """Turns the messages to and from a stick into travels and their origin.

    The stick publishes each change of door state at once, so a full travel is
    timed from the message that says the door moves, whatever started it. When
    that message was missed and a poll found the door moving, the start is up
    to one poll old: the travel is then timed from the command if Home
    Assistant sent one, and not timed otherwise. A door that starts part-way
    is not timed either: it would hide a door that slows down.

    The stick acknowledges each command (StoA_g_r) to everyone who listens,
    without saying who sent it. An acknowledgement that answers no command of
    Home Assistant therefore tells that another client used the cloud.
    """

    def __init__(self) -> None:
        # What started the last movement, once one was seen.
        self.origin: Origin | None = None
        self.seen_moving = False
        # The last travel in each direction.
        self.travels: dict[Direction, Travel] = {}
        self.last_move: Move | None = None
        self._position: int | None = None
        # Where the door last rested; None if it turned round on the way.
        self._rest: int | None = None
        self._started_at: datetime | None = None
        self._status_asked = False
        self._own_acks: list[datetime] = []
        self._cloud_ack: datetime | None = None

    def sent(self, command: Mapping[str, Any], now: datetime) -> None:
        """Home Assistant sends this command."""
        if "AtoS_s" in command:
            self._status_asked = True
        if "AtoS_g" not in command:
            return
        self._own_acks.append(now)
        value = command["AtoS_g"]
        if value in _COMMANDS:
            direction = _COMMANDS[value]
            # A second press while the door moves must not restart the clock.
            position = self._position
            moving = _MOVING.get(position) if position is not None else None
            if direction is None or moving is not direction:
                self.last_move = Move(direction, now)

    def received(self, message: Mapping[str, Any], now: datetime) -> None:
        """The stick published this message."""
        if "StoA_g_r" in message:
            self._own_acks = [t for t in self._own_acks if now - t <= _OWN_ACK_WINDOW]
            if self._own_acks:
                self._own_acks.pop(0)
            else:
                self._cloud_ack = now
        if message.get("StoA_s") is not None:
            asked, self._status_asked = self._status_asked, False
            self._moved_to(message["StoA_s"], now, asked)

    def _moved_to(self, position: int, now: datetime, asked: bool) -> None:
        if position == self._position:
            return
        previous, self._position = self._position, position
        if (moving := _MOVING.get(position)) is not None:
            if previous in _MOVING:
                self._rest = None
            self._started_at = None if asked or previous is None else now
            self.origin = self._find_origin(moving, now)
            self.seen_moving = True
            return

        start, self._rest = self._rest, position
        started_at, self._started_at = self._started_at, None
        if previous is not None and previous not in _MOVING:
            # The whole movement was missed.
            self.origin = None
            self.seen_moving = True
        direction = _END.get(position)
        if direction is None or previous is None:
            return
        seconds = None
        if start in _END and _END[start] is not direction:
            move = self.last_move
            if started_at is None and move is not None and move.direction is direction:
                started_at = move.sent_at
            if started_at is not None and now - started_at <= MAX_TRAVEL:
                seconds = round((now - started_at).total_seconds())
        self.travels[direction] = Travel(direction, seconds)

    def _find_origin(self, moving: Direction, now: datetime) -> Origin | None:
        """What started the movement seen now; None if it cannot be told."""
        move = self.last_move
        ack, self._cloud_ack = self._cloud_ack, None
        if (
            move is not None
            and move.direction in (moving, None)
            and now - move.sent_at <= MOVE_START_WINDOW
        ):
            return Origin.HOME_ASSISTANT
        if self._started_at is None:
            # Found by a poll: an acknowledgement may have been missed too.
            return None
        if ack is not None and now - ack <= _ACK_TO_START:
            return Origin.CLOUD
        return Origin.LOCAL
