"""Maveo Home Assistant integration."""
from __future__ import annotations

import asyncio
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .auth import AuthError, InvalidCredentials, authenticate
from .client import APIError, MaveoClient
from .config import Region, get_config
from .const import DOMAIN, PLATFORMS
from .coordinator import MaveoAccountCoordinator, MaveoDeviceCoordinator
from .errors import translated
from .guest_coordinator import MaveoGuestCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services, even if no account can be loaded yet."""
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Maveo from a config entry."""
    email = entry.data["email"]
    password = entry.data["password"]
    region = Region(entry.data.get("region", "EU"))
    config = get_config(region)

    try:
        auth = await hass.async_add_executor_job(
            authenticate, email, password, config
        )
    except InvalidCredentials as err:
        raise translated(ConfigEntryAuthFailed, "auth_failed", err) from err
    except AuthError as err:
        raise translated(ConfigEntryNotReady, "cloud_unreachable", err) from err

    client = MaveoClient(auth, config)

    try:
        devices = await hass.async_add_executor_job(client.list_devices)
    except APIError as err:
        raise translated(ConfigEntryNotReady, "cloud_unreachable", err) from err

    # An account can sign in and still own no stick in this cloud: a Maveo
    # Box, a door shared by someone else, or the other region (#6, #11).
    # The entry then loads with no entity, so say why in Repairs.
    issue_id = f"no_devices_{entry.entry_id}"
    if devices:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    else:
        _LOGGER.warning(
            "The Maveo cloud lists no device for account %s (region %s)",
            email,
            region.value,
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="no_devices",
            translation_placeholders={"email": email, "region": region.value},
            learn_more_url="https://github.com/yoda-jm/ha-maveo#no-device-found",
        )

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {
        "auth":              auth,
        "email":             email,
        "password":          password,
        "config":            config,
        "client":            client,
        "devices":           {d.id: d for d in devices},
        "coordinators":      {},
        "guest_coordinators": {},
        # Serializes credential refreshes across the coordinators sharing
        # this account (see MaveoDeviceCoordinator._refresh_auth_if_needed).
        "auth_lock":         asyncio.Lock(),
    }

    for device in devices:
        coord = MaveoDeviceCoordinator(hass, entry, device.id)
        await coord.async_config_entry_first_refresh()
        hass.data[DOMAIN][entry.entry_id]["coordinators"][device.id] = coord

        guest_coord = MaveoGuestCoordinator(hass, entry, device.id)
        await guest_coord.async_config_entry_first_refresh()
        hass.data[DOMAIN][entry.entry_id]["guest_coordinators"][device.id] = guest_coord

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for coord in hass.data[DOMAIN][entry.entry_id]["coordinators"].values():
        _show_device_details(hass, entry, coord)

    account = MaveoAccountCoordinator(hass, entry, {d.id for d in devices})
    # The coordinator only polls while something listens to it.
    entry.async_on_unload(account.async_add_listener(lambda: None))
    return True


@callback
def _show_device_details(
    hass: HomeAssistant, entry: ConfigEntry, coord: MaveoDeviceCoordinator
) -> None:
    """Keep the firmware and serial number of a stick's device page current."""
    registry = dr.async_get(hass)

    @callback
    def _update() -> None:
        data = coord.data or {}
        details = {
            field: str(data[key])
            for field, key in (("sw_version", "firmware"), ("serial_number", "serial"))
            if data.get(key)
        }
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            if details and (DOMAIN, coord.device_id) in device.identifiers:
                registry.async_update_device(device.id, **details)

    entry.async_on_unload(coord.async_add_listener(_update))
    _update()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Let the user delete the device of a stick that left the account."""
    loaded = hass.data[DOMAIN][entry.entry_id]["devices"]
    return not any(
        domain == DOMAIN and device_id in loaded
        for domain, device_id in device.identifiers
    )


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the repair issue of a removed account."""
    ir.async_delete_issue(hass, DOMAIN, f"no_devices_{entry.entry_id}")
