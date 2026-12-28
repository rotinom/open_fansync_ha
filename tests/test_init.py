"""Tests for setup, entities, commands, honest state and normalization."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.open_fansync.api import (
    FanSyncAuthError,
    FanSyncCertificateError,
    FanSyncError,
)
from custom_components.open_fansync.const import (
    CONF_FAN_MAX_SPEED,
    CONF_FAST_POLL,
    CONF_NORMALIZE_SPEED,
    CONF_POLL_INTERVAL,
    CONF_VERIFY_SSL,
    CONFIRM_TIMEOUT,
    FAST_POLL_ATTEMPTS,
)
from homeassistant.components.fan import (
    ATTR_DIRECTION,
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    DIRECTION_REVERSE,
    DOMAIN as FAN_DOMAIN,
    SERVICE_SET_DIRECTION,
    SERVICE_SET_PERCENTAGE,
    SERVICE_SET_PRESET_MODE,
)
from homeassistant.components.light import ATTR_BRIGHTNESS, DOMAIN as LIGHT_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import DEVICE_ID, LIGHT_ID, make_device, make_light_device

FAN = "fan.porch_fan"
LIGHT = "light.porch_light"
SHIELD = "switch.porch_home_shield"
HALL = "light.hall"
FAN_UID = f"{DEVICE_ID}_H00"


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    if hass.config_entries.async_get_entry(entry.entry_id) is None:
        entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def advance(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


def report(mock_api: MagicMock, **status: int) -> None:
    """Make the next reads return the Porch fan with these status values."""
    mock_api.fetch_devices.side_effect = lambda: {
        DEVICE_ID: make_device(**status),
        LIGHT_ID: make_light_device(),
    }
    mock_api.fetch_device.side_effect = lambda device_id: {
        DEVICE_ID: make_device(**status),
        LIGHT_ID: make_light_device(),
    }[device_id]


async def fast_poll(hass: HomeAssistant) -> None:
    """Let one fast poll run."""
    await advance(hass, 0.6)


async def set_speed(hass: HomeAssistant, percentage: int) -> None:
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: FAN, ATTR_PERCENTAGE: percentage},
        blocking=True,
    )


async def test_setup_creates_entities(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Entities come from each device's info-model family."""
    await setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    fan = hass.states.get(FAN)
    assert fan.state == STATE_ON
    assert fan.attributes[ATTR_PERCENTAGE] == 86
    assert fan.attributes[ATTR_DIRECTION] == "forward"
    assert fan.attributes[ATTR_PRESET_MODE] == "normal"
    assert fan.attributes["reported_speed"] == 86

    assert hass.states.get(LIGHT).state == STATE_OFF
    # Home Shield also stops the fan, so it starts disabled.
    assert hass.states.get(SHIELD) is None
    assert hass.states.get("sensor.porch_fault").state == "none"

    # The light-only controller is a light even though it uses H00/H02.
    hall = hass.states.get(HALL)
    assert hall.state == STATE_ON
    assert hall.attributes[ATTR_BRIGHTNESS] == 102
    assert not [s for s in hass.states.async_entity_ids(FAN_DOMAIN) if "hall" in s]
    # The device is "Porch"; its controls are "Porch Fan" and "Porch Light".
    assert fan.attributes["friendly_name"] == "Porch Fan"
    assert hass.states.get(LIGHT).attributes["friendly_name"] == "Porch Light"


