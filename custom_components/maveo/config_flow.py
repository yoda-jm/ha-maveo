"""Config flow for the Maveo integration."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult

from .auth import AuthError, authenticate
from .config import Region, get_config
from .const import DOMAIN

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required("email"): str,
        vol.Required("password"): str,
        vol.Optional("region", default="EU"): vol.In(["EU", "US"]),
    }
)

def _reconfigure_schema(region: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required("password"): str,
            vol.Required("region", default=region): vol.In(["EU", "US"]),
        }
    )


STEP_REAUTH_SCHEMA = vol.Schema({vol.Required("password"): str})


class MaveoConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for Maveo."""

    VERSION = 1

    async def async_step_user(self, user_input: dict | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                config = get_config(Region(user_input["region"]))
                await self.hass.async_add_executor_job(
                    authenticate,
                    user_input["email"],
                    user_input["password"],
                    config,
                )
            except AuthError:
                errors["base"] = "invalid_auth"
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(user_input["email"].lower())
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input["email"],
                    data=user_input,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> FlowResult:
        """Start when Cognito rejects the stored password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict | None = None
    ) -> FlowResult:
        """Ask for the new password of the same account."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                await self.hass.async_add_executor_job(
                    authenticate,
                    entry.data["email"],
                    user_input["password"],
                    get_config(Region(entry.data.get("region", "EU"))),
                )
            except AuthError:
                errors["base"] = "invalid_auth"
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={"password": user_input["password"]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            description_placeholders={"email": entry.data["email"]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict | None = None
    ) -> FlowResult:
        """Change the password or the region of the same account."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                await self.hass.async_add_executor_job(
                    authenticate,
                    entry.data["email"],
                    user_input["password"],
                    get_config(Region(user_input["region"])),
                )
            except AuthError:
                errors["base"] = "invalid_auth"
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_reconfigure_schema(entry.data.get("region", "EU")),
            description_placeholders={"email": entry.data["email"]},
            errors=errors,
        )
