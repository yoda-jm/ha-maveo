"""Runtime data of a Maveo config entry."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

from .api.client import Device
from .session import MaveoSession

if TYPE_CHECKING:
    from .coordinator import MaveoDeviceCoordinator
    from .guest_coordinator import MaveoGuestCoordinator


@dataclass
class MaveoData:
    """The session of an account, its sticks and their coordinators, by stick ID."""

    session: MaveoSession
    devices: dict[str, Device]
    coordinators: dict[str, MaveoDeviceCoordinator] = field(default_factory=dict)
    guest_coordinators: dict[str, MaveoGuestCoordinator] = field(default_factory=dict)


type MaveoConfigEntry = ConfigEntry[MaveoData]
