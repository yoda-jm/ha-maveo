"""Ventilation button (issues #12, #14, PR #13). Nothing here reaches a real door."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import add_entry_via_flow
from .fakes import FakeMaveoApi, FakeStick

BUTTON = "button.garage_ventilate"


async def press(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": BUTTON}, blocking=True
    )
    await hass.async_block_till_done()


async def test_press_sends_ventilate(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """The fake stick has the intermediate OPEN position learned."""
    await press(hass)

    assert {"AtoS_g": 3} in stick.commands


async def test_no_button_without_intermediate_position(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    """Without it, maveo says the drive can run on and open the door fully."""
    stick.replies["AtoS_req_ime_learn"] = {"StoA_ime_learn": 0, "open": 0, "close": 0}
    await add_entry_via_flow(hass)

    assert hass.states.get(BUTTON) is None


@pytest.mark.parametrize("position", [5, 6])
async def test_refused_at_an_intermediate_position(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick, position: int
) -> None:
    """AtoS_g 3 there closes the door completely (tested in PR #26)."""
    stick.replies["AtoS_s"] = {"StoA_s": position}
    await add_entry_via_flow(hass)

    with pytest.raises(HomeAssistantError):
        await press(hass)
    assert {"AtoS_g": 3} not in stick.commands


@pytest.mark.parametrize("position", [0, 3, 4])
async def test_allowed_elsewhere(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick, position: int
) -> None:
    """Stopped, fully open (PR #26 test 3), closed."""
    stick.replies["AtoS_s"] = {"StoA_s": position}
    await add_entry_via_flow(hass)

    await press(hass)

    assert {"AtoS_g": 3} in stick.commands
