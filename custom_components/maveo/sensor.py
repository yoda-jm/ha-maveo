"""Maveo sensor entities — device sensors and dynamic guest sensors."""
from __future__ import annotations

import time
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
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .client import GuestUser
from .const import DOMAIN
from .coordinator import MaveoDeviceCoordinator
from .door import Direction, DoorTracker, Travel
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
        data_key="wifi_ssid",  # special: handled in extra_state_attributes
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


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    edata = hass.data[DOMAIN][entry.entry_id]

    # Static device sensors
    entities: list[SensorEntity] = []
    for device_id, coord in edata["coordinators"].items():
        device = edata["devices"][device_id]
        for desc in DEVICE_SENSORS:
            entities.append(MaveoDeviceSensor(coord, device, desc))
        entities.extend(
            [
                MaveoTravelTimeSensor(coord, device, "open_duration", Direction.OPEN),
                MaveoTravelTimeSensor(coord, device, "close_duration", Direction.CLOSE),
                MaveoOpeningsSensor(coord, device, "open_count", Direction.OPEN),
            ]
        )
    async_add_entities(entities)

    # Dynamic guest sensors — one per guest, created as they appear
    for device_id, guest_coord in edata["guest_coordinators"].items():
        device = edata["devices"][device_id]
        async_track_guest_entities(
            hass,
            entry,
            guest_coord,
            "sensor",
            partial(guest_sensor_unique_id, device_id),
            partial(MaveoGuestSensor, guest_coord, device_id=device_id, device=device),
            async_add_entities,
        )


# ---------------------------------------------------------------------------
# Device sensor entity
# ---------------------------------------------------------------------------

class MaveoDeviceSensor(CoordinatorEntity[MaveoDeviceCoordinator], SensorEntity):
    """A single device diagnostic sensor."""

    entity_description: MaveoSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MaveoDeviceCoordinator,
        device,
        description: MaveoSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.device_id}_{description.key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.device_id)},
            "name": device.name,
            "manufacturer": "Marantec",
            "model": "Maveo",
        }

    @property
    def available(self) -> bool:
        data = self.coordinator.data or {}
        if not data.get("online"):
            return False
        av_key = self.entity_description.availability_key
        if av_key is not None:
            return bool(data.get(av_key))
        return True

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data or {}
        key = self.entity_description.data_key

        if self.entity_description.key == "rssi":
            return data.get("wifi_rssi")
        if self.entity_description.key == "buzzer":
            val = data.get("buzzer_on")
            return "on" if val else "off" if val is not None else None
        if self.entity_description.key == "stick_type":
            is_bluefi = data.get("is_bluefi")
            if is_bluefi is None:
                return None
            return "bluefi" if is_bluefi else "connect"
        if self.entity_description.key == "ht_sensor":
            paired = data.get("ht_sensor_paired")
            if paired is None:
                return None
            return "paired" if paired else "not_paired"
        return data.get(key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        if self.entity_description.key == "rssi":
            attrs: dict[str, Any] = {}
            if data.get("wifi_ssid") is not None:
                attrs["ssid"] = data["wifi_ssid"]
            if data.get("wifi_ip") is not None:
                attrs["ip"] = data["wifi_ip"]
            if data.get("wifi_mac") is not None:
                attrs["mac"] = data["wifi_mac"]
            return attrs
        if self.entity_description.key == "ht_sensor":
            attrs = {}
            for src_key, attr_name in (
                ("ht_temperature",  "temperature"),
                ("ht_humidity",     "humidity"),
                ("ht_battery",      "battery"),
                ("ht_last_update",  "last_update"),
                ("ht_name",         "name"),
                ("ht_manufacturer", "manufacturer"),
                ("ht_model",        "model"),
                ("ht_serial",       "serial"),
                ("ht_firmware_rev", "firmware_rev"),
                ("ht_software_rev", "software_rev"),
                ("ht_hardware_rev", "hardware_rev"),
            ):
                val = data.get(src_key)
                if val is not None:
                    attrs[attr_name] = val
            return attrs
        return {}


# ---------------------------------------------------------------------------
# Door travel sensors
# ---------------------------------------------------------------------------

class _DoorTravelSensor(CoordinatorEntity[MaveoDeviceCoordinator], RestoreSensor):
    """A value updated by each door travel and kept across restarts."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MaveoDeviceCoordinator,
        device,
        key: str,
        direction: Direction,
    ) -> None:
        super().__init__(coordinator)
        self._direction = direction
        self._tracker = DoorTracker()
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.device_id}_{key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.device_id)},
            "name": device.name,
            "manufacturer": "Marantec",
            "model": "Maveo",
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._track()

    @property
    def available(self) -> bool:
        return bool(self.coordinator.data and self.coordinator.data.get("online"))

    @callback
    def _handle_coordinator_update(self) -> None:
        self._track()
        super()._handle_coordinator_update()

    def _track(self) -> None:
        travel = self._tracker.update(
            (self.coordinator.data or {}).get("door_position"),
            dt_util.utcnow(),
            self.coordinator.last_move,
        )
        if travel is not None and travel.direction is self._direction:
            self._travelled(travel)

    def _travelled(self, travel: Travel) -> None:
        raise NotImplementedError


class MaveoTravelTimeSensor(_DoorTravelSensor):
    """How long the last full opening or closing from Home Assistant took."""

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
    _attr_native_value = 0

    def _travelled(self, travel: Travel) -> None:
        self._attr_native_value += 1


# ---------------------------------------------------------------------------
# Guest sensor entity
# ---------------------------------------------------------------------------

def guest_sensor_unique_id(device_id: str, user_id: str) -> str:
    return f"{device_id}_guest_{user_id}"


class MaveoGuestSensor(CoordinatorEntity[MaveoGuestCoordinator], SensorEntity):
    """Sensor entity for a single guest key — shows TTL and metadata."""

    _attr_has_entity_name = True
    _attr_translation_key = "guest"

    def __init__(
        self,
        coordinator: MaveoGuestCoordinator,
        user_id: str,
        device_id: str,
        device,
    ) -> None:
        super().__init__(coordinator)
        self.user_id = user_id
        self._device_id = device_id
        self._attr_unique_id = guest_sensor_unique_id(device_id, user_id)
        self._attr_device_info = {
            "identifiers": {(DOMAIN, device_id)},
            "name": device.name,
            "manufacturer": "Marantec",
            "model": "Maveo",
        }

    def _get_guest(self) -> GuestUser | None:
        return next(
            (g for g in (self.coordinator.data or []) if g.user_id == self.user_id),
            None,
        )

    @property
    def available(self) -> bool:
        return self._get_guest() is not None

    @property
    def name(self) -> str:
        guest = self._get_guest()
        if guest and guest.nametag1:
            return f"Guest: {guest.nametag1}"
        return f"Guest {self.user_id[:8]}"

    @property
    def native_value(self) -> str:
        guest = self._get_guest()
        if guest is None:
            return "unavailable"
        expires_at = guest.expires_at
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
        attrs: dict[str, Any] = {
            "user_id": guest.user_id,
            "rights": "admin" if guest.rights == "1" else "restricted",
            "claimed": guest.is_claimed,
        }
        if guest.nametag1:
            attrs["app_name"] = guest.nametag1
        if guest.nametag2:
            attrs["os"] = guest.nametag2
        if guest.nametag3:
            attrs["locale"] = guest.nametag3
        if (expires_at := guest.expires_at) is not None:
            attrs["expires_at"] = datetime.fromtimestamp(
                int(expires_at), tz=UTC
            ).isoformat()
        return attrs
