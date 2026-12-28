"""Fixtures for the Fanimation FanSync (unofficial) tests."""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.open_fansync.api import FanSyncDevice
from custom_components.open_fansync.const import DOMAIN
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD

EMAIL = "user@example.com"
PASSWORD = "hunter2"
DEVICE_ID = "AAAA00000000000000000000"
LIGHT_ID = "AAAA00000000000000000001"
INFO_MODEL: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "info_model.json").read_text()
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components in every test."""


def make_light_device(**status: int) -> FanSyncDevice:
    """Return a light-only controller, where H00/H02 mean light power and dimmer."""
    return FanSyncDevice(
        device_id=LIGHT_ID,
        name="Hall",
        brand="Fanimation",
        model="Something-L2",
        firmware_version="1.7.1",
        mac_address="AABBCCDDEE01",
        fields=["H00", "H02", "H04", "H05", "H0D"],
        status={"H00": 1, "H02": 40, "H04": 0, "H05": 0, "H0D": 0, **status},
    )


def make_device(**status: int) -> FanSyncDevice:
    """Return a device shaped like the captured Porch fan."""
    return FanSyncDevice(
        device_id=DEVICE_ID,
        name="Porch",
        brand="Fanimation",
        model="OdynCustom-FDR1L2",
        firmware_version="1.7.1",
        mac_address="AABBCCDDEEFF",
        fields=["H00", "H01", "H02", "H0E", "H06", "H0B", "H0D", "H0C"],
        status={
            "H00": 1, "H01": 0, "H02": 86, "H05": 0, "H06": 0,
            "H0B": 0, "H0C": 96, "H0D": 0, "H0E": 0, **status,
        },
    )


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry for one FanSync account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=EMAIL,
        unique_id=EMAIL,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
    )


@pytest.fixture
def mock_api() -> Generator[MagicMock]:
    """Replace the cloud client used by the integration.

    Its async methods are AsyncMocks. push(), ack(), disconnect(),
    reconnected() and reconnect_failed() call whatever the integration
    subscribed, as the cloud and the library's reconnect loop would.
    """
    with patch(
        "custom_components.open_fansync.FanSyncApi", autospec=True
    ) as api_class:
        api = api_class.return_value
        api.verify_ssl = True
        api.connected = True
        api.fetch_info_model.return_value = INFO_MODEL
        api.fetch_devices.side_effect = lambda: {
            DEVICE_ID: make_device(),
            LIGHT_ID: make_light_device(),
        }
        api.fetch_device.side_effect = lambda device_id: {
            DEVICE_ID: make_device(),
            LIGHT_ID: make_light_device(),
        }[device_id]

        def push(device_id: str, **status: int) -> None:
            api.subscribe.call_args.args[0](device_id, status)

        def ack(device_id: str, ok: bool = True, **values: int) -> None:
            api.subscribe_acks.call_args.args[0](device_id, values, ok)

        def disconnect() -> None:
            api.on_disconnect.call_args.args[0]()

        def reconnected() -> None:
            api.on_reconnect.call_args.args[0]()

        def reconnect_failed(err: Exception) -> None:
            api.on_reconnect_error.call_args.args[0](err)

        api.push, api.ack, api.disconnect = push, ack, disconnect
        api.reconnected, api.reconnect_failed = reconnected, reconnect_failed
        yield api
