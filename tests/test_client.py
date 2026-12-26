"""The REST client and the guest links, against the fake cloud."""

from __future__ import annotations

import base64
import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from hypothesis import given
from hypothesis import strategies as st

from custom_components.maveo.auth import AuthResult
from custom_components.maveo.client import (
    APIError,
    GuestUser,
    MaveoClient,
    decode_guest_link,
)
from custom_components.maveo.config import get_config

from .fakes import DEVICE_ID, FakeMaveoApi

text = st.text(st.characters(exclude_categories=["Cs"]), max_size=40)


@pytest.fixture
def client(entry: ConfigEntry) -> MaveoClient:
    found: MaveoClient = entry.runtime_data.session.client
    return found


async def test_commands_the_command_line_uses(
    hass: HomeAssistant, client: MaveoClient, cloud: FakeMaveoApi
) -> None:
    status = await hass.async_add_executor_job(client.get_device_status, DEVICE_ID)
    assert status.is_online

    cloud.requests.clear()
    await hass.async_add_executor_job(client.set_device_name, DEVICE_ID, "Box")
    await hass.async_add_executor_job(
        lambda: client.edit_guest_user(
            DEVICE_ID, "u-1", rights=1, nametag1="a", nametag2="b", nametag3="c"
        )
    )
    await hass.async_add_executor_job(client.edit_guest_user, DEVICE_ID, "u-1")
    base = {"deviceid": DEVICE_ID, "command": "edit", "userid": "u-1"}
    assert cloud.requests == [
        {"deviceid": DEVICE_ID, "command": "set_device_name", "name": "Box"},
        {**base, "rights": 1, "nametag1": "a", "nametag2": "b", "nametag3": "c"},
        base,
    ]


CALLS: dict[str, Callable[[MaveoClient], object]] = {
    "status": lambda c: c.get_device_status(DEVICE_ID),
    "add_user": lambda c: c.add_guest_user(DEVICE_ID, 3600),
}


@pytest.mark.parametrize("command", CALLS)
async def test_reply_that_is_not_json(
    hass: HomeAssistant, client: MaveoClient, cloud: FakeMaveoApi, command: str
) -> None:
    cloud.garbage = "<html>token0001</html>"
    with pytest.raises(APIError, match=f"{command}: invalid JSON") as err:
        await hass.async_add_executor_job(CALLS[command], client)
    assert "token0001" not in str(err.value)


async def test_status_reply_of_another_shape(
    hass: HomeAssistant, client: MaveoClient, cloud: FakeMaveoApi
) -> None:
    cloud.garbage = "[]"
    with pytest.raises(APIError, match="Unexpected status reply"):
        await hass.async_add_executor_job(client.get_device_status, DEVICE_ID)


@pytest.mark.parametrize("command", CALLS)
async def test_cloud_not_reached(
    hass: HomeAssistant,
    client: MaveoClient,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    monkeypatch.setattr(
        client,
        "_config",
        dataclasses.replace(client._config, api_admin_url="http://127.0.0.1:9/admin"),
    )
    with pytest.raises(APIError, match=f"{command}: request to .* failed"):
        await hass.async_add_executor_job(CALLS[command], client)


@given(name=text, token=text, latitude=st.floats(-90, 90))
def test_guest_link_round_trip(name: str, token: str, latitude: float) -> None:
    """The app reads back what the link was made from, `+` and `&` included."""
    client = MaveoClient(
        AuthResult("", "", "", "", "", "", "", datetime.now(UTC)), get_config()
    )
    guest = GuestUser("u-1", token, "1", "4102444800")
    link = client.generate_guest_link(guest, DEVICE_ID, name, latitude=latitude)

    decoded = decode_guest_link(link)
    assert decoded["garagename"] == name
    assert decoded["token"] == token
    assert float(decoded["latitude"]) == latitude
    assert decoded["ttl"] == "4102444800000"


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://example.com/?other=1", "No 'data'"),
        ("https://example.com/?data=AAA==AAAA", "Base64|16-byte"),
        ("https://example.com/?data=AAAA==AAAA", "16-byte IV"),
        (f"https://example.com/?data={base64.b64encode(bytes(16)).decode()}AAA", "Base64"),
        (f"https://example.com/?data={base64.b64encode(bytes(16)).decode()}AAAA", "Decryption"),
    ],
)
def test_broken_guest_link(url: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        decode_guest_link(url)
