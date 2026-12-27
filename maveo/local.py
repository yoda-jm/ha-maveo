"""Talk to a stick through an MQTT broker of the local network.

A stick whose DNS sends the Maveo server's name to a local broker connects
there and uses the same topics and messages as in the cloud. See
docs/local-mode.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from collections.abc import AsyncIterator, Mapping
from typing import Any, Self
from urllib.parse import urlsplit

from .iot import (
    Command,
    _encode_remaining_length,
    _mqtt_publish_packet,
    _mqtt_subscribe_packet,
    _parse_mqtt_packet,
)

DEFAULT_PORT = 1883
KEEP_ALIVE = 60

# Only sticks publish on these. The second one is what a stick asks the Maveo
# cloud, for instance after it connects.
RESPONSES = "rsp"
CLOUD_REQUESTS = "cloud_request"


class LocalError(Exception):
    """The local broker cannot be used."""


def parse_broker(address: str) -> tuple[str, int]:
    """Split HOST[:PORT]. An IPv6 address needs brackets: [fd00::1]:1883."""
    try:
        parts = urlsplit(f"//{address}")
        host, port = parts.hostname, parts.port
    except ValueError as e:
        raise LocalError(f"'{address}' is not HOST or HOST:PORT: {e}") from e
    if not host or parts.netloc != address or "@" in address:
        raise LocalError(f"'{address}' is not HOST or HOST:PORT")
    return host, port or DEFAULT_PORT


def _field(text: str) -> bytes:
    data = text.encode()
    return len(data).to_bytes(2, "big") + data


def _connect_packet(client_id: str, username: str | None, password: str | None) -> bytes:
    flags = 0x02  # clean session
    payload = _field(client_id)
    if username is not None:
        flags |= 0x80
        payload += _field(username)
        if password is not None:
            flags |= 0x40
            payload += _field(password)
    body = _field("MQTT") + bytes([4, flags]) + KEEP_ALIVE.to_bytes(2, "big") + payload
    return b"\x10" + _encode_remaining_length(len(body)) + body


async def _read_packet(reader: asyncio.StreamReader) -> dict[str, Any]:
    data = await reader.readexactly(1)
    length = 0
    for i in range(4):
        byte = await reader.readexactly(1)
        data += byte
        length |= (byte[0] & 0x7F) << (7 * i)
        if not byte[0] & 0x80:
            return _parse_mqtt_packet(data + await reader.readexactly(length))
    raise ConnectionError("The broker sent something that is not MQTT")


class LocalClient:
    """Plain MQTT connection to a local broker.

    It has the methods of MaveoIoTClient that the command line uses.
    `device_id` is only needed to send commands without naming a topic.
    """

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        username: str | None = None,
        password: str | None = None,
        device_id: str = "",
    ) -> None:
        self._address = (host, port)
        self._login = (username, password)
        self._device_id = device_id
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task[None]] = []
        # Messages, then None once the connection is closed.
        self._messages: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subacks: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def __aenter__(self) -> Self:
        try:
            await self._connect()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _connect(self) -> None:
        host, port = self._address
        try:
            async with asyncio.timeout(10):
                reader, self._writer = await asyncio.open_connection(host, port)
                # Not the device id: the stick may use it, and a broker cuts
                # the older of two connections that have the same client id.
                client_id = f"maveo-cli-{secrets.token_hex(4)}"
                self._writer.write(_connect_packet(client_id, *self._login))
                connack = await _read_packet(reader)
        except TimeoutError as e:
            raise LocalError(f"No answer from an MQTT broker at {host}:{port}") from e
        except (OSError, EOFError) as e:
            raise LocalError(f"Cannot connect to the broker at {host}:{port}: {e}") from e
        code = connack.get("return_code")
        if code in (4, 5):
            raise LocalError("The broker refused the user name or the password")
        if code != 0:
            raise LocalError(f"The broker refused the connection: {connack}")
        self._tasks = [
            asyncio.create_task(self._read(reader)),
            asyncio.create_task(self._keep_alive()),
        ]

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                packet = await _read_packet(reader)
                if packet["type"] == "PUBLISH":
                    self._messages.put_nowait(packet)
                elif packet["type"] == "SUBACK":
                    self._subacks.put_nowait(packet)
        except (OSError, EOFError):
            pass
        finally:
            self._messages.put_nowait(None)
            self._subacks.put_nowait(None)

    async def _keep_alive(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                await asyncio.sleep(KEEP_ALIVE / 2)
                await self._write(b"\xc0\x00")

    async def _write(self, packet: bytes) -> None:
        if self._writer is None:
            raise ConnectionError("Not connected")
        self._writer.write(packet)
        await self._writer.drain()

    async def subscribe(self, topic: str | None = None) -> dict[str, Any]:
        """Subscribe, by default to what the stick answers."""
        topic = topic or f"{self._device_id}/{RESPONSES}"
        await self._write(_mqtt_subscribe_packet(topic))
        try:
            async with asyncio.timeout(10):
                suback = await self._subacks.get()
        except TimeoutError as e:
            raise LocalError(f"The broker did not confirm the subscription to {topic}") from e
        if suback is None or suback["granted_qos"] != [0]:
            raise LocalError(f"The broker refused the subscription to {topic}")
        return suback

    async def send(self, command: Mapping[str, Any], topic: str | None = None) -> None:
        """Publish a command, to {device_id}/cmd by default."""
        topic = topic or f"{self._device_id}/cmd"
        await self._write(_mqtt_publish_packet(topic, json.dumps(command).encode()))

    async def receive(self, timeout: float = 5.0) -> dict[str, Any] | None:
        """Next message, or None if none came in time."""
        try:
            async with asyncio.timeout(timeout):
                message = await self._messages.get()
        except TimeoutError:
            return None
        if message is None:
            self._messages.put_nowait(None)  # for the next call
            raise LocalError("The broker closed the connection")
        return message

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        writer, self._writer = self._writer, None
        if writer is not None:
            with contextlib.suppress(OSError):
                writer.write(b"\xe0\x00")  # DISCONNECT
                writer.close()
                await writer.wait_closed()


def _stick_id(message: Mapping[str, Any]) -> str | None:
    """Id of the stick that published this, or None if it is not from a stick."""
    device_id, _, kind = message["topic"].partition("/")
    if kind == CLOUD_REQUESTS:
        return device_id
    data = message.get("json")
    if (
        kind == RESPONSES
        and isinstance(data, dict)
        and any(key.startswith("StoA_") for key in data)
    ):
        return device_id
    return None


async def discover(
    client: LocalClient, seconds: float
) -> AsyncIterator[tuple[str, str | None]]:
    """Yield (id, None) for each stick heard, then (id, name) once it says its name.

    A stick can only be asked something on a topic that holds its id, so the
    first message has to come from the stick.
    """
    await client.subscribe(f"+/{RESPONSES}")
    await client.subscribe(f"+/{CLOUD_REQUESTS}")
    names: dict[str, str | None] = {}
    deadline = asyncio.get_running_loop().time() + seconds
    while (left := deadline - asyncio.get_running_loop().time()) > 0:
        message = await client.receive(left)
        if message is None or (device_id := _stick_id(message)) is None:
            continue
        if device_id not in names:
            names[device_id] = None
            yield device_id, None
            await client.send(Command.NAME_READ, topic=f"{device_id}/cmd")
        data = message.get("json")
        name = data.get("StoA_name_r") if isinstance(data, dict) else None
        if name and names[device_id] is None:
            names[device_id] = str(name)
            yield device_id, str(name)
