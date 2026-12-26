"""Maveo guest QR code camera entities — one per active guest key."""
from __future__ import annotations

import io
import logging
from functools import partial

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import GuestUser, MaveoClient
from .const import DOMAIN
from .coordinator import MaveoDeviceCoordinator
from .guest_coordinator import MaveoGuestCoordinator, async_track_guest_entities

_LOGGER = logging.getLogger(__name__)


def _generate_qr_jpeg(url: str) -> bytes:
    """Render a URL as a QR code JPEG (blocking — run in executor)."""
    import qrcode
    qr = qrcode.QRCode(box_size=10, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    edata = hass.data[DOMAIN][entry.entry_id]

    for device_id, guest_coord in edata["guest_coordinators"].items():
        device = edata["devices"][device_id]
        device_coord = edata["coordinators"][device_id]
        client = edata["client"]
        async_track_guest_entities(
            hass,
            entry,
            guest_coord,
            "camera",
            partial(guest_camera_unique_id, device_id),
            partial(
                MaveoGuestQRCamera,
                guest_coord,
                device_coord,
                client,
                device_id=device_id,
                device=device,
            ),
            async_add_entities,
        )


def guest_camera_unique_id(device_id: str, user_id: str) -> str:
    return f"{device_id}_guest_{user_id}_qr"


class MaveoGuestQRCamera(CoordinatorEntity[MaveoGuestCoordinator], Camera):
    """Camera entity that displays a guest key's share link as a QR code."""

    _attr_has_entity_name = True
    _attr_translation_key = "guest_qr"
    # The QR code is the key, and every user can view a camera: an administrator
    # enables it to show a key.
    _attr_entity_registry_enabled_default = False
    _attr_frame_interval = 60  # only regenerate every 60 s at most

    def __init__(
        self,
        coordinator: MaveoGuestCoordinator,
        device_coordinator: MaveoDeviceCoordinator,
        client: MaveoClient,
        user_id: str,
        device_id: str,
        device,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self.user_id = user_id
        self._device_coord = device_coordinator
        self._client = client
        self._device_id = device_id
        self._device_name = device.name
        self._attr_unique_id = guest_camera_unique_id(device_id, user_id)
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
        label = guest.nametag1 if (guest and guest.nametag1) else self.user_id[:8]
        return f"Guest QR: {label}"

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        guest = self._get_guest()
        if guest is None:
            return None
        if guest.is_expired():
            return None  # expired — no QR to show

        device_data = self._device_coord.data or {}
        lat = device_data.get("gps_lat") or 0.0
        lng = device_data.get("gps_lng") or 0.0
        name = device_data.get("device_name") or self._device_name

        try:
            link = await self.hass.async_add_executor_job(
                lambda: self._client.generate_guest_link(
                    guest,
                    self._device_id,
                    name,
                    location_name=name,
                    latitude=lat,
                    longitude=lng,
                )
            )
            return await self.hass.async_add_executor_job(_generate_qr_jpeg, link)
        except Exception as err:  # noqa: BLE001 - no image rather than a broken camera
            _LOGGER.warning("QR generation failed for guest %s: %s", self.user_id, err)
            return None
