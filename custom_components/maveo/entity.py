"""Base entity of a Maveo stick."""
from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.client import Device, GuestUser
from .const import DOMAIN
from .coordinator import MaveoDeviceCoordinator
from .guest_coordinator import MaveoGuestCoordinator


def maveo_device_info(device: Device) -> DeviceInfo:
    """Device page shared by all the entities of a stick."""
    return DeviceInfo(
        identifiers={(DOMAIN, device.id)},
        name=device.name,
        manufacturer="Marantec",
        model="Maveo",
    )


class MaveoEntity(CoordinatorEntity[MaveoDeviceCoordinator]):
    """An entity that shows the state of a stick."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: MaveoDeviceCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{device.id}_{key}"
        self._attr_device_info = maveo_device_info(device)

    @property
    def state_data(self) -> dict[str, Any]:
        """The last values read from the stick."""
        return self.coordinator.data

    @property
    def available(self) -> bool:
        return super().available and bool(self.state_data["online"])


class MaveoGuestEntity(CoordinatorEntity[MaveoGuestCoordinator]):
    """An entity that shows a guest key, named after the phone that uses it."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MaveoGuestCoordinator,
        device: Device,
        user_id: str,
        unique_id: str,
    ) -> None:
        super().__init__(coordinator)
        self.user_id = user_id
        self._attr_unique_id = unique_id
        self._attr_device_info = maveo_device_info(device)
        self._set_label()

    def _get_guest(self) -> GuestUser | None:
        return next(
            (g for g in self.coordinator.data if g.user_id == self.user_id), None
        )

    def _set_label(self) -> None:
        guest = self._get_guest()
        label = (guest.nametag1 if guest else "") or self.user_id[:8]
        self._attr_translation_placeholders = {"guest": label}

    @callback
    def _handle_coordinator_update(self) -> None:
        self._set_label()
        # Home Assistant computes the name once; a guest sets it later, when
        # the key is first used.
        self.__dict__.pop("name", None)
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        return super().available and self._get_guest() is not None
