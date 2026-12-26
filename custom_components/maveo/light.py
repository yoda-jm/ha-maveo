"""Maveo garage light entity."""
from __future__ import annotations

from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.client import Device
from .api.iot import Command
from .coordinator import MaveoDeviceCoordinator
from .data import MaveoConfigEntry
from .entity import MaveoEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: MaveoConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = entry.runtime_data
    async_add_entities(
        MaveoGarageLight(coord, data.devices[device_id])
        for device_id, coord in data.coordinators.items()
    )


class MaveoGarageLight(MaveoEntity, LightEntity):
    """Maveo garage light."""

    _attr_translation_key = "garage_light"
    _attr_color_mode = ColorMode.ONOFF

    def __init__(self, coordinator: MaveoDeviceCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "light")
        self._attr_supported_color_modes = {ColorMode.ONOFF}

    @property
    def is_on(self) -> bool | None:
        val = self.state_data.get("light_on")
        return bool(val) if val is not None else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command(Command.LIGHT_ON)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_command(Command.LIGHT_OFF)
