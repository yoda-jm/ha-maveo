"""Door travels, worked out from the door positions a stick reports.

Adapted from the travel tracker Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo/pull/3.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from .api.iot import DOOR_CLOSED, DOOR_CLOSING, DOOR_OPEN, DOOR_OPENING

# A travel that seems to take longer was not followed from start to end.
MAX_TRAVEL = timedelta(minutes=2)


class Direction(StrEnum):
    OPEN = "open"
    CLOSE = "close"


_END = {DOOR_OPEN: Direction.OPEN, DOOR_CLOSED: Direction.CLOSE}


@dataclass(frozen=True)
class Move:
    """An open or close command sent to the door."""

    direction: Direction
    sent_at: datetime


@dataclass(frozen=True)
class Travel:
    """The door reached an end position; `seconds` is None if not timed."""

    direction: Direction
    seconds: int | None


class DoorTracker:
    """Turns door positions into travels.

    Only a full travel started by a command is timed. A door moved by a remote
    or the wall button can be seen up to one poll late, and a door that starts
    part-way takes less time: either would hide a door that slows down.
    """

    def __init__(self) -> None:
        self._position: int | None = None
        # Where the door last rested.
        self._rest: int | None = None

    def update(
        self, position: int | None, now: datetime, move: Move | None
    ) -> Travel | None:
        """Record a position; returns the travel that ends with it, if any."""
        if position is None or position == self._position:
            return None
        previous, self._position = self._position, position
        if position in (DOOR_OPENING, DOOR_CLOSING):
            return None
        start, self._rest = self._rest, position
        direction = _END.get(position)
        if direction is None or previous is None:
            return None

        seconds = None
        if (
            move is not None
            and move.direction is direction
            and start in _END
            and _END[start] is not direction
            and (elapsed := now - move.sent_at) <= MAX_TRAVEL
        ):
            seconds = round(elapsed.total_seconds())
        return Travel(direction, seconds)
