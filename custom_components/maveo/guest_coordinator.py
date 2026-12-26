"""Guest list coordinator — REST poll every 60 s."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import GuestUser
from .const import DOMAIN, GUEST_POLL_INTERVAL
from .data import MaveoConfigEntry
from .errors import translated

_LOGGER = logging.getLogger(__name__)


class MaveoGuestCoordinator(DataUpdateCoordinator[list[GuestUser]]):
    """Coordinator for the guest list of a single Maveo device."""

    def __init__(self, hass: HomeAssistant, entry: MaveoConfigEntry, device_id: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"Maveo guests {device_id}",
            update_interval=timedelta(seconds=GUEST_POLL_INTERVAL),
        )
        self._session = entry.runtime_data.session
        self.device_id = device_id

    async def _async_update_data(self) -> list[GuestUser]:
        await self._session.async_ensure_valid_for_update()
        try:
            return await self.hass.async_add_executor_job(
                self._session.client.list_guest_users, self.device_id
            )
        except Exception as err:
            raise translated(UpdateFailed, "cloud_unreachable", err) from err


@callback
def async_track_guest_entities(
    hass: HomeAssistant,
    entry: MaveoConfigEntry,
    guest_coord: MaveoGuestCoordinator,
    platform: str,
    unique_id: Callable[[str], str],
    make_entity: Callable[[str], Entity],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Keep one entity per guest key: add it when the key appears, remove it
    from the entity registry when the key is deleted.

    Without the removal, a deleted guest's entities stayed unavailable for
    ever. Removal only follows a successful fetch: a failed one keeps the
    previous list, and must not be read as "every guest was deleted". The
    first successful fetch also drops the entities of keys deleted while
    Home Assistant was stopped, which the registry still holds.
    """
    ent_reg = er.async_get(hass)
    prefix = f"{guest_coord.device_id}_guest_"
    tracked: set[str] = set()
    registry_checked = False

    @callback
    def _on_update() -> None:
        nonlocal registry_checked
        guests: list[GuestUser] = guest_coord.data or []
        current = {g.user_id for g in guests}

        new = [make_entity(user_id) for user_id in current - tracked]
        tracked.update(current)
        if new:
            async_add_entities(new)

        if not guest_coord.last_update_success:
            return
        wanted = {unique_id(user_id) for user_id in current}
        if registry_checked:
            stale = {unique_id(user_id) for user_id in tracked - current}
        else:
            registry_checked = True
            stale = {
                e.unique_id
                for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
                if e.domain == platform
                and e.unique_id.startswith(prefix)
                and e.unique_id not in wanted
            }
        tracked.intersection_update(current)
        for uid in stale - wanted:
            if entity_id := ent_reg.async_get_entity_id(platform, DOMAIN, uid):
                _LOGGER.debug("Guest key gone; removing %s", entity_id)
                ent_reg.async_remove(entity_id)

    entry.async_on_unload(guest_coord.async_add_listener(_on_update))
    _on_update()