async def test_unknown_model_is_skipped(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A device whose model is not in the info-model gets no entities."""
    unknown = make_light_device()
    unknown.device_id, unknown.model, unknown.name = "X", "Mystery-ZZZ9", "Garage"
    mock_api.fetch_devices.side_effect = lambda: {DEVICE_ID: make_device(), "X": unknown}
    await setup(hass, config_entry)
    assert hass.states.get("light.garage") is None
    assert "unknown model Mystery-ZZZ9" in caplog.text


@pytest.mark.parametrize(
    ("domain", "entity_id", "service", "data", "device", "expected"),
    [
        (FAN_DOMAIN, FAN, SERVICE_TURN_OFF, {}, DEVICE_ID, {"H00": 0}),
        (FAN_DOMAIN, FAN, SERVICE_TURN_ON, {}, DEVICE_ID, {"H00": 1}),
        (FAN_DOMAIN, FAN, SERVICE_TURN_ON, {ATTR_PERCENTAGE: 40}, DEVICE_ID, {"H00": 1, "H02": 40}),
        (FAN_DOMAIN, FAN, SERVICE_SET_PERCENTAGE, {ATTR_PERCENTAGE: 0}, DEVICE_ID, {"H00": 0}),
        (FAN_DOMAIN, FAN, SERVICE_SET_DIRECTION, {ATTR_DIRECTION: DIRECTION_REVERSE}, DEVICE_ID, {"H06": 1}),
        (FAN_DOMAIN, FAN, SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: "fresh_air"}, DEVICE_ID, {"H01": 1}),
        (LIGHT_DOMAIN, LIGHT, SERVICE_TURN_ON, {}, DEVICE_ID, {"H0B": 1}),
        (LIGHT_DOMAIN, LIGHT, SERVICE_TURN_ON, {ATTR_BRIGHTNESS: 255}, DEVICE_ID, {"H0B": 1, "H0C": 100}),
        (LIGHT_DOMAIN, LIGHT, SERVICE_TURN_ON, {ATTR_BRIGHTNESS: 1}, DEVICE_ID, {"H0B": 1, "H0C": 1}),
        (LIGHT_DOMAIN, LIGHT, SERVICE_TURN_OFF, {}, DEVICE_ID, {"H0B": 0}),
        # The hall light is already on: only the brightness is sent.
        (LIGHT_DOMAIN, HALL, SERVICE_TURN_ON, {ATTR_BRIGHTNESS: 255}, LIGHT_ID, {"H02": 100}),
    ],
)
async def test_commands(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    domain: str,
    entity_id: str,
    service: str,
    data: dict,
    device: str,
    expected: dict[str, int],
) -> None:
    """Service calls send the keys the device's family defines."""
    await setup(hass, config_entry)
    await hass.services.async_call(
        domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )
    mock_api.set_values.assert_called_once_with(device, expected)


async def test_command_shows_immediately_then_confirms(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A change shows at once; fast polling stops when the device reports it."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40
    assert hass.states.get(FAN).attributes["reported_speed"] == 86

    # The cloud still reports the old speed: keep showing the change.
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 1
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40

    # The device reports it: confirmed, and polling stops.
    report(mock_api, H02=40)
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 2
    assert hass.states.get(FAN).attributes["reported_speed"] == 40
    await fast_poll(hass)
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 2


async def test_unconfirmed_command_reverts_after_three_seconds(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """If the device never acts, its real state is shown again."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    for _ in range(5):
        await fast_poll(hass)
        assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 6
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 86
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 6


async def test_clamped_speed_counts_as_confirmed(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A fan asked for 100% that settles at 87% has confirmed the command."""
    report(mock_api, H02=40)
    await setup(hass, config_entry)
    await set_speed(hass, 100)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 100

    report(mock_api, H02=87)
    await fast_poll(hass)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 87
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 1


async def test_second_command_extends_the_first(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Both changes stay shown until the device has confirmed both."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_DIRECTION,
        {ATTR_ENTITY_ID: FAN, ATTR_DIRECTION: DIRECTION_REVERSE},
        blocking=True,
    )
    fan = hass.states.get(FAN)
    assert (fan.attributes[ATTR_PERCENTAGE], fan.attributes[ATTR_DIRECTION]) == (40, "reverse")

    report(mock_api, H02=40)  # direction not applied yet
    await fast_poll(hass)
    assert hass.states.get(FAN).attributes[ATTR_DIRECTION] == "reverse"

    report(mock_api, H02=40, H06=1)
    await fast_poll(hass)
    await fast_poll(hass)
    assert mock_api.fetch_device.call_count == 2


async def test_regular_poll_keeps_pending_change(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A routine poll during the fast-poll window does not flicker the old value."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    await config_entry.runtime_data.async_refresh()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40


async def test_failed_command_raises(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A command the cloud refuses surfaces as an error to the user."""
    from homeassistant.exceptions import HomeAssistantError

    await setup(hass, config_entry)
    mock_api.set_values.side_effect = FanSyncError("down")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            FAN_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: FAN}, blocking=True
        )


async def test_full_speed_learns_top_speed(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Asking for 100% records where the fan settles, not stale reads."""
    report(mock_api, H02=40)
    await setup(hass, config_entry)
    await set_speed(hass, 100)
    await fast_poll(hass)  # still 40: not confirmed, nothing learned
    assert CONF_FAN_MAX_SPEED not in config_entry.options

    report(mock_api, H02=87)
    await fast_poll(hass)
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 87}
    assert hass.states.get(FAN).attributes["calibrated_top_speed"] == 87


async def test_full_speed_at_top_already_learns_top_speed(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A fan already at its top speed stays there when asked for 100%: learned."""
    report(mock_api, H00=1, H02=87)
    await setup(hass, config_entry)
    await set_speed(hass, 100)
    mock_api.ack(DEVICE_ID, H00=1, H02=100)
    for _ in range(FAST_POLL_ATTEMPTS + 1):
        await fast_poll(hass)
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 87}


async def test_unacknowledged_full_speed_learns_nothing(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A request the fan may never have received says nothing about its top."""
    report(mock_api, H00=1, H02=40)
    await setup(hass, config_entry)
    await set_speed(hass, 100)
    for _ in range(FAST_POLL_ATTEMPTS + 1):
        await fast_poll(hass)
    assert CONF_FAN_MAX_SPEED not in config_entry.options


async def test_partial_speed_does_not_calibrate(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Only a request for full speed is used for calibration."""
    await setup(hass, config_entry)
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: FAN, ATTR_PERCENTAGE: 50},
        blocking=True,
    )
    report(mock_api, H02=50)
    await fast_poll(hass)
    assert CONF_FAN_MAX_SPEED not in config_entry.options


async def test_normalized_speeds(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """With normalization, the fan's top speed shows as 100% and commands scale."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        options={CONF_NORMALIZE_SPEED: True, CONF_FAN_MAX_SPEED: {FAN_UID: 87}},
    )
    report(mock_api, H02=87)
    await setup(hass, config_entry)
    fan = hass.states.get(FAN)
    assert fan.attributes[ATTR_PERCENTAGE] == 100
    assert fan.attributes["reported_speed"] == 87

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: FAN, ATTR_PERCENTAGE: 50},
        blocking=True,
    )
    mock_api.set_values.assert_called_with(DEVICE_ID, {"H00": 1, "H02": 44})

    # 100% is sent as 100 so the device clamps it and calibration is rechecked.
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: FAN, ATTR_PERCENTAGE: 100},
        blocking=True,
    )
    mock_api.set_values.assert_called_with(DEVICE_ID, {"H00": 1, "H02": 100})


async def test_toggling_normalization_redraws_without_reload(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Changing options updates entity state immediately."""
    report(mock_api, H02=87)
    await setup(hass, config_entry)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 87

    hass.config_entries.async_update_entry(
        config_entry,
        options={CONF_NORMALIZE_SPEED: True, CONF_FAN_MAX_SPEED: {FAN_UID: 87}},
    )
    await hass.async_block_till_done()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 100
    mock_api.login.assert_called_once()


async def test_login_auth_error_starts_reauth(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A rejected password puts the entry into reauth."""
    mock_api.login.side_effect = FanSyncAuthError("bad")
    await setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


@pytest.mark.parametrize("failing", ["login", "fetch_info_model"])
async def test_cloud_outage_retries(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    failing: str,
) -> None:
    """A cloud outage makes Home Assistant retry setup later."""
    getattr(mock_api, failing).side_effect = FanSyncError("down")
    await setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload_closes_connection(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Unloading the entry closes the websocket."""
    await setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    mock_api.close.assert_called_once()


# Push


async def test_push_updates_state(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A change made elsewhere (the phone app, the wall control) shows at once."""
    await setup(hass, config_entry)
    mock_api.push(DEVICE_ID, H02=30, H0B=1)
    await hass.async_block_till_done()

    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 30
    assert hass.states.get(LIGHT).state == STATE_ON
    mock_api.fetch_device.assert_not_called()


async def test_push_for_unknown_device_is_ignored(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A push for a device not on the account changes nothing."""
    await setup(hass, config_entry)
    mock_api.push("SOMEONE_ELSE", H02=30)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 86


async def test_push_confirms_command_without_polling(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """When the device pushes its change, no fast poll is needed."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    mock_api.push(DEVICE_ID, H02=40)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).attributes["reported_speed"] == 40

    for _ in range(8):
        await fast_poll(hass)
    mock_api.fetch_device.assert_not_called()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40


async def test_unrelated_push_keeps_pending_change(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A push of another value does not flicker an unconfirmed change."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    mock_api.push(DEVICE_ID, H0B=1)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40
    assert hass.states.get(LIGHT).state == STATE_ON


async def test_push_learns_top_speed(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Calibration works from pushed changes too."""
    report(mock_api, H02=40)
    await setup(hass, config_entry)
    await set_speed(hass, 100)
    mock_api.push(DEVICE_ID, H02=87)
    await hass.async_block_till_done()
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 87}


async def turn_off_fan(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        FAN_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: FAN}, blocking=True
    )


async def test_acknowledged_power_change_is_kept(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Some fans switch off and acknowledge it but never report it."""
    await setup(hass, config_entry)
    await turn_off_fan(hass)
    mock_api.ack(DEVICE_ID, H00=0)
    for _ in range(FAST_POLL_ATTEMPTS + 2):
        await fast_poll(hass)
    assert mock_api.fetch_device.call_count == FAST_POLL_ATTEMPTS
    assert hass.states.get(FAN).state == STATE_OFF


async def test_acknowledged_speed_change_is_not_kept(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """An unreported speed change usually means the fan kept its speed."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    mock_api.ack(DEVICE_ID, H00=1, H02=40)
    for _ in range(FAST_POLL_ATTEMPTS + 1):
        await fast_poll(hass)
    fan = hass.states.get(FAN)
    assert (fan.state, fan.attributes[ATTR_PERCENTAGE]) == (STATE_ON, 86)


async def test_error_answer_keeps_waiting(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Some fans answer "error" to a write they apply, so it is not a refusal."""
    await setup(hass, config_entry)
    await turn_off_fan(hass)
    mock_api.ack(DEVICE_ID, ok=False, H00=0)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == STATE_OFF
    mock_api.push(DEVICE_ID, H00=0)
    report(mock_api, H00=0)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == STATE_OFF

    # Without a report, an error answer is not taken as acknowledgement.
    await hass.services.async_call(
        FAN_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: FAN}, blocking=True
    )
    mock_api.ack(DEVICE_ID, ok=False, H00=1)
    for _ in range(FAST_POLL_ATTEMPTS + 1):
        await fast_poll(hass)
    assert hass.states.get(FAN).state == STATE_OFF


async def test_ack_for_superseded_command_is_ignored(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """An ack for an older value does not vouch for the newer one."""
    await setup(hass, config_entry)
    await set_speed(hass, 40)
    await set_speed(hass, 60)
    mock_api.ack(DEVICE_ID, H00=1, H02=40)
    for _ in range(FAST_POLL_ATTEMPTS + 1):
        await fast_poll(hass)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 86


async def test_drop_alone_changes_nothing(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A drop the library fixes on its first quick retry isn't worth showing."""
    await setup(hass, config_entry)
    mock_api.disconnect()
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == STATE_ON
    mock_api.login.assert_awaited_once()  # only at setup: no reconnect of our own


async def test_failed_reconnect_marks_devices_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Once reconnecting fails, what's shown may be stale, so it isn't shown."""
    await setup(hass, config_entry)
    mock_api.disconnect()
    mock_api.reconnect_failed(FanSyncError("down"))
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == STATE_UNAVAILABLE
    assert hass.states.get(LIGHT).state == STATE_UNAVAILABLE
    # A cloud outage is not a wrong password.
    assert not hass.config_entries.flow.async_progress()


async def test_reconnect_resyncs_and_restores(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Back online, everything is read again: changes while away weren't pushed."""
    await setup(hass, config_entry)
    mock_api.disconnect()
    mock_api.reconnect_failed(FanSyncError("down"))
    mock_api.reconnect_failed(FanSyncError("still down"))
    await hass.async_block_till_done()
    report(mock_api, H02=20)

    mock_api.reconnected()
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(FAN)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == 20


async def test_update_while_disconnected_does_not_log_in(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Scheduled updates leave reconnecting to the library instead of piling on."""
    await setup(hass, config_entry)
    calls = mock_api.fetch_devices.await_count
    mock_api.connected = False
    coordinator = config_entry.runtime_data
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert mock_api.fetch_devices.await_count == calls
    mock_api.login.assert_awaited_once()


async def test_command_while_disconnected_says_so(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A command during an outage fails at once with a plain explanation."""
    from custom_components.open_fansync.api import FanSyncNotConnected
    from homeassistant.exceptions import HomeAssistantError

    await setup(hass, config_entry)
    mock_api.set_values.side_effect = FanSyncNotConnected("reconnecting")
    with pytest.raises(HomeAssistantError, match="reconnecting"):
        await hass.services.async_call(
            FAN_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: FAN}, blocking=True
        )


async def test_reconnect_auth_failure_starts_reauth(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A password changed elsewhere puts the entry into reauth on reconnect."""
    await setup(hass, config_entry)
    mock_api.disconnect()
    mock_api.reconnect_failed(FanSyncAuthError("bad"))
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_first_update_failing_retries_setup(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """If the first read fails, setup is retried later rather than half-done."""
    mock_api.fetch_devices.side_effect = FanSyncError("down")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_api.close.assert_awaited()


async def test_unload_stops_listening(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Unloading unsubscribes from pushes."""
    await setup(hass, config_entry)
    unsubscribers = [
        mock_api.subscribe.return_value,
        mock_api.subscribe_acks.return_value,
        mock_api.on_disconnect.return_value,
        mock_api.on_reconnect.return_value,
        mock_api.on_reconnect_error.return_value,
    ]
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    for unsubscribe in unsubscribers:
        unsubscribe.assert_called()


# Options


async def without_fast_poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_FAST_POLL: False})
    await setup(hass, entry)


async def test_no_fast_poll_waits_for_push(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """With fast polling off, nothing is read and a slow device still confirms."""
    await without_fast_poll(hass, config_entry)
    await set_speed(hass, 40)
    await advance(hass, CONFIRM_TIMEOUT - 2)  # a fan slow to answer, as seen live
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40
    mock_api.push(DEVICE_ID, H02=40)
    await hass.async_block_till_done()
    await advance(hass, 5)
    mock_api.fetch_device.assert_not_called()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 40


async def test_no_fast_poll_reverts_after_timeout(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """With fast polling off, an unreported command reverts after the timeout."""
    await without_fast_poll(hass, config_entry)
    await set_speed(hass, 40)
    await advance(hass, CONFIRM_TIMEOUT + 1)
    mock_api.fetch_device.assert_not_called()
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 86


async def test_no_fast_poll_keeps_acknowledged_command(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """An acknowledged command survives the timeout, as with fast polling."""
    await without_fast_poll(hass, config_entry)
    await turn_off_fan(hass)
    mock_api.ack(DEVICE_ID, H00=0)
    await advance(hass, CONFIRM_TIMEOUT + 1)
    assert hass.states.get(FAN).state == STATE_OFF


async def test_poll_interval_option(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """The full-read interval follows the option, and 0 turns it off."""
    await setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    assert coordinator.update_interval == timedelta(minutes=5)

    hass.config_entries.async_update_entry(config_entry, options={CONF_POLL_INTERVAL: 60})
    await hass.async_block_till_done()
    assert coordinator.update_interval == timedelta(seconds=60)

    hass.config_entries.async_update_entry(config_entry, options={CONF_POLL_INTERVAL: 0})
    await hass.async_block_till_done()
    assert coordinator.update_interval is None
    calls = mock_api.fetch_devices.call_count
    await advance(hass, 3600)
    assert mock_api.fetch_devices.call_count == calls



# Certificates


async def test_certificate_failure_raises_repair_issue(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A rejected certificate retries setup and tells the user how to get going."""
    from homeassistant.helpers import issue_registry as ir

    mock_api.fetch_info_model.side_effect = FanSyncCertificateError("bad cert")
    await setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    issue_id = f"certificate_rejected_{config_entry.entry_id}"
    assert ir.async_get(hass).async_get_issue("open_fansync", issue_id)

    # Once it connects, the issue goes away.
    mock_api.fetch_info_model.side_effect = None
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert ir.async_get(hass).async_get_issue("open_fansync", issue_id) is None


async def test_turning_off_verify_ssl_reconnects(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Changing the certificate option reloads with a client that skips the check."""
    from custom_components.open_fansync import FanSyncApi

    await setup(hass, config_entry)
    assert FanSyncApi.call_args.args[1:] == ("user@example.com", "hunter2", True)

    hass.config_entries.async_update_entry(
        config_entry, options={CONF_VERIFY_SSL: False}
    )
    await hass.async_block_till_done()
    assert FanSyncApi.call_count == 2
    assert FanSyncApi.call_args.args[1:] == ("user@example.com", "hunter2", False)
    assert config_entry.state is ConfigEntryState.LOADED


# Defects found in other projects' issues


async def test_two_fans_keep_their_own_state(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A push or command for one fan never shows on another."""
    second = make_device(H00=0)
    second.device_id, second.name = "BBBB00000000000000000000", "Den"
    mock_api.fetch_devices.side_effect = lambda: {
        DEVICE_ID: make_device(),
        second.device_id: second,
    }
    await setup(hass, config_entry)
    mock_api.push(second.device_id, H00=1, H02=20)
    await hass.async_block_till_done()
    assert hass.states.get("fan.den_fan").attributes[ATTR_PERCENTAGE] == 20
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 86

    await hass.services.async_call(
        FAN_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: "fan.den_fan"}, blocking=True
    )
    mock_api.set_values.assert_called_once_with(second.device_id, {"H00": 0})
    assert hass.states.get(FAN).state == STATE_ON


async def test_app_flags_hide_light_and_direction(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Fans marked in the app as having no light or no reverse lose those controls."""
    from homeassistant.components.fan import FanEntityFeature

    def flagged():
        device = make_device()
        device.hide_light = device.hide_direction = True
        return device

    mock_api.fetch_devices.side_effect = lambda: {DEVICE_ID: flagged()}
    await setup(hass, config_entry)
    assert hass.states.get(LIGHT) is None
    features = hass.states.get(FAN).attributes["supported_features"]
    assert not features & FanEntityFeature.DIRECTION


async def test_lightless_option_hides_and_restores_light(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Marking a fan as having no light kit removes its light, and unmarking restores it."""
    from custom_components.open_fansync.const import CONF_LIGHTLESS

    await setup(hass, config_entry)
    assert hass.states.get(LIGHT) is not None
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_LIGHTLESS: [DEVICE_ID]}
    )
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT) is None or hass.states.get(LIGHT).state == "unavailable"
    hass.config_entries.async_update_entry(config_entry, options={CONF_LIGHTLESS: []})
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT).state == STATE_OFF


def use_cct_model(mock_api: MagicMock, **status: int) -> None:
    """Make the Porch fan a model whose light has color temperature (H04)."""

    def device():
        d = make_device(H04=3000, **status)
        d.model = "Kute5-FDR1L3"
        return d

    mock_api.fetch_devices.side_effect = lambda: {DEVICE_ID: device()}
    mock_api.fetch_device.side_effect = lambda device_id: device()


async def test_color_follows_turn_on_as_second_write(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A light that is off ignores a color sent with the turn-on."""
    from homeassistant.components.light import ATTR_COLOR_TEMP_KELVIN

    use_cct_model(mock_api)
    await setup(hass, config_entry)
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: LIGHT, ATTR_BRIGHTNESS: 255, ATTR_COLOR_TEMP_KELVIN: 5000},
        blocking=True,
    )
    assert [c.args for c in mock_api.set_values.call_args_list] == [
        (DEVICE_ID, {"H0B": 1, "H0C": 100}),
        (DEVICE_ID, {"H04": 5000}),
    ]


async def test_color_on_lit_light_is_one_write(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    from homeassistant.components.light import ATTR_COLOR_TEMP_KELVIN

    use_cct_model(mock_api, H0B=1)
    await setup(hass, config_entry)
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: LIGHT, ATTR_COLOR_TEMP_KELVIN: 5000},
        blocking=True,
    )
    mock_api.set_values.assert_called_once_with(DEVICE_ID, {"H04": 5000})


async def test_home_shield_only_when_reported(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Home Shield is offered (disabled) only for devices that report it."""
    from homeassistant.helpers import entity_registry as er

    await setup(hass, config_entry)
    registry = er.async_get(hass)
    entry = registry.async_get(SHIELD)
    assert entry is not None and entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    def no_shield():
        device = make_device()
        del device.status["H0D"]
        return device

    mock_api.fetch_devices.side_effect = lambda: {DEVICE_ID: no_shield()}
    registry.async_remove(SHIELD)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(SHIELD) is None


async def test_fault_sensor(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """The fault register shows Fanimation's description of the code."""
    await setup(hass, config_entry)
    mock_api.push(DEVICE_ID, H0E=262)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.porch_fault")
    assert (state.state, state.attributes["code"]) == ("code_262", 262)
    assert state.attributes["description"] == "Stalled fault"
    mock_api.push(DEVICE_ID, H0E=999)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.porch_fault").state == "unknown"


async def test_diagnostics_hide_personal_data(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Diagnostics carry no email, password, MAC or real device id."""
    import json

    from custom_components.open_fansync.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"fan_max_speed": {FAN_UID: 87}}
    )
    await setup(hass, config_entry)
    result = await async_get_config_entry_diagnostics(hass, config_entry)
    text = json.dumps(result)
    for secret in ("user@example.com", "hunter2", "AABBCCDDEEFF", DEVICE_ID, LIGHT_ID):
        assert secret not in text
    assert result["entry"]["options"]["fan_max_speed"] == {"device A_H00": 87}
    assert result["devices"]["device A"]["model"] == "OdynCustom-FDR1L2"
    assert result["devices"]["device B"]["model"] == "Something-L2"


async def test_preset_modes_have_display_names(hass: HomeAssistant) -> None:
    """Every preset a fan can report has a translated, capitalized name."""
    import json
    from pathlib import Path

    from custom_components.open_fansync.info_model import describe_device

    root = Path(__file__).parent
    strings = json.loads(
        (root.parent / "custom_components/open_fansync/translations/en.json").read_text()
    )
    info_model = json.loads((root / "fixtures/info_model_live.json").read_text())
    presets: set[str] = set()
    for entry in info_model.values():
        for pattern in entry["informationModel"].get("familyMembers", []):
            model = pattern.strip("^$").replace(".*", "X").replace("\\", "").replace(".", "X")
            if spec := describe_device(info_model, model):
                for fan in spec.fans:
                    presets.update(fan.modes.values())
    assert presets
    for key in ("fan", "numbered_fan"):
        names = strings["entity"]["fan"][key]["state_attributes"]["preset_mode"]["state"]
        assert presets <= set(names)
        assert all(name[0].isupper() for name in names.values())


NORMALIZE = "switch.porch_normalize_speed"
TOP_SPEED = "number.porch_top_speed"


async def set_top_speed(hass: HomeAssistant, value: float) -> None:
    from homeassistant.components.number import (
        ATTR_VALUE,
        DOMAIN as NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: TOP_SPEED, ATTR_VALUE: value},
        blocking=True,
    )


async def test_top_speed_is_unavailable_until_normalizing(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Top speed greys out while the fan's Normalize speed switch is off."""
    from homeassistant.helpers import entity_registry as er

    report(mock_api, H00=1, H02=87)
    await setup(hass, config_entry)
    registry = er.async_get(hass)
    for entity_id in (NORMALIZE, TOP_SPEED):
        assert registry.async_get(entity_id).entity_category == "config"
    assert hass.states.get(NORMALIZE).state == STATE_OFF
    assert hass.states.get(TOP_SPEED).state == STATE_UNAVAILABLE

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: NORMALIZE}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(NORMALIZE).state == STATE_ON
    assert hass.states.get(TOP_SPEED).state == "unknown"  # not learned yet

    await set_top_speed(hass, 87)
    await hass.async_block_till_done()
    assert hass.states.get(TOP_SPEED).state == "87"
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 87}
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 100

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: NORMALIZE}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(TOP_SPEED).state == STATE_UNAVAILABLE
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 87
    # Kept for when normalization is turned back on.
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 87}


async def test_top_speed_box_is_limited_to_a_percentage(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """The top speed box only offers 1-100%, and the stored value stays in it."""
    from homeassistant.components.number import ATTR_MAX, ATTR_MIN, ATTR_STEP

    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"normalized_fans": [FAN_UID]}
    )
    await setup(hass, config_entry)
    attrs = hass.states.get(TOP_SPEED).attributes
    assert (attrs[ATTR_MIN], attrs[ATTR_MAX], attrs[ATTR_STEP]) == (1, 100, 1)
    assert attrs["unit_of_measurement"] == "%"

    # The coordinator keeps whatever reaches it in range too.
    coordinator = config_entry.runtime_data
    coordinator.async_set_max_speed(FAN_UID, 150)
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 100}
    coordinator.async_set_max_speed(FAN_UID, 0)
    assert config_entry.options[CONF_FAN_MAX_SPEED] == {FAN_UID: 1}


async def test_account_wide_normalization_carries_over(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Normalization set for every fan before keeps working, per fan from now on."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_NORMALIZE_SPEED: True}
    )
    await setup(hass, config_entry)
    assert hass.states.get(NORMALIZE).state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: NORMALIZE}, blocking=True
    )
    await hass.async_block_till_done()
    assert CONF_NORMALIZE_SPEED not in config_entry.options
    assert config_entry.options["normalized_fans"] == []
    assert hass.states.get(NORMALIZE).state == STATE_OFF


async def test_settings_work_during_an_outage(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Per-fan settings live in Home Assistant, so a cloud outage doesn't lock them."""
    await setup(hass, config_entry)
    mock_api.disconnect()
    mock_api.reconnect_failed(FanSyncError("down"))
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == STATE_UNAVAILABLE
    assert hass.states.get(NORMALIZE).state == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: NORMALIZE}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(NORMALIZE).state == STATE_ON
    assert hass.states.get(TOP_SPEED).state != STATE_UNAVAILABLE
