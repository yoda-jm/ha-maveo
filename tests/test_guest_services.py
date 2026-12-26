"""The guest key services, against the fake cloud.

The admin-only, response and secret-handling tests are adapted from the ones
Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo/pull/1.
"""

from __future__ import annotations

import pytest
from homeassistant.auth.models import User
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from custom_components.maveo.api.client import GuestUser, decode_guest_link

from .fakes import DEVICE_ID, FakeMaveoApi


async def test_create_guest_returns_the_link_to_the_caller_only(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    response = await hass.services.async_call(
        "maveo",
        "create_guest",
        {"device_id": DEVICE_ID, "ttl_hours": 2},
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    (guest,) = cloud.guests
    request = next(r for r in cloud.requests if r["command"] == "add_user")
    assert request["ttl"] == 2 * 3600
    assert request["rights"] == 0

    assert response is not None
    assert response["user_id"] == guest["userid"]
    assert response["expires_at"] == "2100-01-01T00:00:00+00:00"
    assert guest["token"] in decode_guest_link(str(response["link"])).values()

    # A notification would show the link to every user.
    assert not hass.data.get("persistent_notification")

    # The new guest shows up without waiting for the next poll.
    assert any(guest["userid"][:8] in s.name for s in hass.states.async_all("sensor"))


async def test_create_guest_works_without_asking_for_the_response(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    await hass.services.async_call(
        "maveo", "create_guest", {"device_id": DEVICE_ID}, blocking=True
    )
    assert len(cloud.guests) == 1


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


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("create_guest", {"device_id": DEVICE_ID}),
        ("remove_guest", {"device_id": DEVICE_ID, "user_id": "u-1"}),
    ],
)
async def test_guest_services_are_admin_only(
    hass: HomeAssistant,
    entry: ConfigEntry,
    cloud: FakeMaveoApi,
    hass_read_only_user: User,
    service: str,
    data: dict[str, str],
) -> None:
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "maveo",
            service,
            data,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert not {"add_user", "remove_user"} & set(cloud.commands())


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("create_guest", {"device_id": DEVICE_ID}),
        ("remove_guest", {"device_id": DEVICE_ID, "user_id": "u-1"}),
    ],
)
async def test_errors_reach_the_caller_without_the_reply_body(
    hass: HomeAssistant,
    entry: ConfigEntry,
    cloud: FakeMaveoApi,
    caplog: pytest.LogCaptureFixture,
    service: str,
    data: dict[str, str],
) -> None:
    cloud.fail_with = 503
    with pytest.raises(HomeAssistantError, match="HTTP 503") as err:
        await hass.services.async_call("maveo", service, data, blocking=True)
    # The fake's reply body.
    assert "service unavailable" not in str(err.value)
    assert "service unavailable" not in caplog.text


async def test_unknown_device_is_refused(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    with pytest.raises(ServiceValidationError, match="not found"):
        await hass.services.async_call(
            "maveo", "create_guest", {"device_id": "0"}, blocking=True
        )


async def test_services_take_the_device_the_picker_gives(
    hass: HomeAssistant, entry: ConfigEntry, cloud: FakeMaveoApi
) -> None:
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    await hass.services.async_call(
        "maveo", "create_guest", {"device_id": device.id}, blocking=True
    )
    request = next(r for r in cloud.requests if r["command"] == "add_user")
    assert request["deviceid"] == DEVICE_ID

    await hass.services.async_call(
        "maveo",
        "remove_guest",
        {"device_id": device.id, "user_id": cloud.guests[0]["userid"]},
        blocking=True,
    )
    assert cloud.guests == []


async def test_services_exist_before_an_account_is_loaded(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "maveo", {})
    assert hass.services.has_service("maveo", "create_guest")
    with pytest.raises(ServiceValidationError, match="not loaded"):
        await hass.services.async_call(
            "maveo", "create_guest", {"device_id": DEVICE_ID}, blocking=True
        )


def test_guest_repr_hides_the_token() -> None:
    assert "secret" not in repr(GuestUser("u-1", "secret", "0", "0"))
