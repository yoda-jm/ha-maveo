"""Maveo garage location entity — shows the stick's GPS on the HA map."""
from __future__ import annotations

from homeassistant.components.device_tracker import SourceType, TrackerEntity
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
        MaveoGarageLocation(coord, data.devices[device_id])
        for device_id, coord in data.coordinators.items()
        # Only create location entity if GPS data will be available (optimistic)
    )


class MaveoGarageLocation(MaveoEntity, TrackerEntity):
    """Device tracker for the garage location."""

    _attr_translation_key = "location"
    _attr_source_type = SourceType.GPS

    def __init__(self, coordinator: MaveoDeviceCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "location")

    @property
    def available(self) -> bool:
        data = self.state_data
        return data.get("gps_lat") is not None and data.get("gps_lng") is not None

    @property
    def latitude(self) -> float | None:
        return self.state_data.get("gps_lat")

    @property
    def longitude(self) -> float | None:
        return self.state_data.get("gps_lng")

    @property
    def location_accuracy(self) -> int:
        return 0

    @property
    def battery_level(self) -> int | None:
        return None
