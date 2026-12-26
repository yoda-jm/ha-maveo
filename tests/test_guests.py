"""Guest key entities follow the cloud's guest list."""

from __future__ import annotations

import time
from datetime import timedelta

from homeassistant.components.camera import async_get_image
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.maveo.api.client import GuestUser
from custom_components.maveo.const import DOMAIN, GUEST_POLL_INTERVAL

from .conftest import add_entry_via_flow
from .fakes import DEVICE_ID, FakeMaveoApi

USER_ID = "guest-0001-0000-0000-000000000000"
GUEST = {
    "userid": USER_ID,
    "token": "token0001",
    "rights": "0",
    "ttl": "4102444800",
    "nametag1": "",
    "nametag2": "",
    "nametag3": "",
}


def guest_entities(hass: HomeAssistant) -> set[str]:
    registry = er.async_get(hass)
    return {
        e.entity_id
        for e in registry.entities.values()
        if e.platform == DOMAIN and "_guest_" in e.unique_id
    }


async def next_guest_poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=GUEST_POLL_INTERVAL + 1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_deleted_guest_entities_are_removed(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    entities = guest_entities(hass)
    assert {e.split(".")[0] for e in entities} == {"sensor", "camera"}

    cloud.guests.clear()  # deleted in the Maveo app
    await next_guest_poll(hass)

    assert guest_entities(hass) == set()
    for entity_id in entities:
        assert hass.states.get(entity_id) is None


async def test_qr_camera_shows_the_key_only_once_enabled(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    assert not hass.states.async_all("camera")

    registry = er.async_get(hass)
    (entity_id,) = [e for e in guest_entities(hass) if e.startswith("camera.")]
    entity = registry.async_get(entity_id)
    assert entity is not None
    assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    registry.async_update_entity(entity_id, disabled_by=None)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    image = await async_get_image(hass, entity_id)
    assert image.content.startswith(b"\xff\xd8")  # JPEG


async def test_failed_fetch_keeps_guest_entities(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    entities = guest_entities(hass)

    cloud.fail_with = 503
    await next_guest_poll(hass)

    assert guest_entities(hass) == entities


async def test_guest_back_after_removal_gets_entities_again(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    cloud.guests.clear()
    await next_guest_poll(hass)

    cloud.guests.append(dict(GUEST))
    await next_guest_poll(hass)

    assert len(guest_entities(hass)) == 2


async def test_guest_deleted_while_stopped_is_removed_at_startup(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    registry = er.async_get(hass)
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(guest_entities(hass)) == 2  # still in the registry

    cloud.guests.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert guest_entities(hass) == set()
    # The device's own sensors stay.
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{DEVICE_ID}_firmware")


async def test_ttl_as_seconds_left(hass: HomeAssistant, cloud: FakeMaveoApi) -> None:
    """docs/rest-api.md gives ttl as seconds left in one place, a timestamp in another."""
    cloud.guests.append(dict(GUEST, ttl="7200"))
    await add_entry_via_flow(hass)

    (sensor,) = [
        s for s in hass.states.async_all("sensor") if s.name.endswith(USER_ID[:8])
    ]
    assert sensor.state in {"2h 0m", "1h 59m"}
    expires = dt_util.parse_datetime(sensor.attributes["expires_at"])
    assert expires is not None
    assert abs(expires.timestamp() - (time.time() + 7200)) < 60


def test_expires_at_reads_both_forms() -> None:
    def guest(ttl: str) -> GuestUser:
        return GuestUser(USER_ID, "t", "0", ttl, fetched_at=1_800_000_000.0)

    assert guest("4102444800").expires_at == 4102444800.0
    assert guest("3600").expires_at == 1_800_003_600.0
    assert guest("token expired").expires_at is None
    assert guest("token expired").is_expired()
    assert guest("3600").is_expired(now=1_800_003_600.0)
    assert not guest("3600").is_expired(now=1_800_003_599.0)


async def test_key_takes_the_name_of_the_phone_that_claims_it(
    hass: HomeAssistant, cloud: FakeMaveoApi
) -> None:
    cloud.guests.append(dict(GUEST))
    await add_entry_via_flow(hass)
    entity_id = f"sensor.garage_guest_{USER_ID[:8].rstrip('-').replace('-', '_')}"
    sensor = hass.states.get(entity_id)
    assert sensor is not None
    assert sensor.name == f"Garage Guest {USER_ID[:8]}"

    cloud.guests[0]["nametag1"] = "Pixel"
    await next_guest_poll(hass)
    sensor = hass.states.get(entity_id)
    assert sensor is not None
    assert sensor.name == "Garage Guest Pixel"
