"""Maveo connectivity binary sensor."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.client import Device
from .coordinator import MaveoDeviceCoordinator
from .data import MaveoConfigEntry
from .entity import MaveoEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: MaveoConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = entry.runtime_data
    async_add_entities(
        MaveoConnectivity(coord, data.devices[device_id])
        for device_id, coord in data.coordinators.items()
    )


class MaveoConnectivity(MaveoEntity, BinarySensorEntity):
    """Maveo cloud connectivity sensor."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "connectivity"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MaveoDeviceCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "connectivity")

    @property
    def available(self) -> bool:
        """Also while the stick is offline, to say so."""
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        return bool(self.state_data["online"])
