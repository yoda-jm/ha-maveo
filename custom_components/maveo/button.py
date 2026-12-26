"""Maveo ventilation button."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.client import Device
from .api.iot import DOOR_INTERMEDIATE_CLOSED, DOOR_INTERMEDIATE_OPEN, Command
from .coordinator import MaveoDeviceCoordinator
from .data import MaveoConfigEntry
from .entity import MaveoEntity
from .errors import translated

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: MaveoConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = entry.runtime_data
    # Without a learned intermediate OPEN position the drive can run past it
    # and open the door fully (maveo FAQ), so no button for those doors.
    async_add_entities(
        MaveoVentilateButton(coord, data.devices[device_id])
        for device_id, coord in data.coordinators.items()
        if (coord.data or {}).get("ime_open") is not False
    )


class MaveoVentilateButton(MaveoEntity, ButtonEntity):
    """Move the door to its ventilation position (AtoS_g 3).

    The stick then reports door position 6. The drive needs a learned
    intermediate OPEN position. It also goes there from fully open (tested
    by @nilbaer on a Comfort 380, PR #26).
    """

    _attr_translation_key = "ventilate"

    def __init__(self, coordinator: MaveoDeviceCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "ventilate")

    @property
    def available(self) -> bool:
        data = self.state_data
        return bool(data.get("online")) and data.get("ime_open") is not False

    async def async_press(self) -> None:
        # At either intermediate position, AtoS_g 3 closes the door
        # completely (tested by @nilbaer, PR #26): a Ventilate button must
        # not do that.
        position = self.state_data.get("door_position")
        if position == DOOR_INTERMEDIATE_CLOSED:
            raise translated(HomeAssistantError, "already_ventilating")
        if position == DOOR_INTERMEDIATE_OPEN:
            raise translated(HomeAssistantError, "ventilate_would_close")
        await self.coordinator.async_send_command(Command.GARAGE_VENTILATE)
