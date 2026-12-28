"""Config flow for Fanimation FanSync (unofficial)."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv

from .api import FanSyncAuthError, FanSyncCertificateError, FanSyncError
from .const import (
    CONF_FAST_POLL,
    CONF_LIGHTLESS,
    CONF_POLL_INTERVAL,
    CONF_VERIFY_SSL,
    DEFAULT_FAST_POLL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    MAX_POLL_INTERVAL,
    UPDATE_INTERVAL,
)
from .coordinator import FanSyncConfigEntry

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): bool,
    }
)


async def _validate(
    hass: HomeAssistant, email: str, password: str, verify_ssl: bool = True
) -> None:
    """Log in and list devices to prove the credentials work."""
    from . import create_api  # noqa: PLC0415 - avoid a circular import

    api = create_api(hass, email, password, verify_ssl)
    try:
        await api.login()
        await api.fetch_devices()
    finally:
        await api.close()


class FanSyncConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for FanSync."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: FanSyncConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return FanSyncOptionsFlow()

    async def _async_check(
        self, email: str, password: str, verify_ssl: bool
    ) -> dict[str, str]:
        errors: dict[str, str] = {}
        try:
            await _validate(self.hass, email, password, verify_ssl)
        except FanSyncAuthError:
            errors["base"] = "invalid_auth"
        except FanSyncCertificateError:
            errors["base"] = "invalid_certificate"
        except FanSyncError:
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected exception")
            errors["base"] = "unknown"
        return errors

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the FanSync account credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            await self.async_set_unique_id(email.lower())
            self._abort_if_unique_id_configured()
            verify_ssl = user_input[CONF_VERIFY_SSL]
            errors = await self._async_check(
                email, user_input[CONF_PASSWORD], verify_ssl
            )
            if not errors:
                return self.async_create_entry(
                    title=email,
                    data={CONF_EMAIL: email, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                    options={CONF_VERIFY_SSL: verify_ssl},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after the cloud rejects the stored password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._async_check(
                entry.data[CONF_EMAIL],
                user_input[CONF_PASSWORD],
                entry.options.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )


class FanSyncOptionsFlow(OptionsFlow):
    """How devices are read, certificate checks and lightless fans."""

    config_entry: FanSyncConfigEntry

    def _fans_with_lights(self) -> dict[str, str]:
        """Return device id -> name for every fan that reports a light."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return {}
        coordinator = self.config_entry.runtime_data
        return {
            device_id: device.name
            for device_id, spec in coordinator.specs.items()
            if spec.fans
            and spec.lights
            and (device := coordinator.reported.get(device_id)) is not None
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show how devices are read and which lights to hide."""
        options = self.config_entry.options

        if user_input is not None:
            # Per-fan settings (normalization, top speeds) live on the device
            # page and are kept as they are.
            return self.async_create_entry(
                data={
                    **options,
                    CONF_FAST_POLL: user_input[CONF_FAST_POLL],
                    CONF_POLL_INTERVAL: user_input[CONF_POLL_INTERVAL],
                    CONF_VERIFY_SSL: user_input[CONF_VERIFY_SSL],
                    CONF_LIGHTLESS: user_input.get(
                        CONF_LIGHTLESS, options.get(CONF_LIGHTLESS, [])
                    ),
                }
            )

        schema: dict[Any, Any] = {
            vol.Required(
                CONF_FAST_POLL,
                default=options.get(CONF_FAST_POLL, DEFAULT_FAST_POLL),
            ): bool,
            vol.Required(
                CONF_POLL_INTERVAL,
                default=options.get(
                    CONF_POLL_INTERVAL, int(UPDATE_INTERVAL.total_seconds())
                ),
            ): vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_POLL_INTERVAL)),
            vol.Required(
                CONF_VERIFY_SSL,
                default=options.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
            ): bool,
        }
        if fans_with_lights := self._fans_with_lights():
            schema[
                vol.Optional(
                    CONF_LIGHTLESS,
                    default=[
                        d for d in options.get(CONF_LIGHTLESS, []) if d in fans_with_lights
                    ],
                )
            ] = cv.multi_select(fans_with_lights)
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
