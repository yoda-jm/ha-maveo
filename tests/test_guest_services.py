"""The guest key services, against the fake cloud."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .fakes import DEVICE_ID, FakeMaveoApi


async def test_create_guest_notifies_with_the_share_link(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    await hass.services.async_call(
        "maveo", "create_guest", {"device_id": DEVICE_ID, "ttl_hours": 2}, blocking=True
    )
    await hass.async_block_till_done()

    assert len(cloud.guests) == 1
    request = next(r for r in cloud.requests if r["command"] == "add_user")
    assert request["ttl"] == 2 * 3600
    assert request["rights"] == 0

    notifications = hass.data["persistent_notification"]
    (notification,) = notifications.values()
    assert notification["title"] == "Maveo — Guest key created"
    assert "https://deeplink.marantec-cloud.de?data=" in notification["message"]

    # The new guest shows up without waiting for the next poll.
    assert hass.states.async_all("camera")


async def test_remove_guest(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    await hass.services.async_call(
        "maveo", "create_guest", {"device_id": DEVICE_ID}, blocking=True
    )
    user_id = cloud.guests[0]["userid"]

    await hass.services.async_call(
        "maveo",
        "remove_guest",
        {"device_id": DEVICE_ID, "user_id": user_id},
        blocking=True,
    )

    assert cloud.guests == []
