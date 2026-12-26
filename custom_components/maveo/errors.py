"""Translated errors, adapted from Mark Wallsgrove's (@markwallsgrove) fork."""
from __future__ import annotations

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN


def translated[E: HomeAssistantError](
    cls: type[E], key: str, err: Exception | None = None, **placeholders: str
) -> E:
    """Build `cls` with the message `key` of strings.json, `err` as {error}."""
    if err is not None:
        placeholders["error"] = str(err) or type(err).__name__
    return cls(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )
