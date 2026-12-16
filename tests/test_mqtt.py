"""Property tests for the MQTT packet helpers.

Ported from the Hypothesis properties written by Mark Wallsgrove
(@markwallsgrove) in https://github.com/yoda-jm/ha-maveo/pull/17.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from custom_components.maveo import iot

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(),
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(st.text(), children, max_size=4)
    ),
    max_leaves=10,
)
topics = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1,
    max_size=64,
)


@given(st.integers(min_value=0, max_value=268_435_455))
def test_remaining_length_round_trip(length: int) -> None:
    encoded = iot._encode_remaining_length(length)
    assert 1 <= len(encoded) <= 4
    assert iot._decode_remaining_length(b"\x30" + encoded) == (length, len(encoded))


@given(topics, st.dictionaries(st.text(), json_values, max_size=6))
def test_publish_round_trip(topic: str, payload: dict[str, object]) -> None:
    """Large payloads too: the parser once dropped big PUBLISH packets."""
    packet = iot._mqtt_publish_packet(topic, json.dumps(payload).encode())
    parsed = iot._parse_mqtt_packet(packet)

    assert parsed["type"] == "PUBLISH"
    assert parsed["topic"] == topic
    assert parsed["json"] == payload


@given(st.binary(max_size=64))
def test_parser_never_raises_on_garbage(data: bytes) -> None:
    iot._parse_mqtt_packet(bytes([0x20]) + data)


@pytest.mark.xfail(
    strict=True,
    reason="Invalid UTF-8 payloads raise UnicodeDecodeError; fixed in PR #17",
    raises=UnicodeDecodeError,
)
def test_parser_ignores_invalid_utf8_payload() -> None:
    packet = iot._mqtt_publish_packet("1001/rsp", b"\xff\xfe{")
    parsed = iot._parse_mqtt_packet(packet)
    assert "json" not in parsed


def test_connack_return_code() -> None:
    assert iot._parse_mqtt_packet(b"\x20\x02\x00\x05")["return_code"] == 5
