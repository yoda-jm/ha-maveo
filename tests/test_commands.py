"""Commands sent to the fake stick. Nothing here reaches a real door."""

from __future__ import annotations

from homeassistant.components.cover import CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .fakes import FakeStick


async def call(hass: HomeAssistant, domain: str, service: str, entity_id: str) -> None:
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id}, blocking=True
    )
    await hass.async_block_till_done()


async def test_open_cover(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    await call(hass, "cover", "open_cover", "cover.garage_garage_door")

    assert {"AtoS_g": 1} in stick.commands


async def test_close_cover(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    await call(hass, "cover", "close_cover", "cover.garage_garage_door")

    assert {"AtoS_g": 2} in stick.commands


async def test_light(hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick) -> None:
    await call(hass, "light", "turn_off", "light.garage_light")
    await call(hass, "light", "turn_on", "light.garage_light")

    sent = [c for c in stick.commands if "AtoS_l" in c]
    assert sent == [{"AtoS_l": 0}, {"AtoS_l": 1}]


async def test_stop_cover(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    cover = hass.states.get("cover.garage_garage_door")
    assert cover is not None
    assert cover.attributes["supported_features"] & CoverEntityFeature.STOP

    await call(hass, "cover", "stop_cover", "cover.garage_garage_door")

    assert {"AtoS_g": 0} in stick.commands
    # Stop never sends the open or close commands.
    assert {"AtoS_g": 1} not in stick.commands
    assert {"AtoS_g": 2} not in stick.commands
