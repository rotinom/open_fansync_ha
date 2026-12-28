"""The Fanimation FanSync (unofficial) integration."""

from __future__ import annotations

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import FanSyncApi, FanSyncAuthError, FanSyncCertificateError, FanSyncError
from .const import CONF_LIGHTLESS, CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL, DOMAIN, PLATFORMS
from .coordinator import FanSyncConfigEntry, FanSyncCoordinator


def create_api(hass: HomeAssistant, email: str, password: str, verify_ssl: bool) -> FanSyncApi:
    """Return a FanSync client on Home Assistant's shared HTTP session."""
    return FanSyncApi(
        async_get_clientsession(hass, verify_ssl=verify_ssl), email, password, verify_ssl
    )


def certificate_issue_id(entry: FanSyncConfigEntry) -> str:
    """Return the repair issue id for an entry whose certificate check fails."""
    return f"certificate_rejected_{entry.entry_id}"


async def async_setup_entry(hass: HomeAssistant, entry: FanSyncConfigEntry) -> bool:
    """Set up FanSync from a config entry."""
    api = create_api(
        hass,
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.options.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
    )
    try:
        info_model = await api.fetch_info_model()
        await api.login()
    except FanSyncAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except FanSyncCertificateError as err:
        # Tell the user how to get going again rather than retrying forever.
        ir.async_create_issue(
            hass,
            DOMAIN,
            certificate_issue_id(entry),
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="certificate_rejected",
            translation_placeholders={"title": entry.title},
        )
        raise ConfigEntryNotReady(str(err)) from err
    except FanSyncError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = FanSyncCoordinator(hass, entry, api, info_model)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await api.close()
        raise

    ir.async_delete_issue(hass, DOMAIN, certificate_issue_id(entry))
    coordinator.lightless_at_setup = set(entry.options.get(CONF_LIGHTLESS, []))
    coordinator.async_start_push()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: FanSyncConfigEntry) -> None:
    """Apply changed options in place, reloading only for a new connection setting."""
    coordinator = entry.runtime_data
    if (
        entry.options.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL) != coordinator.api.verify_ssl
        or set(entry.options.get(CONF_LIGHTLESS, [])) != coordinator.lightless_at_setup
    ):
        # A new connection setting, or lights to add or remove.
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    coordinator.async_apply_options()


async def async_unload_entry(hass: HomeAssistant, entry: FanSyncConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.api.close()
    return unloaded
