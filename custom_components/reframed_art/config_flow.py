"""Config flow for Reframed Art."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_ART_MODE_SWITCH,
    CONF_DEFAULT_MATTE,
    CONF_TV_ENTITY,
    DEFAULT_ART_MODE_SWITCH,
    DEFAULT_MATTE,
    DEFAULT_TV_ENTITY,
    DOMAIN,
    MATTES,
)


class ReframedArtConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Reframed Art."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is not None:
            return self.async_create_entry(title="Reframed Art", data=user_input)

        schema = vol.Schema(
            {
                vol.Required(CONF_TV_ENTITY, default=DEFAULT_TV_ENTITY): str,
                vol.Required(
                    CONF_ART_MODE_SWITCH, default=DEFAULT_ART_MODE_SWITCH
                ): str,
                vol.Required(CONF_DEFAULT_MATTE, default=DEFAULT_MATTE): vol.In(MATTES),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ReframedArtOptionsFlow:
        return ReframedArtOptionsFlow()


class ReframedArtOptionsFlow(config_entries.OptionsFlow):
    """Handle Reframed Art options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        opts = {**self.config_entry.data, **self.config_entry.options}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_TV_ENTITY, default=opts.get(CONF_TV_ENTITY, DEFAULT_TV_ENTITY)
                ): str,
                vol.Required(
                    CONF_ART_MODE_SWITCH,
                    default=opts.get(CONF_ART_MODE_SWITCH, DEFAULT_ART_MODE_SWITCH),
                ): str,
                vol.Required(
                    CONF_DEFAULT_MATTE,
                    default=opts.get(CONF_DEFAULT_MATTE, DEFAULT_MATTE),
                ): vol.In(MATTES),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
