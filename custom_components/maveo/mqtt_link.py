"""One MQTT connection per stick, kept open between polls (#15).

AWS IoT only accepts the stick's own id as MQTT client id, so every
connection from Home Assistant displaces the stick's session, and the stick
then takes about 20 s to come back (measured in #15). Reconnecting at every
poll, every 30 s, kept the stick off the cloud most of the time. The link
connects once and reuses the connection for every poll and command.

A lock serializes the exchanges on the link: a command and a poll used to
open two connections with the same client id, and the second cut the first.

When the broker closes a connection soon after it opened (most likely the
stick displacing it in turn), the next connection waits, longer each time,
so the two never fight over the client id at the poll rate.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .auth import AuthResult
from .config import Config
from .iot import MaveoIoTClient

_LOGGER = logging.getLogger(__name__)

# A connection the broker closes within this time counts as displaced.
SHORT_LIVED_CONNECTION = 120.0
# Wait before reconnecting after a displaced connection: doubles each time,
# from FIRST_RECONNECT_DELAY up to MAX_RECONNECT_DELAY.
FIRST_RECONNECT_DELAY = 30.0
MAX_RECONNECT_DELAY = 300.0


class ReconnectDeferred(Exception):
    """The link waits before connecting again."""


class MqttLink:
    """The MQTT connection of one stick, shared by its polls and commands."""

    def __init__(self, device_id: str) -> None:
        self.device_id = device_id
        # Held for a whole exchange (a poll, or a command), never across two.
        self.lock = asyncio.Lock()
        self._iot: MaveoIoTClient | None = None
        self._connected_at = 0.0
        self._delay = 0.0
        self._reconnect_at = 0.0
        # Connections opened so far; shown in diagnostics.
        self.connections = 0

    @property
    def is_open(self) -> bool:
        return self._iot is not None and self._iot.connected

    @property
    def reconnect_in(self) -> float:
        """Seconds left before the link may connect again (0 = now)."""
        return max(0.0, self._reconnect_at - time.monotonic())

    async def acquire(
        self, auth: AuthResult, config: Config, *, now: bool = False
    ) -> tuple[MaveoIoTClient, bool]:
        """Return the open connection, connecting first if there is none.

        The second value is True for a new connection, to which the stick
        may not answer for about 20 s. Raises ReconnectDeferred while a
        displaced connection's delay runs, unless `now` is set (a command
        from the user does not wait). Call with the lock held.
        """
        if self._iot is not None and not self._iot.connected:
            await self._closed_by_broker()
        if self._iot is not None:
            return self._iot, False

        if not now and (wait := self.reconnect_in) > 0:
            raise ReconnectDeferred(
                f"connection to {self.device_id} closed by the broker soon after "
                f"it opened; reconnecting in {wait:.0f} s"
            )

        iot = MaveoIoTClient(auth, config, self.device_id)
        try:
            await iot.connect()
            await iot.subscribe()
        except BaseException:
            await iot.close()
            raise
        self._iot = iot
        self._connected_at = time.monotonic()
        self.connections += 1
        _LOGGER.debug("MQTT connection %d to %s open", self.connections, self.device_id)
        return iot, True

    async def drop(self) -> None:
        """Close the connection after an error; the next exchange reconnects."""
        if self._iot is not None and not self._iot.connected:
            await self._closed_by_broker()
            return
        await self.close()

    async def close(self) -> None:
        iot, self._iot = self._iot, None
        if iot is not None:
            await iot.close()

    async def _closed_by_broker(self) -> None:
        lived = time.monotonic() - self._connected_at
        if lived < SHORT_LIVED_CONNECTION:
            self._delay = min(
                max(self._delay * 2, FIRST_RECONNECT_DELAY), MAX_RECONNECT_DELAY
            )
            self._reconnect_at = time.monotonic() + self._delay
            _LOGGER.info(
                "The broker closed the MQTT connection to %s after %.0f s, "
                "probably displaced by the stick itself; waiting %.0f s "
                "before reconnecting",
                self.device_id,
                lived,
                self._delay,
            )
        else:
            self._delay = 0.0
            self._reconnect_at = 0.0
            _LOGGER.debug(
                "The broker closed the MQTT connection to %s after %.0f s",
                self.device_id,
                lived,
            )
        await self.close()
