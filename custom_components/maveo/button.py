"""Maveo ventilation button."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MaveoDeviceCoordinator
from .iot import DOOR_OPEN, Command


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    edata = hass.data[DOMAIN][entry.entry_id]
    # Without a learned intermediate OPEN position the drive can run past it
    # and open the door fully (maveo FAQ), so no button for those doors.
    async_add_entities(
        MaveoVentilateButton(coord, edata["devices"][device_id])
        for device_id, coord in edata["coordinators"].items()
        if (coord.data or {}).get("ime_open") is not False
    )


class MaveoVentilateButton(CoordinatorEntity[MaveoDeviceCoordinator], ButtonEntity):
    """Move the door to its ventilation position (AtoS_g 3).

    The stick then reports door position 6. The drive needs a learned
    intermediate OPEN position, and per maveo it never goes to the
    ventilation position from fully open.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "ventilate"
    _attr_icon = "mdi:weather-windy"

    def __init__(self, coordinator: MaveoDeviceCoordinator, device) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device_id}_ventilate"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.device_id)},
            "name": device.name,
            "manufacturer": "Marantec",
            "model": "Maveo",
        }

    @property
    def available(self) -> bool:
        data = self.coordinator.data or {}
        return bool(data.get("online")) and data.get("ime_open") is not False

    async def async_press(self) -> None:
        if (self.coordinator.data or {}).get("door_position") == DOOR_OPEN:
            raise HomeAssistantError(
                "The drive does not go to the ventilation position from fully "
                "open. Close the door first."
            )
        await self.coordinator.async_send_command(Command.GARAGE_VENTILATE)
