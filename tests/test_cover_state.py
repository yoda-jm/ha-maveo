"""Cover state for each door position the stick reports (issue #14, PR #13).

Home Assistant reports a cover that is not closed as "open". A door stopped
mid-travel or at an intermediate position is therefore open, and keeps both
Open and Close usable through assumed_state.
"""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant

from .conftest import add_entry_via_flow
from .fakes import FakeMaveoApi, FakeStick

COVER = "cover.garage_garage_door"


@pytest.mark.parametrize(
    ("position", "state", "assumed", "name"),
    [
        (0, "open", True, "Stopped"),
        (1, "opening", False, "Opening"),
        (2, "closing", False, "Closing"),
        (3, "open", False, "Open"),
        (4, "closed", False, "Closed"),
        (5, "open", True, "IntermediateOpen"),
        (6, "open", True, "IntermediateClosed"),
    ],
)
async def test_cover_state_per_position(
    hass: HomeAssistant,
    cloud: FakeMaveoApi,
    stick: FakeStick,
    position: int,
    state: str,
    assumed: bool,
    name: str,
) -> None:
    stick.replies["AtoS_s"] = {"StoA_s": position}
    await add_entry_via_flow(hass)

    cover = hass.states.get(COVER)
    assert cover is not None
    assert cover.state == state
    assert cover.attributes.get("assumed_state", False) is assumed
    assert cover.attributes["position_name"] == name
