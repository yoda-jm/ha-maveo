"""Maveo garage door cover entity."""
from __future__ import annotations

from typing import Any

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.client import Device
from .api.iot import (
    DOOR_CLOSED,
    DOOR_CLOSING,
    DOOR_INTERMEDIATE_CLOSED,
    DOOR_INTERMEDIATE_OPEN,
    DOOR_OPENING,
    DOOR_POSITION_NAMES,
    DOOR_STOPPED,
    Command,
)
from .coordinator import MaveoDeviceCoordinator
from .data import MaveoConfigEntry
from .entity import MaveoEntity

# Positions between the end stops: stopped mid-travel, or at a learned
# intermediate position (6 is where the ventilation command goes).
_BETWEEN_END_STOPS = (DOOR_STOPPED, DOOR_INTERMEDIATE_OPEN, DOOR_INTERMEDIATE_CLOSED)


PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: MaveoConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = entry.runtime_data
    async_add_entities(
        MaveoGarageDoor(coord, data.devices[device_id])
        for device_id, coord in data.coordinators.items()
    )


class MaveoGarageDoor(MaveoEntity, CoverEntity):
    """Maveo garage door."""

    _attr_device_class = CoverDeviceClass.GARAGE
    _attr_supported_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    )
    _attr_translation_key = "garage_door"

    def __init__(self, coordinator: MaveoDeviceCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "cover")

    @property
    def is_closed(self) -> bool | None:
        # Home Assistant reports a cover that is not closed as "open", even
        # part-way: a door stopped mid-travel or at an intermediate position
        # is open. "unknown" is kept for when the stick did not answer (#14).
        pos = self.state_data.get("door_position")
        return None if pos is None else bool(pos == DOOR_CLOSED)

    @property
    def assumed_state(self) -> bool:
        # Between the end stops the door can go both ways. Without this, the
        # frontend may grey out Open because the state is "open" (#13, #14).
        pos = self.state_data.get("door_position")
        return pos in _BETWEEN_END_STOPS

    @property
    def is_opening(self) -> bool:
        return bool(self.state_data["door_position"] == DOOR_OPENING)

    @property
    def is_closing(self) -> bool:
        return bool(self.state_data["door_position"] == DOOR_CLOSING)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.state_data
        attrs: dict[str, Any] = {
            "position_name": DOOR_POSITION_NAMES.get(data["door_position"], "unknown")
        }
        if data.get("ime_open") is not None:
            attrs["intermediate_open_configured"]  = data["ime_open"]
            attrs["intermediate_close_configured"] = data["ime_close"]
        return attrs

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command(Command.GARAGE_OPEN)

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command(Command.GARAGE_CLOSE)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        # AtoS_g 0 stops a moving door in either direction; sent to a door at
        # rest it does nothing (#1). 473248b removed it on a wrong reading.
        await self.coordinator.async_send_command(Command.GARAGE_STOP)
