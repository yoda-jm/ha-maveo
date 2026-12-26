"""The Maveo sign-in shared by everything one account loads.

Adapted from the session Mark Wallsgrove (@markwallsgrove) wrote in
https://github.com/markwallsgrove/ha-maveo.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from .api.auth import AuthError, AuthResult, InvalidCredentials, authenticate, refresh
from .api.client import MaveoClient
from .api.config import Region, get_config
from .const import CONF_REFRESH_TOKEN
from .errors import translated

_LOGGER = logging.getLogger(__name__)

# The AWS credentials are renewed this long before they expire.
_RENEW_MARGIN = timedelta(minutes=10)


class MaveoSession:
    """Current credentials and REST client of one config entry.

    The refresh token renews the credentials, also after a restart. The
    password is only sent when Cognito rejects that token, and the user is
    only asked to sign in again when it rejects the password too.
    """

    auth: AuthResult
    client: MaveoClient

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self.http = async_get_clientsession(hass)
        self.config = get_config(Region(entry.data.get("region", "EU")))
        # Coordinators notice the expiry on the same poll tick: without the
        # lock, each would run its own sign-in (#7).
        self._lock = asyncio.Lock()
        self._password_rejected = False

    async def async_sign_in(self) -> None:
        """Get new credentials. Raises AuthError."""
        auth = await self._async_new_credentials(self._entry.data.get(CONF_REFRESH_TOKEN))
        self.auth = auth
        self.client = MaveoClient(self.http, auth, self.config)
        if auth.refresh_token != self._entry.data.get(CONF_REFRESH_TOKEN):
            self._hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, CONF_REFRESH_TOKEN: auth.refresh_token},
            )

    async def async_ensure_valid(self) -> None:
        """Renew credentials close to their expiry. Raises AuthError."""
        async with self._lock:
            if self.auth.expiration - _RENEW_MARGIN > datetime.now(UTC):
                return
            try:
                await self.async_sign_in()
            except InvalidCredentials:
                raise
            except AuthError as err:
                # The current credentials still work: try again next time.
                if self.auth.expiration <= datetime.now(UTC):
                    raise
                _LOGGER.debug("Maveo credentials not renewed yet: %s", err)

    async def async_ensure_valid_for_update(self) -> None:
        """Same, in a coordinator update, which starts reauth if needed."""
        try:
            await self.async_ensure_valid()
        except InvalidCredentials as err:
            raise translated(ConfigEntryAuthFailed, "auth_failed", err) from err
        except AuthError as err:
            raise translated(UpdateFailed, "cloud_unreachable", err) from err

    async def async_ensure_valid_for_action(self) -> None:
        """Same, before something the user asked for."""
        try:
            await self.async_ensure_valid()
        except InvalidCredentials as err:
            self._entry.async_start_reauth(self._hass)
            raise translated(HomeAssistantError, "auth_failed", err) from err
        except AuthError as err:
            raise translated(HomeAssistantError, "cloud_unreachable", err) from err

    async def _async_new_credentials(self, refresh_token: str | None) -> AuthResult:
        if refresh_token:
            _LOGGER.debug("Renewing the Maveo credentials with the refresh token")
            try:
                return await refresh(self.http, refresh_token, self.config)
            except InvalidCredentials as err:
                _LOGGER.info("Maveo refresh token rejected (%s); signing in again", err)

        # Don't retry a password Cognito already rejected: each poll would try
        # it again, which can lock the account.
        if self._password_rejected:
            raise InvalidCredentials("already rejected")
        _LOGGER.debug("Signing in to Maveo with the password")
        try:
            return await authenticate(
                self.http,
                self._entry.data["email"],
                self._entry.data["password"],
                self.config,
            )
        except InvalidCredentials:
            self._password_rejected = True
            raise
