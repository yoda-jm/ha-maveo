"""cli.py --local, against a small MQTT broker with a stick connected to it."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from custom_components.maveo.api import iot

from .fakes import DEVICE_ID, DEVICE_NAME, FakeStick, _connect_client_id

ROOT = Path(__file__).parent.parent
WITHOUT_HOME_ASSISTANT = (
    "import runpy, sys; sys.modules['homeassistant'] = None;"
    f"sys.path.insert(0, {str(ROOT)!r}); sys.argv[0] = 'cli.py';"
    f"runpy.run_path({str(ROOT / 'cli.py')!r}, run_name='__main__')"
)

pytestmark = pytest.mark.usefixtures("socket_enabled")


class FakeBroker:
    """An MQTT broker over plain TCP, for one client, next to a FakeStick.

    `speaks` is what the stick, or something else on the broker, publishes
    once the client has made its subscriptions.
    """

    def __init__(self) -> None:
        self.stick = FakeStick()
        self.stick.bluefi = True
        self.speaks: list[tuple[str, bytes]] = []
        self.connack_code = 0
        self.suback_code = 0
        self.connects: list[bytes] = []
        self.topics: list[str] = []
        self.port = 0

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                data = await reader.readexactly(2)
                while data[-1] & 0x80:
                    data += await reader.readexactly(1)
                length, _ = iot._decode_remaining_length(data)
                data += await reader.readexactly(length)
                for reply in self._replies_to(data):
                    writer.write(reply)
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    def _replies_to(self, data: bytes) -> list[bytes]:
        kind = data[0] >> 4
        if kind == 1:
            self.connects.append(data)
            return [bytes([0x20, 2, 0, self.connack_code])]
        if kind == 8:
            self.topics.append(data[6:-1].decode())
            replies = [bytes([0x90, 3, *data[2:4], self.suback_code])]
            if self.topics[-1] == "+/cloud_request":
                replies += [iot._mqtt_publish_packet(t, p) for t, p in self.speaks]
            return replies
        return self.stick._replies_to(data)


@asynccontextmanager
async def running(broker: FakeBroker) -> AsyncIterator[FakeBroker]:
    server = await asyncio.start_server(broker.handle, "127.0.0.1", 0)
    broker.port = server.sockets[0].getsockname()[1]
    try:
        yield broker
    finally:
        server.close()


async def cli(broker: FakeBroker, *args: str, **env: str) -> tuple[int | None, str, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        WITHOUT_HOME_ASSISTANT,
        "--local",
        f"127.0.0.1:{broker.port}",
        *args,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", **env},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(60):
        out, err = await process.communicate()
    return process.returncode, out.decode(), err.decode()


@pytest.mark.parametrize(
    "spoken",
    [("rsp", b'{"StoA_l_r": 1}'), ("cloud_request", b"anything")],
    ids=["answer", "cloud request"],
)
async def test_devices_finds_the_stick_once_it_speaks(spoken: tuple[str, bytes]) -> None:
    broker = FakeBroker()
    broker.speaks = [
        ("other/rsp", b'{"state": 1}'),  # not a stick
        ("binary/rsp", b"\xff"),
        (f"{DEVICE_ID}/{spoken[0]}", spoken[1]),
    ]
    async with running(broker):
        code, out, err = await cli(broker, "devices", "--listen", "2")
    assert (code, err) == (0, "")
    assert f"[{DEVICE_ID}]  {DEVICE_NAME}" in out
    assert "other" not in out
    assert "binary" not in out
    assert broker.topics == ["+/rsp", "+/cloud_request"]
    assert broker.stick.commands == [iot.Command.NAME_READ]


async def test_devices_says_when_no_stick_spoke() -> None:
    async with running(FakeBroker()) as broker:
        code, out, _ = await cli(broker, "devices", "--listen", "0.5")
    assert code == 0
    assert "No stick heard" in out
    assert broker.stick.commands == []


async def test_info_skips_the_other_messages() -> None:
    """A BlueFi stick sends its light and its buzzer before the door."""
    async with running(FakeBroker()) as broker:
        code, out, err = await cli(broker, "info", DEVICE_ID)
    assert (code, err) == (0, "")
    assert "(no response)" not in out
    assert "Closed (raw=4)" in out
    assert "Buzzer            : off" in out
    assert DEVICE_NAME in out
    # The broker would cut a stick that uses the same client id.
    assert _connect_client_id(broker.connects[0]).startswith("maveo-cli-")


async def test_control_and_raw_send_the_command() -> None:
    async with running(FakeBroker()) as broker:
        for args in (
            ("control", DEVICE_ID, "garage-open"),
            ("raw", DEVICE_ID, json.dumps({"AtoS_g": 0})),
        ):
            code, _, err = await cli(broker, *args, "--listen", "0.5")
            assert (code, err) == (0, "")
    assert broker.stick.commands == [iot.Command.GARAGE_OPEN, iot.Command.GARAGE_STOP]


async def test_bugreport_redacts() -> None:
    async with running(FakeBroker()) as broker:
        code, out, _ = await cli(broker, "bugreport", DEVICE_ID)
    assert code == 0
    assert "Mode      : local broker" in out
    assert "Serial            : <redacted>" in out
    assert "GPS               : <redacted>" in out


async def test_the_broker_can_ask_for_a_password() -> None:
    async with running(FakeBroker()) as broker:
        code, _, _ = await cli(
            broker, "--local-user", "ha", "info", DEVICE_ID, MAVEO_LOCAL_PASSWORD="secret"
        )
    assert code == 0
    assert broker.connects[0].endswith(b"\x00\x02ha\x00\x06secret")


@pytest.mark.parametrize(
    ("setup", "args", "message"),
    [
        ({"connack_code": 5}, ("info", DEVICE_ID), "refused the user name"),
        ({"suback_code": 0x80}, ("devices",), "refused the subscription to +/rsp"),
        ({}, ("guests", DEVICE_ID), "needs the Maveo cloud"),
        ({}, ("bugreport",), "needs a device id"),
    ],
)
async def test_errors_are_explained(
    setup: dict[str, Any], args: tuple[str, ...], message: str
) -> None:
    broker = FakeBroker()
    for name, value in setup.items():
        setattr(broker, name, value)
    async with running(broker):
        code, _, err = await cli(broker, *args)
    assert code == 1
    assert message in err
    assert "Traceback" not in err


async def test_no_broker() -> None:
    async with running(FakeBroker()) as broker:
        pass
    code, _, err = await cli(broker, "info", DEVICE_ID)
    assert code == 1
    assert "Cannot connect to the broker" in err
