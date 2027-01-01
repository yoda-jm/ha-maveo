"""Diagnostics for Maveo, with credentials, location and network details redacted.

Adapted from the diagnostics Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/yoda-jm/ha-maveo/pull/17.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .coordinator import MaveoDeviceCoordinator
from .data import MaveoConfigEntry

TO_REDACT = {
    "email",
    "password",
    "refresh_token",
    "token",
    "serial",
    "ht_serial",
    "gps_lat",
    "gps_lng",
    "wifi_ssid",
    "wifi_ip",
    "wifi_mac",
    "nametag1",
    "user_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MaveoConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data = entry.runtime_data
    auth = data.session.auth
    # Error messages can quote request payloads; keep account identifiers out.
    secrets = [s for s in (entry.data["email"], auth.identity_id) if s]

    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "credentials_expire_at": auth.expiration.isoformat(),
        "devices": {
            device_id: {
                "device": asdict(device),
                "state": _coordinator(
                    data.coordinators[device_id], secrets
                ),
                "last_mqtt_error": _mqtt_error(
                    data.coordinators[device_id], secrets
                ),
                "missed_polls": data.coordinators[
                    device_id
                ].missed_polls,
                "mqtt": _mqtt_link(data.coordinators[device_id]),
                "guests": _coordinator(
                    data.guest_coordinators[device_id], secrets
                ),
            }
            for device_id, device in data.devices.items()
        },
    }


def _coordinator(
    coordinator: DataUpdateCoordinator[Any], secrets: list[str]
) -> dict[str, Any]:
    """Health and redacted data of one coordinator."""
    data = coordinator.data
    if isinstance(data, list):
        data = [asdict(item) for item in data]
    error = coordinator.last_exception
    return {
        "last_update_success": coordinator.last_update_success,
        "last_error": _scrub(f"{type(error).__name__}: {error}", secrets)
        if error
        else None,
        "data": async_redact_data(data, TO_REDACT) if data is not None else None,
    }


def _mqtt_error(coordinator: MaveoDeviceCoordinator, secrets: list[str]) -> str | None:
    """Why the last MQTT poll failed; the coordinator keeps the entity offline."""
    error = coordinator.last_mqtt_error
    return _scrub(error, secrets) if error else None


def _mqtt_link(coordinator: MaveoDeviceCoordinator) -> dict[str, Any]:
    """State of the kept-open MQTT connection (#15)."""
    link = coordinator.link
    return {
        "open": link.is_open,
        "connections_opened": link.connections,
        "last_connection_lifetime_s": (
            round(link.last_lifetime) if link.last_lifetime is not None else None
        ),
    }


def _scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text
