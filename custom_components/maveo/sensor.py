"""Maveo sensor entities — device sensors and dynamic guest sensors."""
from __future__ import annotations

import time
from abc import abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api.client import Device
from .coordinator import MaveoDeviceCoordinator
from .data import MaveoConfigEntry
from .door import Direction, Origin, Travel
from .entity import MaveoEntity, MaveoGuestEntity
from .guest_coordinator import MaveoGuestCoordinator, async_track_guest_entities

# ---------------------------------------------------------------------------
# Device sensors
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MaveoSensorDescription(SensorEntityDescription):
    data_key: str = ""
    availability_key: str | None = None  # coordinator data key that must be truthy


DEVICE_SENSORS: tuple[MaveoSensorDescription, ...] = (
    MaveoSensorDescription(
        key="firmware",
        translation_key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        data_key="firmware",
    ),
    MaveoSensorDescription(
        key="ttc",
        translation_key="ttc",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement="min",
        state_class=SensorStateClass.MEASUREMENT,
        data_key="ttc_minutes",
    ),
    MaveoSensorDescription(
        key="rssi",
        translation_key="rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement="dBm",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        data_key="wifi_rssi",
    ),
    MaveoSensorDescription(
        key="buzzer",
        translation_key="buzzer",
        device_class=SensorDeviceClass.ENUM,
        options=["on", "off"],
        entity_category=EntityCategory.DIAGNOSTIC,
        data_key="buzzer_on",
    ),
    MaveoSensorDescription(
        key="stick_type",
        translation_key="stick_type",
        device_class=SensorDeviceClass.ENUM,
        options=["bluefi", "connect"],
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        data_key="is_bluefi",
    ),
    # Outdoor weather (requires GPS to be configured on the stick)
    MaveoSensorDescription(
        key="weather_temperature",
        translation_key="weather_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement="°C",
        state_class=SensorStateClass.MEASUREMENT,
        data_key="weather_temperature",
        availability_key="has_gps",
    ),
    MaveoSensorDescription(
        key="weather_humidity",
        translation_key="weather_humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        data_key="weather_humidity",
        availability_key="has_gps",
    ),
    # H+T sensor status entity (always visible, metadata as attributes)
    MaveoSensorDescription(
        key="ht_sensor",
        translation_key="ht_sensor",
        device_class=SensorDeviceClass.ENUM,
        options=["paired", "not_paired"],
        entity_category=EntityCategory.DIAGNOSTIC,
        data_key="ht_sensor_paired",
    ),
    # Indoor H+T sensor readings (requires sensor to be paired)
    MaveoSensorDescription(
        key="indoor_temperature",
        translation_key="indoor_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement="°C",
        state_class=SensorStateClass.MEASUREMENT,
        data_key="ht_temperature",
        availability_key="ht_sensor_paired",
    ),
    MaveoSensorDescription(
        key="indoor_humidity",
        translation_key="indoor_humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        data_key="ht_humidity",
        availability_key="ht_sensor_paired",
    ),
    MaveoSensorDescription(
        key="indoor_battery",
        translation_key="indoor_battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        data_key="ht_battery",
        availability_key="ht_sensor_paired",
    ),
)


# States of the sensors that read a true or false value, which stay unknown
# until the stick sent it.
_STATES: dict[str, dict[bool | None, str]] = {
    "buzzer": {True: "on", False: "off"},
    "stick_type": {True: "bluefi", False: "connect"},
    "ht_sensor": {True: "paired", False: "not_paired"},
}

# Extra attributes of a sensor, and where they are read.
_ATTRIBUTES: dict[str, dict[str, str]] = {
    "rssi": {"ssid": "wifi_ssid", "ip": "wifi_ip", "mac": "wifi_mac"},
    "ht_sensor": {
        name: f"ht_{name}"
        for name in (
            "temperature",
            "humidity",
            "battery",
            "last_update",
            "name",
            "manufacturer",
            "model",
            "serial",
            "firmware_rev",
            "software_rev",
            "hardware_rev",
        )
    },
}

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: MaveoConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = entry.runtime_data

    # Static device sensors
    entities: list[SensorEntity] = []
    for device_id, coord in data.coordinators.items():
        device = data.devices[device_id]
        for desc in DEVICE_SENSORS:
            entities.append(MaveoDeviceSensor(coord, device, desc))
        entities.extend(
            [
                MaveoTravelTimeSensor(coord, device, "open_duration", Direction.OPEN),
                MaveoTravelTimeSensor(coord, device, "close_duration", Direction.CLOSE),
                MaveoOpeningsSensor(coord, device, "open_count", Direction.OPEN),
                MaveoMoveOriginSensor(coord, device, "move_origin"),
            ]
        )
    async_add_entities(entities)

    # Dynamic guest sensors — one per guest, created as they appear
    for device_id, guest_coord in data.guest_coordinators.items():
        device = data.devices[device_id]
        async_track_guest_entities(
            hass,
            entry,
            guest_coord,
            "sensor",
            partial(guest_sensor_unique_id, device_id),
            partial(MaveoGuestSensor, guest_coord, device=device),
            async_add_entities,
        )


