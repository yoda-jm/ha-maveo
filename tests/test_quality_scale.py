"""quality_scale.yaml, which hassfest does not check for custom integrations.

Adapted from the test Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo.
"""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path

from homeassistant.util.yaml import load_yaml_dict
from PIL import Image

from custom_components.maveo.const import PLATFORMS

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "maveo"


def test_every_rule_says_why_it_is_not_done() -> None:
    rules = load_yaml_dict(str(INTEGRATION / "quality_scale.yaml"))["rules"]
    assert isinstance(rules, dict)
    assert len(rules) == 54
    for name, rule in rules.items():
        if rule == "done":
            continue
        assert isinstance(rule, dict), name
        assert rule["status"] in ("exempt", "todo"), name
        assert rule["comment"], name


def test_commands_run_one_at_a_time() -> None:
    limits = {
        platform: import_module(f"custom_components.maveo.{platform}").PARALLEL_UPDATES
        for platform in PLATFORMS
    }
    sending = {p for p, limit in limits.items() if limit == 1}
    assert sending == {"cover", "light", "button"}
    assert {limit for p, limit in limits.items() if p not in sending} == {0}


def test_icons_belong_to_translated_entities() -> None:
    icons = json.loads((INTEGRATION / "icons.json").read_text())["entity"]
    strings = json.loads((INTEGRATION / "strings.json").read_text())["entity"]
    for platform, entities in icons.items():
        assert entities.keys() <= strings[platform].keys()


def test_brand_icons_have_the_expected_sizes() -> None:
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        with Image.open(INTEGRATION / "brand" / name) as image:
            assert image.size == (size, size)
