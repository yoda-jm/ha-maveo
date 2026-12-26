"""Maveo Home Assistant integration."""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .auth import AuthError, InvalidCredentials
from .client import APIError
from .const import DOMAIN, PLATFORMS
from .coordinator import MaveoAccountCoordinator, MaveoDeviceCoordinator
from .data import MaveoConfigEntry, MaveoData
from .errors import translated
from .guest_coordinator import MaveoGuestCoordinator
from .services import async_register_services
from .session import MaveoSession

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services, even if no account can be loaded yet."""
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MaveoConfigEntry) -> bool:
    """Set up Maveo from a config entry."""
    session = MaveoSession(hass, entry)
    try:
        await session.async_sign_in()
    except InvalidCredentials as err:
        raise translated(ConfigEntryAuthFailed, "auth_failed", err) from err
    except AuthError as err:
        raise translated(ConfigEntryNotReady, "cloud_unreachable", err) from err

    try:
        devices = await hass.async_add_executor_job(session.client.list_devices)
    except APIError as err:
        raise translated(ConfigEntryNotReady, "cloud_unreachable", err) from err

    # An account can sign in and still own no stick in this cloud: a Maveo
    # Box, a door shared by someone else, or the other region (#6, #11).
    # The entry then loads with no entity, so say why in Repairs.
    email = entry.data["email"]
    region = entry.data.get("region", "EU")
    issue_id = f"no_devices_{entry.entry_id}"
    if devices:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    else:
        _LOGGER.warning(
            "The Maveo cloud lists no device for account %s (region %s)",
            email,
            region,
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="no_devices",
            translation_placeholders={"email": email, "region": region},
            learn_more_url="https://github.com/yoda-jm/ha-maveo#no-device-found",
        )

    data = MaveoData(session, {d.id: d for d in devices})
    entry.runtime_data = data
    for device_id in data.devices:
        coord = MaveoDeviceCoordinator(hass, entry, device_id)
        await coord.async_config_entry_first_refresh()
        data.coordinators[device_id] = coord

        guest_coord = MaveoGuestCoordinator(hass, entry, device_id)
        await guest_coord.async_config_entry_first_refresh()
        data.guest_coordinators[device_id] = guest_coord

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for coord in data.coordinators.values():
        _show_device_details(hass, entry, coord)

    account = MaveoAccountCoordinator(hass, entry, set(data.devices))
    # The coordinator only polls while something listens to it.
    entry.async_on_unload(account.async_add_listener(lambda: None))
    return True


@callback
def _show_device_details(
    hass: HomeAssistant, entry: MaveoConfigEntry, coord: MaveoDeviceCoordinator
) -> None:
    """Keep the firmware and serial number of a stick's device page current."""
    registry = dr.async_get(hass)

    @callback
    def _update() -> None:
        data = coord.data
        firmware, serial = data["firmware"], data["serial"]
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            if (DOMAIN, coord.device_id) in device.identifiers:
                registry.async_update_device(
                    device.id,
                    sw_version=firmware or device.sw_version,
                    serial_number=serial or device.serial_number,
                )

    entry.async_on_unload(coord.async_add_listener(_update))
    _update()


async def async_unload_entry(hass: HomeAssistant, entry: MaveoConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: MaveoConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Let the user delete the device of a stick that left while Home Assistant was off."""
    loaded = entry.runtime_data.devices
    return not any(
        domain == DOMAIN and device_id in loaded
        for domain, device_id in device.identifiers
    )


async def async_remove_entry(hass: HomeAssistant, entry: MaveoConfigEntry) -> None:
    """Drop the repair issue of a removed account."""
    ir.async_delete_issue(hass, DOMAIN, f"no_devices_{entry.entry_id}")
