"""Config flow for the Maveo integration."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api.auth import AuthError, InvalidCredentials, authenticate
from .api.config import Region, get_config
from .const import CONF_REFRESH_TOKEN, DOMAIN

_LOGGER = logging.getLogger(__name__)

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

# Home Assistant 2026.10 types its schemas with voluptuous' successor, which the
# oldest version supported here does not have: hence Any.
STEP_USER_SCHEMA: Any = vol.Schema(
    {
        vol.Required("email"): str,
        vol.Required("password"): PASSWORD_SELECTOR,
        vol.Optional("region", default="EU"): vol.In(["EU", "US"]),
    }
)

def _reconfigure_schema(region: str) -> Any:
    return vol.Schema(
        {
            vol.Required("password"): PASSWORD_SELECTOR,
            vol.Required("region", default=region): vol.In(["EU", "US"]),
        }
    )


STEP_REAUTH_SCHEMA: Any = vol.Schema({vol.Required("password"): PASSWORD_SELECTOR})


class MaveoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow for Maveo."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_set_unique_id(user_input["email"].lower())
            self._abort_if_unique_id_configured()
            token, errors = await self._async_sign_in(
                user_input["email"], user_input["password"], user_input["region"]
            )
            if not errors:
                return self.async_create_entry(
                    title=user_input["email"],
                    data={**user_input, CONF_REFRESH_TOKEN: token},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start when Cognito rejects the stored password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password of the same account."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            token, errors = await self._async_sign_in(
                entry.data["email"],
                user_input["password"],
                entry.data.get("region", "EU"),
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={**user_input, CONF_REFRESH_TOKEN: token}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            description_placeholders={"email": entry.data["email"]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the password or the region of the same account."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            token, errors = await self._async_sign_in(
                entry.data["email"], user_input["password"], user_input["region"]
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={**user_input, CONF_REFRESH_TOKEN: token}
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_reconfigure_schema(entry.data.get("region", "EU")),
            description_placeholders={"email": entry.data["email"]},
            errors=errors,
        )

    async def _async_sign_in(
        self, email: str, password: str, region: str
    ) -> tuple[str | None, dict[str, str]]:
        """Sign in; return the refresh token, or None and the form errors."""
        try:
            auth = await authenticate(
                async_get_clientsession(self.hass),
                email,
                password,
                get_config(Region(region)),
            )
        except InvalidCredentials:
            return None, {"base": "invalid_auth"}
        except AuthError:
            return None, {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error while signing in to Maveo")
            return None, {"base": "unknown"}
        return auth.refresh_token, {}
