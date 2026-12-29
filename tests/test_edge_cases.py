"""Rare replies and failures of the stick, the cloud and the connection."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from datetime import timedelta
from typing import Any

import pytest
from homeassistant.components.camera import async_get_image
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import camera as maveo_camera
from custom_components.maveo import coordinator as maveo_coordinator
from custom_components.maveo import mqtt_link
from custom_components.maveo.api import auth as maveo_auth
from custom_components.maveo.api import iot
from custom_components.maveo.api.auth import AuthError, InvalidCredentials
from custom_components.maveo.api.iot import Command, MaveoIoTClient
from custom_components.maveo.const import DEVICE_POLL_INTERVAL, DOMAIN
from custom_components.maveo.sensor import MaveoGuestSensor

from .conftest import add_entry_via_flow
from .fakes import DEVICE_ID, HT_SENSOR_REPLY, CognitoPool, FakeMaveoApi, FakeStick

COVER = "cover.garage_garage_door"
GUEST = {"userid": "guest-0001", "token": "token0001", "rights": "1", "ttl": "0"}


async def next_poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=DEVICE_POLL_INTERVAL + 1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None
    return current.state


async def open_door(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": COVER}, blocking=True
    )


# --- Commands ---------------------------------------------------------------


async def test_command_while_the_stick_is_unreachable(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    stick.reachable = False
    await stick.disconnect()
    with pytest.raises(HomeAssistantError, match="failed"):
        await open_door(hass)


async def test_command_on_a_connection_that_breaks(
    hass: HomeAssistant, entry: ConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object) -> None:
        raise ConnectionError("broken pipe")

    monkeypatch.setattr(MaveoIoTClient, "send", broken)
    with pytest.raises(HomeAssistantError, match="broken pipe"):
        await open_door(hass)
    link = entry.runtime_data.coordinators[DEVICE_ID].link
    assert not link.is_open


async def test_command_on_a_new_connection_waits_for_the_stick(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    await stick.disconnect()
    stick.commands.clear()
    await open_door(hass)
    assert stick.commands[:2] == [{"AtoS_s": 0}, {"AtoS_g": 1}]


async def test_second_press_does_not_restart_the_clock(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    coordinator = entry.runtime_data.coordinators[DEVICE_ID]
    stick.replies["AtoS_s"] = {"StoA_s": 1}
    await open_door(hass)
    first = coordinator.door.last_move
    assert first is not None
    await open_door(hass)
    assert coordinator.door.last_move is first


async def test_poll_on_a_connection_that_breaks(
    hass: HomeAssistant, entry: ConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object) -> None:
        raise ConnectionError("broken pipe")

    with monkeypatch.context() as patch:
        patch.setattr(MaveoIoTClient, "send", broken)
        await next_poll(hass)
    coordinator = entry.runtime_data.coordinators[DEVICE_ID]
    assert coordinator.last_mqtt_error == "ConnectionError: broken pipe"
    await next_poll(hass)
    assert coordinator.link.connections == 2
    assert state(hass, COVER) == "closed"


# --- Replies ----------------------------------------------------------------


@pytest.mark.usefixtures("all_entities_enabled")
async def test_stick_that_answers_little(
    hass: HomeAssistant,
    cloud: FakeMaveoApi,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the door status: everything else stays unknown."""
    stick.replies = {"AtoS_s": {"StoA_s": 4}}
    monkeypatch.setattr(maveo_coordinator, "_REPLY_TIMEOUT", 0.05)
    await add_entry_via_flow(hass)

    assert state(hass, COVER) == "closed"
    assert state(hass, "sensor.garage_buzzer") == "unknown"
    assert state(hass, "sensor.garage_indoor_sensor") == "unknown"
    cover = hass.states.get(COVER)
    assert cover is not None
    assert "intermediate_open_configured" not in cover.attributes
    signal = hass.states.get("sensor.garage_wifi_signal")
    assert signal is not None
    assert "ssid" not in signal.attributes