# ---------------------------------------------------------------------------
# Device sensor entity
# ---------------------------------------------------------------------------

class MaveoDeviceSensor(MaveoEntity, SensorEntity):
    """A single device diagnostic sensor."""

    entity_description: MaveoSensorDescription

    def __init__(
        self,
        coordinator: MaveoDeviceCoordinator,
        device: Device,
        description: MaveoSensorDescription,
    ) -> None:
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        key = self.entity_description.availability_key
        return super().available and (key is None or bool(self.state_data[key]))

    @property
    def native_value(self) -> Any:
        value = self.state_data[self.entity_description.data_key]
        if (states := _STATES.get(self.entity_description.key)) is not None:
            return states.get(value)
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            name: self.state_data[key]
            for name, key in _ATTRIBUTES.get(self.entity_description.key, {}).items()
            if self.state_data[key] is not None
        }


# ---------------------------------------------------------------------------
# Door travel sensors
# ---------------------------------------------------------------------------

class _DoorSensor(MaveoEntity, RestoreSensor):
    """A value worked out from the door's movements, kept across restarts."""

    def __init__(
        self, coordinator: MaveoDeviceCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, device, key)
        self._attr_translation_key = key

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._track()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._track()
        super()._handle_coordinator_update()

    @abstractmethod
    def _track(self) -> None:
        """Take the door's last movement into account."""


class _DoorTravelSensor(_DoorSensor):
    """A value updated by each door travel in one direction."""

    def __init__(
        self,
        coordinator: MaveoDeviceCoordinator,
        device: Device,
        key: str,
        direction: Direction,
    ) -> None:
        super().__init__(coordinator, device, key)
        self._direction = direction
        self._last: Travel | None = None

    def _track(self) -> None:
        travel = self.coordinator.door.travels.get(self._direction)
        if travel is not None and travel is not self._last:
            self._last = travel
            self._travelled(travel)

    @abstractmethod
    def _travelled(self, travel: Travel) -> None:
        """Take a travel in this sensor's direction into account."""


class MaveoTravelTimeSensor(_DoorTravelSensor):
    """How long the last full opening or closing took."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "s"
    _attr_suggested_display_precision = 0

    def _travelled(self, travel: Travel) -> None:
        if travel.seconds is not None:
            self._attr_native_value = travel.seconds


class MaveoOpeningsSensor(_DoorTravelSensor):
    """How many times the door has reached its open position."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_value: int = 0

    def _travelled(self, travel: Travel) -> None:
        self._attr_native_value += 1


class MaveoMoveOriginSensor(_DoorSensor):
    """What started the door's last movement."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self, coordinator: MaveoDeviceCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, device, key)
        self._attr_options = [origin.value for origin in Origin]

    def _track(self) -> None:
        if self.coordinator.door.seen_moving:
            self._attr_native_value = self.coordinator.door.origin


# ---------------------------------------------------------------------------
# Guest sensor entity
# ---------------------------------------------------------------------------

def guest_sensor_unique_id(device_id: str, user_id: str) -> str:
    return f"{device_id}_guest_{user_id}"


class MaveoGuestSensor(MaveoGuestEntity, SensorEntity):
    """Time left of a guest key, and who uses it."""

    _attr_translation_key = "guest"

    def __init__(
        self, coordinator: MaveoGuestCoordinator, user_id: str, device: Device
    ) -> None:
        super().__init__(
            coordinator, device, user_id, guest_sensor_unique_id(device.id, user_id)
        )

    @property
    def native_value(self) -> str:
        guest = self._get_guest()
        expires_at = guest.expires_at if guest else None
        if expires_at is None:
            return "expired"
        remaining = int(expires_at - time.time())
        if remaining <= 0:
            return "expired"
        hours, rem = divmod(remaining, 3600)
        minutes = rem // 60
        if hours > 0:
            return f"{hours}h {minutes}m"
        return f"{minutes}m"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        guest = self._get_guest()
        if guest is None:
            return {}
        expires_at = guest.expires_at
        attrs = {
            "user_id": guest.user_id,
            "rights": "admin" if guest.rights == "1" else "restricted",
            "claimed": guest.is_claimed,
            "app_name": guest.nametag1 or None,
            "os": guest.nametag2 or None,
            "locale": guest.nametag3 or None,
            "expires_at": datetime.fromtimestamp(int(expires_at), tz=UTC).isoformat()
            if expires_at is not None
            else None,
        }
        return {name: value for name, value in attrs.items() if value is not None}
