"""Config flow: the IP address (filled in when discovery finds a device), a check that it answers, and options."""

from __future__ import annotations

import ipaddress
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from .const import CONF_EXTERNAL_SOURCE, DEFAULT_NAME, DOMAIN, NOT_ASSUMED
from .roap.device import query_once
from .roap.discovery import discover, probe
from .roap.state import EXTERNAL_SOURCES, SOURCES

EXTERNAL_OPTIONS = [NOT_ASSUMED, *(source for source in SOURCES if source in EXTERNAL_SOURCES)]


class LgRoapConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for LG Blu-ray Home Cinema."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> LgRoapOptionsFlow:
        """Create the options flow."""
        return LgRoapOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the step started by the user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            name = user_input[CONF_NAME].strip() or DEFAULT_NAME
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                self._async_abort_entries_match({CONF_HOST: host})
                info = await probe(host)
                if info is None and not await query_once(host):
                    errors["base"] = "cannot_connect"
                else:
                    if info is not None:  # without a MAC address the entry has no unique ID
                        await self.async_set_unique_id(info.mac)
                        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                    return self.async_create_entry(title=name, data={CONF_HOST: host})
            default_host, default_name = host, name
        else:
            found = await discover()
            default_host, default_name = (found[0].host if found else ""), DEFAULT_NAME
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=default_host): str,
                vol.Required(CONF_NAME, default=default_name): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class LgRoapOptionsFlow(OptionsFlowWithReload):
    """Handle the options: which source to assume for an external input."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show and save the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_EXTERNAL_SOURCE, NOT_ASSUMED)
        schema = vol.Schema(
            {
                vol.Required(CONF_EXTERNAL_SOURCE, default=current): SelectSelector(
                    SelectSelectorConfig(options=EXTERNAL_OPTIONS, translation_key=CONF_EXTERNAL_SOURCE)
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