async def test_readings_that_are_not_numbers(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    stick.ht_sensor = {**HT_SENSOR_REPLY, "temperature_val": None}
    stick.replies["AtoS_weather"] = {"StoA_weather": 0, "temperature": "n/a"}
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_indoor_temperature") == "unknown"
    assert state(hass, "sensor.garage_indoor_humidity") == "45.2"
    assert state(hass, "sensor.garage_outdoor_temperature") == "unknown"


async def test_paired_sensor_that_does_not_answer(
    hass: HomeAssistant,
    cloud: FakeMaveoApi,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(maveo_coordinator, "_REPLY_TIMEOUT", 0.05)
    stick.replies["AtoS_sensor"] = {"StoA_sensor": 0, "command": 0, "error": 0}
    stick.replies["AtoS_gps_req"] = {"StoA_gps": 1}
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_indoor_sensor") == "paired"
    assert state(hass, "sensor.garage_indoor_temperature") == "unknown"
    assert state(hass, "device_tracker.garage_location") == "unavailable"


async def test_other_packets_are_skipped(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """A PINGRESP or a message that is no JSON object, anywhere in a poll."""

    async def noise() -> None:
        for ws in list(stick.connections):
            await ws.send(b"\xd0\x00")
            await ws.send(iot._mqtt_publish_packet(f"{DEVICE_ID}/rsp", b"[1]"))

    link = entry.runtime_data.coordinators[DEVICE_ID].link
    updates: dict[str, Any] = {}
    async with link.lock:
        await noise()
        await maveo_coordinator._drain(link._iot, updates)
        assert updates == {}
        await noise()
        await maveo_coordinator._read_status(link._iot, updates, patient=False)
        assert updates == {"door_position": 4, "is_bluefi": False}
        await noise()
        reply = await maveo_coordinator._request(
            link._iot, Command.VERSION, "StoA_v", updates
        )
    assert reply == {"StoA_v": "1.2.0"}


async def test_stick_that_never_stops_talking(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reads give up instead of holding the poll for ever."""
    client = entry.runtime_data.coordinators[DEVICE_ID].link._iot
    other = {"json": {"StoA_l_r": 1}}

    async def receive(timeout: float = 0) -> dict[str, Any]:
        await asyncio.sleep(0.001)
        return other

    monkeypatch.setattr(client, "receive", receive)
    monkeypatch.setattr(maveo_coordinator, "_REPLY_TIMEOUT", 0.02)
    updates: dict[str, Any] = {}
    await maveo_coordinator._drain(client, updates)
    await maveo_coordinator._read_status(client, updates, patient=False)
    assert await maveo_coordinator._request(client, {}, "StoA_v", updates) is None
    assert updates == {"light_on": True}


async def test_connection_lost_during_a_read(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    link = entry.runtime_data.coordinators[DEVICE_ID].link
    await stick.disconnect()
    with pytest.raises(ConnectionError, match="closed by the broker"):
        maveo_coordinator._raise_if_closed(link._iot)
    await link.drop()
    assert link.last_lifetime is not None
    assert not link.is_open


# --- Connection -------------------------------------------------------------


async def test_pings_wait_and_survive_a_lost_connection(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = entry.runtime_data.coordinators[DEVICE_ID].link
    await link.close()
    monkeypatch.setattr(mqtt_link, "PING_INTERVAL", 0.01)
    await next_poll(hass)

    async with link.lock:  # an exchange is running: no ping
        await asyncio.sleep(0.05)
        pings = stick.pings
        await asyncio.sleep(0.05)
        assert stick.pings == pings

    async def broken(_: object) -> None:
        raise ConnectionError("gone")

    with monkeypatch.context() as patch:
        patch.setattr(MaveoIoTClient, "send_ping", broken)
        await asyncio.sleep(0.05)
    await stick.disconnect()
    await asyncio.sleep(0.05)
    await next_poll(hass)
    assert state(hass, COVER) == "closed"


async def test_library_client_on_its_own(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """As the command line tool uses it."""
    session = entry.runtime_data.session
    async with MaveoIoTClient(session.http, session.auth, session.config, DEVICE_ID) as client:
        await client.subscribe()
        assert await client.ping()
        await client.send(Command.STATUS)
        assert await client.receive() is not None
    with pytest.raises(ConnectionError, match="Not connected"):
        await client.send(Command.STATUS)


async def test_failing_callback_does_not_stop_the_reader(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(_: dict[str, Any]) -> None:
        raise ValueError("bad message")

    session = entry.runtime_data.session
    async with MaveoIoTClient(
        session.http, session.auth, session.config, DEVICE_ID, on_received=fail
    ) as client:
        await client.subscribe()
        await client.send(Command.STATUS)
        packet = await client.receive()
    assert packet is not None
    assert packet["json"] == {"StoA_s": 4}
    assert "bad message" in caplog.text


async def test_server_that_does_not_speak_mqtt(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stick, "_replies_to", lambda _: [b"\xd0\x00"])
    session = entry.runtime_data.session
    with pytest.raises(ConnectionError, match="Expected CONNACK"):
        async with MaveoIoTClient(session.http, session.auth, session.config, DEVICE_ID):
            pass


async def test_text_frame_is_ignored_and_a_closed_connection_stays_closed(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    link = entry.runtime_data.coordinators[DEVICE_ID].link
    client = link._iot
    assert client is not None
    async with link.lock:  # or the link reads the replies first
        for ws in stick.connections:
            await ws.send("not MQTT")
        assert await client.ping()

        await stick.disconnect()
        assert await client.receive() is None
        assert await client.receive() is None
        assert not client.connected


def test_short_mqtt_packets() -> None:
    assert iot._parse_mqtt_packet(b"\x30")["type"] == "unknown"
    # A PUBLISH shorter than its topic.
    assert "topic" not in iot._parse_mqtt_packet(b"\x30\x04\x00\x09ab")


async def test_tls_is_used_for_the_real_endpoint(
    hass: HomeAssistant, entry: ConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def connect(url: str, **kwargs: Any) -> None:
        seen.update(url=url, **kwargs)
        raise OSError("no network in tests")

    session = entry.runtime_data.session
    monkeypatch.setattr(session.http, "ws_connect", connect)
    monkeypatch.setattr(session, "config", dataclasses.replace(session.config, iot_url=None))
    with pytest.raises(OSError, match="no network"):
        await MaveoIoTClient(session.http, session.auth, session.config, DEVICE_ID).connect()
    assert seen["url"] == f"wss://{session.config.iot_hostname}/mqtt"
    assert "ssl" not in seen  # the session's default, which checks certificates
    # AWS IoT does not answer WebSocket pings.
    assert "heartbeat" not in seen


# --- Sign-in ----------------------------------------------------------------


async def test_cognito_asks_for_more_than_a_password(
    hass: HomeAssistant, cloud: FakeMaveoApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account with two-step sign-in is not supported."""

    async def challenge(*_: object) -> dict[str, str]:
        return {"ChallengeName": "SMS_MFA"}

    monkeypatch.setattr(maveo_auth, "_call", challenge)
    result = await add_entry_via_flow(hass)
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize("url", ["moto", "http://127.0.0.1:9"])
async def test_no_aws_credentials(
    hass: HomeAssistant,
    entry: ConfigEntry,
    cognito: CognitoPool,
    url: str,
) -> None:
    session = entry.runtime_data.session
    config = dataclasses.replace(
        session.config,
        identity_pool_id="eu-central-1:none",
        cognito_endpoint_url=cognito.endpoint_url if url == "moto" else url,
    )
    with pytest.raises(AuthError, match="GetId failed"):
        await maveo_auth._federate(session.http, {"IdToken": "x"}, "z", config)


async def test_reply_that_does_not_come_from_cognito(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    """A captive portal answers instead: not the password's fault."""
    cloud.garbage = "<html>"
    session = entry.runtime_data.session
    config = dataclasses.replace(
        session.config,
        cognito_endpoint_url=session.config.api_admin_url.removesuffix("/admin"),
    )
    with pytest.raises(AuthError, match="unexpected reply") as err:
        await maveo_auth.refresh(session.http, "token", config)
    assert not isinstance(err.value, InvalidCredentials)


async def test_secrets_stay_out_of_logs(entry: ConfigEntry) -> None:
    auth = entry.runtime_data.session.auth
    shown = repr(auth)
    for secret in (auth.id_token, auth.refresh_token, auth.secret_key, auth.session_token):
        assert secret not in shown


async def test_sign_in_needed_during_a_poll_while_cognito_is_down(
    hass: HomeAssistant, entry: ConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = entry.runtime_data.session

    async def down() -> None:
        raise AuthError("Cognito is down")

    monkeypatch.setattr(session, "async_sign_in", down)
    session.auth.expiration = dt_util.utcnow() - timedelta(minutes=1)
    await next_poll(hass)
    assert state(hass, COVER) == "unavailable"


# --- Guests and account -----------------------------------------------------


@pytest.mark.usefixtures("all_entities_enabled")
async def test_guest_states_and_qr_codes(
    hass: HomeAssistant, cloud: FakeMaveoApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    soon = str(int(time.time()) + 600)
    for number, ttl in enumerate(["token expired", "0", soon]):
        cloud.guests.append({**GUEST, "userid": f"guest-{number}", "ttl": ttl})
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_guest_guest_0") == "expired"
    assert state(hass, "sensor.garage_guest_guest_1") == "expired"
    assert state(hass, "sensor.garage_guest_guest_2") in ("9m", "10m")

    assert (await async_get_image(hass, "camera.garage_guest_qr_guest_2")).content
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, "camera.garage_guest_qr_guest_0")

    def broken(_: str) -> bytes:
        raise RuntimeError("no room")

    monkeypatch.setattr(maveo_camera, "_generate_qr_jpeg", broken)
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, "camera.garage_guest_qr_guest_2")


async def test_guest_entity_the_user_already_deleted(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    registry = er.async_get(hass)
    registry.async_remove("sensor.garage_guest_guest_00")
    (entry,) = hass.config_entries.async_entries(DOMAIN)

    cloud.guests.clear()
    guests = entry.runtime_data.guest_coordinators[DEVICE_ID]
    await guests.async_refresh()
    await hass.async_block_till_done()
    assert not [e for e in registry.entities if "guest" in e]

    # What a sensor shows between the loss of its key and its removal.
    device = entry.runtime_data.devices[DEVICE_ID]
    sensor = MaveoGuestSensor(guests, "guest-0001", device)
    assert not sensor.available
    assert sensor.extra_state_attributes == {}


async def test_removed_account_leaves_no_repair_issue(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.devices.clear()
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    registry = ir.async_get(hass)
    assert any(domain == DOMAIN for domain, _ in registry.issues)

    await hass.config_entries.async_remove(entry.entry_id)
    assert not any(domain == DOMAIN for domain, _ in registry.issues)
