"""strings.json is the source of translations/en.json: they must agree."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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
