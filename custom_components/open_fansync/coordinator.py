"""Data update coordinator for Fanimation FanSync (unofficial)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    FanSyncApi,
    FanSyncAuthError,
    FanSyncDevice,
    FanSyncError,
    FanSyncNotConnected,
)
from .const import (
    CONF_FAN_MAX_SPEED,
    CONF_FAST_POLL,
    CONF_LIGHTLESS,
    CONF_NORMALIZE_SPEED,
    CONF_NORMALIZED_FANS,
    CONF_POLL_INTERVAL,
    CONFIRM_TIMEOUT,
    DEFAULT_FAST_POLL,
    DOMAIN,
    FAST_POLL_ATTEMPTS,
    FAST_POLL_INTERVAL,
    UPDATE_INTERVAL,
)
from .info_model import DeviceSpec, describe_device

_LOGGER = logging.getLogger(__name__)

type FanSyncConfigEntry = ConfigEntry[FanSyncCoordinator]


@dataclass
class _Pending:
    """A command sent to a device that it has not yet confirmed."""

    expected: dict[str, int]
    # What the device reported for each key before the command.
    before: dict[str, int | None]
    # (fan unique_id, speed key) when the command asked a fan for top speed.
    calibrate: tuple[str, str] | None = None
    attempts: int = 0
    # The device acknowledged receiving every value.
    acked: bool = False
    cancel: Callable[[], None] | None = field(default=None, repr=False)

    def confirmed_by(self, status: dict[str, int]) -> bool:
        """Return whether the device has acted on every value.

        A value counts as confirmed when the device reports it, or reports a
        new value different from before: a fan asked for 100% may settle at
        its calibrated maximum, such as 87%.
        """
        for key, wanted in self.expected.items():
            reported = status.get(key)
            if reported == wanted:
                continue
            if reported is None or reported == self.before.get(key):
                return False
        return True


class FanSyncCoordinator(DataUpdateCoordinator[dict[str, FanSyncDevice]]):
    """Track every device on the account from the FanSync cloud's pushes.

    Devices report changes over the websocket, whoever made them. A full read
    runs at setup, after reconnecting, and every UPDATE_INTERVAL as a safety
    net in case a push is missed.

    data holds what each device last reported, with any unconfirmed command
    laid over it so the UI reflects a change immediately.
    """

    config_entry: FanSyncConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: FanSyncConfigEntry,
        api: FanSyncApi,
        info_model: dict[str, Any],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=poll_interval(entry),
        )
        self.api = api
        self._info_model = info_model
        self.specs: dict[str, DeviceSpec] = {}
        # What each device actually reported, without pending commands.
        self.reported: dict[str, FanSyncDevice] = {}
        self._pending: dict[str, _Pending] = {}
        self._unsubscribe: list[Callable[[], None]] = []
        # True once reconnecting has failed at least once: what is shown may
        # be out of date, so entities report unavailable until it is back.
        self.offline = False
        self.lightless_at_setup: set[str] = set()

    @callback
    def async_start_push(self) -> None:
        """Listen for device changes, acknowledgements and disconnects."""
        self._unsubscribe = [
            self.api.subscribe(self._handle_change),
            self.api.subscribe_acks(self._handle_ack),
            self.api.on_disconnect(self._handle_disconnect),
            self.api.on_reconnect(self._handle_reconnect),
            self.api.on_reconnect_error(self._handle_reconnect_error),
        ]

    @callback
    def _handle_change(self, device_id: str, changes: dict[str, int]) -> None:
        """Apply a pushed change to what the device reported."""
        device = self.reported.get(device_id)
        if device is None:
            _LOGGER.debug("Change for unknown device %s: %s", device_id, changes)
            return
        _LOGGER.debug("%s reported %s", device_id, changes)
        self.reported = {
            **self.reported,
            device_id: replace(device, status={**device.status, **changes}),
        }
        self._check_pending(device_id)
        self.async_set_updated_data(self._with_pending())

    @callback
    def _handle_ack(self, device_id: str, values: dict[str, int], ok: bool) -> None:
        """Note that a device received (or refused) a command."""
        pending = self._pending.get(device_id)
        if pending is None or any(
            pending.expected.get(key) != value for key, value in values.items()
        ):
            # Already confirmed, or superseded by a later command.
            return
        if ok:
            _LOGGER.debug("%s acknowledged %s", device_id, values)
            pending.acked = True
            return
        # Not proof of refusal: some fans apply a write and still answer
        # "error". Keep waiting for what the device reports.
        _LOGGER.debug("%s answered error to %s", device_id, values)

    @callback
    def _handle_disconnect(self) -> None:
        """Note a dropped websocket; the library reconnects by itself."""
        _LOGGER.debug("FanSync connection dropped; reconnecting")

    @callback
    def _handle_reconnect_error(self, err: FanSyncError) -> None:
        """Show devices as unavailable once a quick reconnect has failed."""
        if isinstance(err, FanSyncAuthError):
            _LOGGER.warning("FanSync rejected the login: %s", err)
            self.config_entry.async_start_reauth(self.hass)
        if not self.offline:
            _LOGGER.warning("Lost connection to FanSync; retrying in the background")
            self.offline = True
            self.async_update_listeners()

    @callback
    def _handle_reconnect(self) -> None:
        """Read everything again: changes made while disconnected were not pushed."""
        if self.offline:
            _LOGGER.warning("Reconnected to FanSync")
        self.offline = False
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), "open_fansync resync"
        )

    async def _async_update_data(self) -> dict[str, FanSyncDevice]:
        if not self.api.connected:
            # The library is already reconnecting; logging in here as well
            # would only double the load on a cloud that is struggling.
            raise UpdateFailed("Not connected to FanSync; reconnecting")
        try:
            devices = await self.api.fetch_devices()
        except FanSyncAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except FanSyncError as err:
            raise UpdateFailed(str(err)) from err

        for device_id, device in devices.items():
            if device_id not in self.specs:
                spec = describe_device(self._info_model, device.model)
                if spec is None:
                    _LOGGER.warning(
                        "FanSync device %s has unknown model %s; please open an "
                        "issue with this model so support can be added",
                        device.name,
                        device.model,
                    )
                    continue
                self.specs[device_id] = spec

        self.reported = devices
        for device_id in list(self._pending):
            self._check_pending(device_id)
        return self._with_pending()

    def _with_pending(self) -> dict[str, FanSyncDevice]:
        """Return the reported state with unconfirmed commands applied."""
        data = dict(self.reported)
        for device_id, pending in self._pending.items():
            if device_id in data:
                device = data[device_id]
                data[device_id] = replace(
                    device, status={**device.status, **pending.expected}
                )
        return data

    async def async_send(
        self,
        device_id: str,
        values: dict[str, int],
        calibrate: tuple[str, str] | None = None,
    ) -> None:
        """Send values to a device, show them now, then poll until confirmed.

        calibrate is (fan unique_id, speed key) when the command asks a fan for
        its top speed, so the speed it settles at can be recorded.
        """
        _LOGGER.debug("Setting %s on %s", values, device_id)
        try:
            await self.api.set_values(device_id, values)
        except FanSyncAuthError as err:
            _LOGGER.warning("Command %s to %s rejected: %s", values, device_id, err)
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(f"FanSync rejected the login: {err}") from err
        except FanSyncNotConnected as err:
            raise HomeAssistantError(
                "Not connected to FanSync; reconnecting in the background"
            ) from err
        except FanSyncError as err:
            _LOGGER.warning("Command %s to %s failed: %s", values, device_id, err)
            raise HomeAssistantError(f"Could not reach FanSync: {err}") from err

        reported = self.reported.get(device_id)
        status = reported.status if reported else {}
        pending = self._pending.get(device_id)
        if pending is None:
            pending = _Pending(expected={}, before={})
            self._pending[device_id] = pending
        elif pending.cancel:
            pending.cancel()
            pending.cancel = None
        # A second command while the first is unconfirmed extends it.
        for key, value in values.items():
            pending.before.setdefault(key, status.get(key))
            pending.expected[key] = value
        pending.calibrate = calibrate or pending.calibrate
        pending.attempts = 0
        pending.acked = False

        self.async_set_updated_data(self._with_pending())
        if self.fast_poll:
            self._schedule_fast_poll(device_id)
        else:
            self._schedule_timeout(device_id)

    @property
    def fast_poll(self) -> bool:
        """Return whether devices are re-read while a command is unconfirmed."""
        return bool(self.config_entry.options.get(CONF_FAST_POLL, DEFAULT_FAST_POLL))

    @callback
    def _schedule_timeout(self, device_id: str) -> None:
        """Give up on a command if the device has not reported it in time."""
        pending = self._pending.get(device_id)
        if pending is None:
            return

        @callback
        def _expire(_now: Any) -> None:
            pending.cancel = None
            if self._pending.get(device_id) is pending:
                self._expire_pending(device_id)

        pending.cancel = async_call_later(self.hass, CONFIRM_TIMEOUT, _expire)

    @callback
    def _schedule_fast_poll(self, device_id: str) -> None:
        """Read the device soon, in case its change is not pushed."""
        pending = self._pending.get(device_id)
        if pending is None:
            return

        async def _poll(_now: Any) -> None:
            await self._async_fast_poll(device_id)

        pending.cancel = async_call_later(self.hass, FAST_POLL_INTERVAL, _poll)

    async def _async_fast_poll(self, device_id: str) -> None:
        pending = self._pending.get(device_id)
        if pending is None:
            return
        pending.cancel = None
        pending.attempts += 1
        try:
            device = await self.api.fetch_device(device_id)
        except FanSyncError as err:
            _LOGGER.debug("Fast poll of %s failed: %s", device_id, err)
        else:
            self.reported = {**self.reported, device_id: device}
            if self._check_pending(device_id):
                self.async_set_updated_data(self._with_pending())
                return

        if self._pending.get(device_id) is not pending:
            return
        if pending.attempts >= FAST_POLL_ATTEMPTS:
            self._expire_pending(device_id)
            return
        self._schedule_fast_poll(device_id)

    @callback
    def _expire_pending(self, device_id: str) -> None:
        """Stop waiting for a command the device has not reported."""
        pending = self._pending.get(device_id)
        if pending is None:
            return
        self._drop_pending(device_id)
        self._learn_unchanged_top_speed(device_id, pending)
        spec = self.specs.get(device_id)
        kept = (
            {
                key: value
                for key, value in pending.expected.items()
                if key in spec.power_keys
            }
            if pending.acked and spec
            else {}
        )
        if kept:
            # Some fans apply an on/off change and acknowledge it but never
            # report it. Keep the power state; the next push or poll replaces
            # it with what the device reports. Speed, brightness and color are
            # not kept: an unreported change there usually means the device
            # kept its old value.
            _LOGGER.debug("%s acknowledged %s without reporting it", device_id, kept)
            device = self.reported.get(device_id)
            if device is not None:
                self.reported = {
                    **self.reported,
                    device_id: replace(device, status={**device.status, **kept}),
                }
        else:
            _LOGGER.debug(
                "%s did not confirm %s; showing what it reports",
                device_id,
                pending.expected,
            )
        self.async_set_updated_data(self._with_pending())

    def _check_pending(self, device_id: str) -> bool:
        """Clear a pending command the device has confirmed; return whether it did."""
        pending = self._pending.get(device_id)
        device = self.reported.get(device_id)
        if pending is None or device is None:
            return False
        if not pending.confirmed_by(device.status):
            return False
        self._drop_pending(device_id)
        if pending.calibrate:
            unique_id, speed_key = pending.calibrate
            self._learn_max_speed(unique_id, device.status.get(speed_key))
        return True

    def _learn_unchanged_top_speed(self, device_id: str, pending: _Pending) -> None:
        """Learn a top speed from a full-speed request that changed nothing.

        A fan already running at its calibrated top (say 87) that is asked
        for 100 stays at 87 and reports no change. If it acknowledged the
        request and is running, the speed it stayed at is its top.
        """
        device = self.reported.get(device_id)
        spec = self.specs.get(device_id)
        if not (pending.calibrate and pending.acked and device and spec):
            return
        unique_id, speed_key = pending.calibrate
        power_key = next(
            (fan.power_key for fan in spec.fans if fan.speed_key == speed_key), None
        )
        speed = device.status.get(speed_key)
        if (
            power_key
            and device.status.get(power_key)
            and speed is not None
            and speed == pending.before.get(speed_key)
        ):
            self._learn_max_speed(unique_id, speed)

    @callback
    def _drop_pending(self, device_id: str) -> None:
        """Forget a device's pending command and stop polling for it."""
        pending = self._pending.pop(device_id, None)
        if pending is not None and pending.cancel:
            pending.cancel()
            pending.cancel = None

    async def async_shutdown(self) -> None:
        """Stop listening and cancel pending fast polls."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        for device_id in list(self._pending):
            self._drop_pending(device_id)
        await super().async_shutdown()

    @callback
    def async_apply_options(self) -> None:
        """Pick up changed options without reloading."""
        interval = poll_interval(self.config_entry)
        if interval != self.update_interval:
            self.update_interval = interval
            # Drop the read scheduled with the old interval.
            self._unschedule_refresh()
            self._schedule_refresh()
        self.async_update_listeners()

    def pending_commands(self) -> dict[str, dict[str, int]]:
        """Return the values sent to each device that it has not yet confirmed."""
        return {
            device_id: dict(pending.expected)
            for device_id, pending in self._pending.items()
        }

    def light_hidden(self, device_id: str) -> bool:
        """Return whether a fan's light kit is known to be missing."""
        device = self.reported.get(device_id)
        spec = self.specs.get(device_id)
        if device is None or spec is None or not spec.fans:
            # Light-only controllers always have their light.
            return False
        return device.hide_light or device_id in self.config_entry.options.get(
            CONF_LIGHTLESS, []
        )

    # Fan speed normalization

    def fan_unique_ids(self) -> list[str]:
        """Return the unique id of every fan with a speed setting."""
        return [
            f"{device_id}_{fan.power_key}"
            for device_id, spec in self.specs.items()
            for fan in spec.fans
            if fan.speed_key
        ]

    def normalizes(self, unique_id: str) -> bool:
        """Return whether a fan's speed is shown against its real top speed."""
        options = self.config_entry.options
        normalized = options.get(CONF_NORMALIZED_FANS)
        if normalized is None:
            return bool(options.get(CONF_NORMALIZE_SPEED, False))
        return unique_id in normalized

    @callback
    def async_set_normalized(self, unique_id: str, normalize: bool) -> None:
        """Turn normalization of one fan on or off."""
        normalized = {
            fan for fan in self.fan_unique_ids() if self.normalizes(fan)
        } | set(self.config_entry.options.get(CONF_NORMALIZED_FANS, []))
        if normalize:
            normalized.add(unique_id)
        else:
            normalized.discard(unique_id)
        options = dict(self.config_entry.options)
        options.pop(CONF_NORMALIZE_SPEED, None)
        options[CONF_NORMALIZED_FANS] = sorted(normalized)
        self.hass.config_entries.async_update_entry(self.config_entry, options=options)

    @callback
    def async_set_max_speed(self, unique_id: str, speed: int) -> None:
        """Record a fan's top speed typed in by the user, kept within 1-100."""
        self._save_max_speed(unique_id, min(max(int(speed), 1), 100))

    def max_speed(self, unique_id: str) -> int | None:
        """Return the recorded top speed of a fan, if known."""
        speed = self.config_entry.options.get(CONF_FAN_MAX_SPEED, {}).get(unique_id)
        # Older or hand-edited options may hold anything; keep it a percentage.
        return min(max(int(speed), 1), 100) if speed else None

    def _learn_max_speed(self, unique_id: str, speed: int | None) -> None:
        """Record the speed a fan settled at after being asked for full speed."""
        if not speed or speed == self.max_speed(unique_id):
            return
        _LOGGER.debug("Learned top speed %s for %s", speed, unique_id)
        self._save_max_speed(unique_id, speed)

    def _save_max_speed(self, unique_id: str, speed: int) -> None:
        options = dict(self.config_entry.options)
        options[CONF_FAN_MAX_SPEED] = {
            **options.get(CONF_FAN_MAX_SPEED, {}),
            unique_id: speed,
        }
        self.hass.config_entries.async_update_entry(self.config_entry, options=options)


def poll_interval(entry: ConfigEntry) -> timedelta | None:
    """Return how often to read every device, or None for never."""
    seconds = entry.options.get(CONF_POLL_INTERVAL)
    if seconds is None:
        return UPDATE_INTERVAL
    return timedelta(seconds=seconds) if seconds else None
