"""Setting up an entry against the fake cloud and a fake Connect stick."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .conftest import add_entry_via_flow
from .fakes import (
    DEVICE_ID,
    EMAIL,
    HT_SENSOR_REPLY,
    IOT_HOSTNAME,
    FakeMaveoApi,
    FakeStick,
)


def state(hass: HomeAssistant, entity_id: str) -> str:
    current = hass.states.get(entity_id)
    assert current is not None, f"{entity_id} does not exist"
    return current.state


@pytest.mark.usefixtures("all_entities_enabled")
async def test_entities_reflect_the_stick(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "cover.garage_garage_door") == "closed"
    assert state(hass, "light.garage_light") == "on"
    assert state(hass, "binary_sensor.garage_cloud_connectivity") == "on"
    assert state(hass, "sensor.garage_firmware") == "1.2.0"
    assert state(hass, "sensor.garage_time_to_close") == "5"
    assert state(hass, "sensor.garage_wifi_signal") == "-61"
    assert state(hass, "sensor.garage_buzzer") == "off"
    assert state(hass, "sensor.garage_stick_type_guessed") == "connect"
    assert state(hass, "sensor.garage_outdoor_temperature") == "12.34"
    assert state(hass, "sensor.garage_outdoor_humidity") == "56.0"
    assert state(hass, "sensor.garage_indoor_sensor") == "not_paired"
    assert state(hass, "sensor.garage_indoor_temperature") == "unavailable"

    cover = hass.states.get("cover.garage_garage_door")
    assert cover is not None
    assert cover.attributes["position_name"] == "Closed"
    assert cover.attributes["intermediate_open_configured"] is True
    assert cover.attributes["intermediate_close_configured"] is False


async def test_stick_connection_is_signed_for_the_device(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick, cloud: FakeMaveoApi
) -> None:
    # AWS IoT policy requires the MQTT client ID to be the device ID.
    assert stick.client_ids and set(stick.client_ids) == {DEVICE_ID}
    headers = stick.connect_headers[0]
    assert headers["Host"] == IOT_HOSTNAME
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=")
    assert "/eu-central-1/iotdata/aws4_request" in headers["Authorization"]
    assert headers["X-Amz-Security-Token"]
    # REST calls carry the Cognito ID token.
    assert cloud.authorizations and all(
        a.startswith("Bearer ") for a in cloud.authorizations
    )


async def test_read_commands_only(
    hass: HomeAssistant, entry: ConfigEntry, stick: FakeStick
) -> None:
    """Polling never sends a command that moves the door or switches the light."""
    assert stick.commands
    assert not [c for c in stick.commands if "AtoS_g" in c or "AtoS_l" in c]


@pytest.mark.usefixtures("all_entities_enabled")
async def test_bluefi_stick_is_detected(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    stick.bluefi = True
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_stick_type_guessed") == "bluefi"
    assert state(hass, "cover.garage_garage_door") == "closed"


async def test_paired_indoor_sensor(
    hass: HomeAssistant, cloud: FakeMaveoApi, stick: FakeStick
) -> None:
    stick.ht_sensor = dict(HT_SENSOR_REPLY)
    await add_entry_via_flow(hass)

    assert state(hass, "sensor.garage_indoor_sensor") == "paired"
    assert state(hass, "sensor.garage_indoor_temperature") == "21.5"
    assert state(hass, "sensor.garage_indoor_humidity") == "45.2"
    assert state(hass, "sensor.garage_indoor_sensor_battery") == "87"


async def test_guest_keys_become_sensors(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(
        {
            "userid": "guest-0001-0000-0000-000000000000",
            "token": "token0001",
            "rights": "0",
            "ttl": "4102444800",
            "nametag1": "Pixel",
            "nametag2": "Android",
            "nametag3": "fr",
        }
    )
    await add_entry_via_flow(hass)

    guests = [
        s for s in hass.states.async_all("sensor") if s.name.endswith("Guest: Pixel")
    ]
    assert len(guests) == 1
    assert guests[0].attributes["rights"] == "restricted"


async def test_rest_failure_retries_setup(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.fail_with = 503
    await add_entry_via_flow(hass)

    (entry,) = hass.config_entries.async_entries("maveo")
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("empty_as_204", [False, True])
async def test_empty_device_list_loads_and_raises_a_repair(
    hass: HomeAssistant, cloud: FakeMaveoApi, empty_as_204: bool
) -> None:
    """An account that owns no stick loads with no entity and says why.

    The real cloud answers `list_device` with an empty HTTP 204 for such an
    account (#11), which used to keep the entry in setup-retry for ever.
    """
    cloud.devices.clear()
    cloud.empty_as_204 = empty_as_204
    await add_entry_via_flow(hass)

    (entry,) = hass.config_entries.async_entries("maveo")
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.states.async_all("cover")
    issue = ir.async_get(hass).async_get_issue("maveo", f"no_devices_{entry.entry_id}")
    assert issue is not None
    assert issue.translation_key == "no_devices"
    assert issue.translation_placeholders == {"email": EMAIL, "region": "EU"}


async def test_repair_goes_away_once_a_device_is_listed(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    devices = list(cloud.devices)
    cloud.devices.clear()
    cloud.empty_as_204 = True
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries("maveo")

    cloud.devices.extend(devices)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert state(hass, "cover.garage_garage_door") == "closed"
    assert not ir.async_get(hass).async_get_issue(
        "maveo", f"no_devices_{entry.entry_id}"
    )


async def test_empty_guest_list_as_204(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    """A body-less reply to `list_user` reads as no guest, not as a failure."""
    cloud.empty_as_204 = True
    await add_entry_via_flow(hass)

    (entry,) = hass.config_entries.async_entries("maveo")
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "cover.garage_garage_door") == "closed"


async def test_unload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("reply", "expected"), [("0", "off"), ("1", "on"), (0, "off"), (1, "on")]
)
async def test_buzzer_state_sent_as_a_string(
    hass: HomeAssistant,
    cloud: FakeMaveoApi,
    stick: FakeStick,
    reply: str | int,
    expected: str,
) -> None:
    # A real stick sends "0" as a string (docs/iot-mqtt.md).
    stick.replies["AtoS_buzzer_r"] = {"StoA_buzzer_r": reply}
    await add_entry_via_flow(hass)
    assert state(hass, "sensor.garage_buzzer") == expected
