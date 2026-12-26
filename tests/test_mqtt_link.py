"""The MQTT connection kept open between polls (#15).

Every connection uses the stick's own id as client id and displaces the
stick's session, so the integration connects once instead of at every poll,
and never opens two connections at the same time.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo import coordinator as maveo_coordinator
from custom_components.maveo import mqtt_link
from custom_components.maveo.const import DEVICE_POLL_INTERVAL, DOOR_POLL_INTERVAL
from custom_components.maveo.coordinator import MaveoDeviceCoordinator

from .fakes import DEVICE_ID, FakeStick

COVER = "cover.garage_garage_door"


async def next_poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=DEVICE_POLL_INTERVAL + 1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)


def coordinator(hass: HomeAssistant, entry: ConfigEntry) -> MaveoDeviceCoordinator:
    found: MaveoDeviceCoordinator = entry.runtime_data.coordinators[DEVICE_ID]
    return found


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None
    return current.state


async def test_polls_reuse_one_connection(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    for _ in range(3):
        await next_poll(hass)

    assert len(stick.client_ids) == 1
    assert stick.commands.count({"AtoS_s": 0}) == 4


async def test_command_uses_the_poll_connection(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    await hass.services.async_call(
        "light", "turn_off", {"entity_id": "light.garage_light"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert {"AtoS_l": 0} in stick.commands
    assert len(stick.client_ids) == 1


async def test_command_during_a_poll_waits_for_it(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """A command and a poll used to open two connections that cut each other."""
    coord = coordinator(hass, entry)
    stick.commands.clear()
    poll = hass.async_create_task(coord.async_refresh())
    await asyncio.sleep(0)
    await coord.async_send_command({"AtoS_g": 1})
    await poll

    assert stick.max_concurrent == 1
    assert len(stick.client_ids) == 1
    # The whole poll ran before the command.
    assert stick.commands.index({"AtoS_g": 1}) > stick.commands.index({"AtoS_s": 0})


async def wait_for_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    for _ in range(100):
        await hass.async_block_till_done()
        if state(hass, entity_id) == expected:
            return
        await asyncio.sleep(0.02)
    assert state(hass, entity_id) == expected


async def test_door_end_state_shows_without_a_poll(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """#14, point 4: the stick publishes each change of door state."""
    commands = len(stick.commands)
    await stick.publish({"StoA_s": 1})
    await wait_for_state(hass, COVER, "opening")
    await stick.publish({"StoA_s": 3})
    await wait_for_state(hass, COVER, "open")

    # No poll was needed.
    assert len(stick.commands) == commands


async def test_light_change_shows_without_a_poll(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    assert state(hass, "light.garage_light") == "on"
    await stick.publish({"StoA_l_r": 0})
    await wait_for_state(hass, "light.garage_light", "off")


async def test_pushed_state_brings_the_device_back_online(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    del stick.replies["AtoS_s"]
    for _ in range(3):
        await next_poll(hass)
    assert state(hass, COVER) == "unavailable"

    await stick.publish({"StoA_s": 4})
    await wait_for_state(hass, COVER, "closed")
    assert coordinator(hass, entry).missed_polls == 0


async def test_door_moved_by_its_wall_button_is_followed(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """The first message starts the quick polls, in case the last gets lost."""
    coord = coordinator(hass, entry)
    await stick.publish({"StoA_s": 1})
    await wait_for_state(hass, COVER, "opening")
    assert coord.update_interval == timedelta(seconds=DOOR_POLL_INTERVAL)

    await stick.publish({"StoA_s": 3})
    await wait_for_state(hass, COVER, "open")
    assert coord.update_interval == timedelta(seconds=DEVICE_POLL_INTERVAL)


async def test_messages_that_change_nothing(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    coord = coordinator(hass, entry)
    data = coord.data
    await stick.publish({"state": 9})
    await stick.publish({"StoA_l_r": 1})
    await asyncio.sleep(0.1)
    assert coord.data is data

    def broken(_: object) -> None:
        raise RuntimeError("bug")

    with monkeypatch.context() as patch:
        patch.setattr(coord.link, "on_message", broken)
        await stick.publish({"StoA_s": 3})
        await asyncio.sleep(0.1)
    assert "Handling a message from 1001 failed" in caplog.text

    # The link still listens.
    await stick.publish({"StoA_s": 3})
    await wait_for_state(hass, COVER, "open")


async def test_reconnects_after_the_broker_closes(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    await stick.disconnect()
    stick.replies["AtoS_s"] = {"StoA_s": 3}
    await next_poll(hass)

    assert len(stick.client_ids) == 2
    assert state(hass, COVER) == "open"


async def test_idle_connection_is_pinged(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In case the broker closes connections it sees no ping on."""
    await coordinator(hass, entry).link.close()
    monkeypatch.setattr(mqtt_link, "PING_INTERVAL", 0.05)
    await next_poll(hass)  # reconnects and starts the pings
    for _ in range(50):
        if stick.pings >= 2:
            break
        await asyncio.sleep(0.02)
    assert stick.pings >= 2

    # The PINGRESPs left on the connection do not disturb the next poll.
    stick.replies["AtoS_s"] = {"StoA_s": 3}
    await next_poll(hass)
    assert state(hass, COVER) == "open"


async def test_new_connection_waits_for_the_stick(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stick answered only ~20 s after a connect in #15: ask again."""
    monkeypatch.setattr(maveo_coordinator, "_STATUS_RESEND_INTERVAL", 0.2)
    await stick.disconnect()
    status = stick.replies.pop("AtoS_s")
    asked = 0

    def answer_third_time(command: dict[str, Any]) -> list[dict[str, Any]]:
        nonlocal asked
        if "AtoS_s" in command:
            asked += 1
            return [status] if asked >= 3 else []
        return original(command)

    original = stick._answer
    monkeypatch.setattr(stick, "_answer", answer_third_time)
    await next_poll(hass)

    assert asked == 3
    assert state(hass, COVER) == "closed"
    assert coordinator(hass, entry).missed_polls == 0


async def test_command_not_sent_to_a_silent_new_connection(
    hass: HomeAssistant,
    entry: ConfigEntry,
    stick: FakeStick,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(maveo_coordinator, "_FIRST_STATUS_TIMEOUT", 0.3)
    monkeypatch.setattr(maveo_coordinator, "_STATUS_RESEND_INTERVAL", 0.1)
    await stick.disconnect()
    del stick.replies["AtoS_s"]

    with pytest.raises(HomeAssistantError, match="not answering"):
        await coordinator(hass, entry).async_send_command({"AtoS_g": 1})
    assert {"AtoS_g": 1} not in stick.commands


async def test_unload_closes_the_connection(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    link = coordinator(hass, entry).link
    assert link.is_open

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert not link.is_open
    assert link._listener is None
    for _ in range(50):
        if not stick.connections:
            break
        await asyncio.sleep(0.01)
    assert not stick.connections
