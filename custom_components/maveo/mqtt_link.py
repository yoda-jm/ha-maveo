"""One MQTT connection per stick, kept open between polls (#15).

The link connects once and reuses the connection for every poll and
command, instead of opening a new one every 30 s.

A lock serializes the exchanges on the link: a command and a poll used to
open two connections with the same client id, and the second cut the first.

Measured on a real stick (17 December 2026, Home Assistant integration
disabled): the stick answered every new connection within 1 s. The
connections closed after 39.9 s (code 1011) because websockets' own
WebSocket pings got no answer from AWS IoT; with those pings off
(MaveoIoTClient) and a PINGREQ every PING_INTERVAL, a connection was still
open after 3 min. Without any PINGREQ, the broker closed an idle connection
at 90.0 s (code 1005) (1.5 × the 60 s MQTT keep-alive).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from aiohttp import ClientSession

from .auth import AuthResult
from .config import Config
from .iot import MaveoIoTClient

_LOGGER = logging.getLogger(__name__)

# Seconds between two PINGREQ on an idle connection (MQTT keep-alive: 60 s).
PING_INTERVAL = 20.0


class MqttLink:
    """The MQTT connection of one stick, shared by its polls and commands."""

    def __init__(self, http: ClientSession, device_id: str) -> None:
        self._http = http
        self.device_id = device_id
        # Held for a whole exchange (a poll, a command, a ping).
        self.lock = asyncio.Lock()
        self._iot: MaveoIoTClient | None = None
        self._connected_at = 0.0
        self._pinger: asyncio.Task[None] | None = None
        # Shown in diagnostics.
        self.connections = 0
        self.last_lifetime: float | None = None

    @property
    def is_open(self) -> bool:
        return self._iot is not None and self._iot.connected

    async def acquire(
        self, auth: AuthResult, config: Config
    ) -> tuple[MaveoIoTClient, bool]:
        """Return the open connection, connecting first if there is none.

        The second value is True for a new connection, to which the stick
        may not answer for about 20 s (#15). Call with the lock held.
        """
        if self._iot is not None and not self._iot.connected:
            await self._closed_by_broker()
        if self._iot is not None:
            return self._iot, False

        iot = MaveoIoTClient(self._http, auth, config, self.device_id)
        try:
            await iot.connect()
            await iot.subscribe()
        except BaseException:
            await iot.close()
            raise
        self._iot = iot
        self._connected_at = time.monotonic()
        self.connections += 1
        if self._pinger is None or self._pinger.done():
            self._pinger = asyncio.get_running_loop().create_task(
                self._ping_loop(), name=f"maveo {self.device_id} keep-alive"
            )
        _LOGGER.debug("MQTT connection %d to %s open", self.connections, self.device_id)
        return iot, True

    async def drop(self) -> None:
        """Close the connection after an error; the next exchange reconnects."""
        if self._iot is not None and not self._iot.connected:
            await self._closed_by_broker()
            return
        await self._close_connection()

    async def close(self) -> None:
        """Close for good: stop the pings, then the connection."""
        if self._pinger is not None:
            self._pinger.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pinger
            self._pinger = None
        await self._close_connection()

    async def _close_connection(self) -> None:
        iot, self._iot = self._iot, None
        if iot is not None:
            await iot.close()

    async def _closed_by_broker(self) -> None:
        self.last_lifetime = time.monotonic() - self._connected_at
        _LOGGER.debug(
            "The broker closed the MQTT connection to %s after %.0f s; "
            "reconnecting at the next exchange",
            self.device_id,
            self.last_lifetime,
        )
        await self._close_connection()

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(PING_INTERVAL)
            if self.lock.locked():
                continue  # an exchange is running: that is activity
            async with self.lock:
                if self._iot is None or not self._iot.connected:
                    continue
                try:
                    await self._iot.send_ping()
                except Exception as err:  # noqa: BLE001 - next exchange reconnects
                    _LOGGER.debug("PINGREQ to %s failed: %s", self.device_id, err)
