"""strings.json is the source of translations/en.json: they must agree."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "maveo"


def flatten(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            out.update(flatten(value, f"{prefix}{key}."))
        else:
            out[f"{prefix}{key}"] = value
    return out


def test_strings_match_english_translation() -> None:
    strings = flatten(json.loads((INTEGRATION / "strings.json").read_text()))
    english = flatten(
        json.loads((INTEGRATION / "translations" / "en.json").read_text())
    )
    assert strings == english


def test_every_translated_error_has_a_message() -> None:
    used = {
        key
        for path in INTEGRATION.glob("*.py")
        for key in re.findall(r'translated\(\s*\w+,\s*"(\w+)"', path.read_text())
    }
    strings = json.loads((INTEGRATION / "strings.json").read_text())
    assert used
    assert used == strings["exceptions"].keys()


async def test_diagnostic_details_are_disabled_by_default(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    registry = er.async_get(hass)
    disabled = {
        e.translation_key
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.disabled_by is not None
    }
    assert disabled == {"rssi", "stick_type"}


def test_every_form_field_is_explained() -> None:
    steps = json.loads((INTEGRATION / "strings.json").read_text())["config"]["step"]
    for name, step in steps.items():
        assert step["data"].keys() == step["data_description"].keys(), name
