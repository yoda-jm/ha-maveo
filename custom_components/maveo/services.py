"""Maveo services — create and remove guest keys.

A guest link opens the garage, so both services are admin-only and the link is
only returned to the caller, not shown in a notification every user can see.
Same approach as Mark Wallsgrove's fork (markwallsgrove/ha-maveo, PR 1).
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import voluptuous as vol
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service import async_register_admin_service

from .client import RIGHTS_ADMIN, RIGHTS_RESTRICTED, APIError
from .const import DOMAIN, SERVICE_CREATE_GUEST, SERVICE_REMOVE_GUEST
from .data import MaveoData
from .errors import translated

_LOGGER = logging.getLogger(__name__)

# Any: see config_flow.py.
_CREATE_SCHEMA: Any = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Optional("ttl_hours", default=24): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=720)
        ),
        vol.Optional("admin", default=False): cv.boolean,
    }
)

_REMOVE_SCHEMA: Any = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Required("user_id"): cv.string,
    }
)


def _find_stick(hass: HomeAssistant, device_id: str) -> tuple[MaveoData, str]:
    """Return the entry data and Maveo ID of a loaded stick.

    `device_id` is a Home Assistant device, as the device picker gives it, or
    the Maveo ID, as the services took it before.
    """
    maveo_ids = {device_id}
    if (device := dr.async_get(hass).async_get(device_id)) is not None:
        maveo_ids = {i for domain, i in device.identifiers if domain == DOMAIN}
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        data: MaveoData = entry.runtime_data
        for maveo_id in maveo_ids & data.devices.keys():
            return data, maveo_id
    raise translated(ServiceValidationError, "device_not_found", device_id=device_id)


def async_register_services(hass: HomeAssistant) -> None:
    """Register the Maveo services."""

    async def _create_guest(call: ServiceCall) -> ServiceResponse:
        data, device_id = _find_stick(hass, call.data["device_id"])
        ttl_hours = call.data["ttl_hours"]
        rights = RIGHTS_ADMIN if call.data["admin"] else RIGHTS_RESTRICTED

        await data.session.async_ensure_valid_for_action()
        client = data.session.client
        try:
            guest = await hass.async_add_executor_job(
                client.add_guest_user, device_id, ttl_hours * 3600, rights
            )
        except APIError as err:
            raise translated(HomeAssistantError, "guest_create_failed", err) from err

        # Refresh guest coordinator so new entities appear
        await data.guest_coordinators[device_id].async_request_refresh()

        # Build share link (GPS + name from device coordinator)
        device_data = data.coordinators[device_id].data
        lat = device_data.get("gps_lat") or 0.0
        lng = device_data.get("gps_lng") or 0.0
        name = device_data.get("device_name") or data.devices[device_id].name
        link = await hass.async_add_executor_job(
            lambda: client.generate_guest_link(
                guest, device_id, name,
                location_name=name, latitude=lat, longitude=lng,
            )
        )

        _LOGGER.info(
            "Guest key created for device %s: user_id=%s rights=%s ttl=%dh",
            device_id, guest.user_id, rights, ttl_hours,
        )
        if not call.return_response:
            return None
        expires_at = guest.expires_at
        return {
            "user_id": guest.user_id,
            "link": link,
            "expires_at": (
                datetime.fromtimestamp(expires_at, tz=UTC).isoformat()
                if expires_at is not None
                else None
            ),
        }

    async def _remove_guest(call: ServiceCall) -> None:
        data, device_id = _find_stick(hass, call.data["device_id"])
        user_id = call.data["user_id"]
        await data.session.async_ensure_valid_for_action()
        client = data.session.client
        try:
            await hass.async_add_executor_job(
                client.remove_guest_user, device_id, user_id
            )
        except APIError as err:
            raise translated(HomeAssistantError, "guest_remove_failed", err) from err

        await data.guest_coordinators[device_id].async_request_refresh()

        _LOGGER.info("Guest %s removed from device %s", user_id, device_id)

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_CREATE_GUEST,
        _create_guest,
        schema=_CREATE_SCHEMA,
        # Optional: a script that does not need the link still works.
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_REMOVE_GUEST, _remove_guest, schema=_REMOVE_SCHEMA
    )
