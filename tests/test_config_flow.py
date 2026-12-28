"""Tests for the config flow."""

from __future__ import annotations

from unittest.mock import ANY, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.open_fansync.api import (
    FanSyncAuthError,
    FanSyncCertificateError,
    FanSyncError,
)
from custom_components.open_fansync.const import CONF_VERIFY_SSL, DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import EMAIL, PASSWORD

VALIDATE = "custom_components.open_fansync.config_flow._validate"
SETUP_ENTRY = "custom_components.open_fansync.async_setup_entry"


async def test_user_flow_success(hass: HomeAssistant) -> None:
    """Valid credentials create an entry keyed by the lowercased email."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with patch(VALIDATE) as validate, patch(SETUP_ENTRY, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: " User@Example.com ", CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "User@Example.com"
    assert result["data"] == {CONF_EMAIL: "User@Example.com", CONF_PASSWORD: PASSWORD}
    assert result["result"].unique_id == EMAIL
    validate.assert_called_once_with(ANY, "User@Example.com", PASSWORD, True)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (FanSyncAuthError("bad"), "invalid_auth"),
        (FanSyncCertificateError("bad cert"), "invalid_certificate"),
        (FanSyncError("down"), "cannot_connect"),
        (ValueError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors_then_recover(
    hass: HomeAssistant, error: Exception, reason: str
) -> None:
    """Errors are shown on the form, and a retry can still succeed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    user_input = {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}

    with patch(VALIDATE, side_effect=error):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}

    with patch(VALIDATE), patch(SETUP_ENTRY, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """The same account cannot be added twice."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(VALIDATE) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: EMAIL.upper(), CONF_PASSWORD: PASSWORD}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    validate.assert_not_called()


async def test_reauth_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Reauth stores the new password after checking it."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    with patch(VALIDATE, side_effect=FanSyncAuthError("bad")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "wrong"}
        )
    assert result["errors"] == {"base": "invalid_auth"}

    with patch(VALIDATE) as validate, patch(SETUP_ENTRY, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_PASSWORD] == "new-password"
    validate.assert_called_once_with(ANY, EMAIL, "new-password", True)


FAN_UID = "AAAA00000000000000000000_H00"


async def open_options(hass: HomeAssistant, config_entry: MockConfigEntry) -> dict:
    if config_entry.state is not ConfigEntryState.LOADED:
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    return await hass.config_entries.options.async_init(config_entry.entry_id)


async def test_options_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api
) -> None:
    """The options form saves its settings and leaves per-fan settings alone."""
    from custom_components.open_fansync.const import (
        CONF_FAN_MAX_SPEED,
        CONF_FAST_POLL,
        CONF_NORMALIZED_FANS,
        CONF_POLL_INTERVAL,
        CONF_VERIFY_SSL,
    )

    result = await open_options(hass, config_entry)
    assert result["type"] is FlowResultType.FORM
    fields = [str(key) for key in result["data_schema"].schema]
    assert fields == [
        CONF_FAST_POLL,
        CONF_POLL_INTERVAL,
        CONF_VERIFY_SSL,
        "lightless_devices",
    ]

    # Set from the device page, so not on this form.
    hass.config_entries.async_update_entry(
        config_entry,
        options={CONF_NORMALIZED_FANS: [FAN_UID], CONF_FAN_MAX_SPEED: {FAN_UID: 87}},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_POLL_INTERVAL: 60}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        CONF_FAST_POLL: True,
        CONF_POLL_INTERVAL: 60,
        CONF_VERIFY_SSL: True,
        "lightless_devices": [],
        CONF_NORMALIZED_FANS: [FAN_UID],
        CONF_FAN_MAX_SPEED: {FAN_UID: 87},
    }


async def test_user_flow_without_certificate_check(hass: HomeAssistant) -> None:
    """Setup can skip the certificate check, and the choice is kept as an option."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(VALIDATE) as validate, patch(SETUP_ENTRY, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD, CONF_VERIFY_SSL: False},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].options == {CONF_VERIFY_SSL: False}
    validate.assert_called_once_with(ANY, EMAIL, PASSWORD, False)


async def test_stored_top_speed_over_100_is_read_as_100(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api
) -> None:
    """Options saved before clamping can't stretch the speed scale past 100%."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        options={"fan_max_speed": {"AAAA00000000000000000000_H00": 140}},
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = config_entry.runtime_data
    assert coordinator.max_speed("AAAA00000000000000000000_H00") == 100
