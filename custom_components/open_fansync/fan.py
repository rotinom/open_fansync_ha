"""Fan platform for Fanimation FanSync (unofficial)."""

from __future__ import annotations

from dataclasses import replace

from typing import Any

from homeassistant.components.fan import (
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    FanEntity,
    FanEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanSyncConfigEntry, FanSyncCoordinator
from .entity import FanSyncEntity
from .info_model import FanSpec


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one fan entity per fan the device's model describes."""
    coordinator = entry.runtime_data
    async_add_entities(
        FanSyncFan(
            coordinator,
            device_id,
            # Receivers in fans that can't reverse are flagged in the app.
            replace(fan, direction_key=None)
            if coordinator.reported[device_id].hide_direction
            else fan,
            index,
        )
        for device_id, spec in coordinator.specs.items()
        for index, fan in enumerate(spec.fans)
    )


def to_display(raw: int, top: int) -> int:
    """Rescale a reported speed so the fan's real top speed shows as 100%."""
    return max(1, min(100, round(raw * 100 / top)))


def to_raw(percentage: int, top: int) -> int:
    """Rescale a displayed speed back to what the device expects.

    100% is always sent as 100: the device clamps it to its own maximum, and
    the speed it settles at re-confirms the calibration.
    """
    if percentage >= 100:
        return 100
    return max(1, min(top, round(percentage * top / 100)))


class FanSyncFan(FanSyncEntity, FanEntity):
    """A fan of a FanSync device."""

    def __init__(
        self,
        coordinator: FanSyncCoordinator,
        device_id: str,
        spec: FanSpec,
        index: int,
    ) -> None:
        """Initialize the fan."""
        super().__init__(coordinator, device_id, spec.power_key)
        self._spec = spec
        # Named from the translations: "Porch Fan" next to "Porch Light".
        if index == 0:
            self._attr_translation_key = "fan"
        else:
            self._attr_translation_key = "numbered_fan"
            self._attr_translation_placeholders = {"number": str(index + 1)}
        features = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if spec.speed_key:
            features |= FanEntityFeature.SET_SPEED
        if spec.direction_key:
            features |= FanEntityFeature.DIRECTION
        if spec.mode_key and spec.modes:
            features |= FanEntityFeature.PRESET_MODE
            self._attr_preset_modes = list(spec.modes.values())
        self._attr_supported_features = features

    @property
    def _top_speed(self) -> int:
        """The raw speed shown as 100%."""
        if self.coordinator.normalizes(self.unique_id):
            return self.coordinator.max_speed(self.unique_id) or 100
        return 100

    @property
    def is_on(self) -> bool | None:
        """Return whether the fan is on."""
        power = self._status(self._spec.power_key)
        return None if power is None else power == 1

    @property
    def percentage(self) -> int | None:
        """Return the speed the device reports, or 0 when off."""
        if not self.is_on:
            return 0
        raw = self._status(self._spec.speed_key)
        if raw is None:
            return None
        return to_display(raw, self._top_speed)

    @property
    def current_direction(self) -> str | None:
        """Return the fan direction."""
        direction = self._status(self._spec.direction_key)
        if direction is None:
            return None
        return DIRECTION_REVERSE if direction == 1 else DIRECTION_FORWARD

    @property
    def preset_mode(self) -> str | None:
        """Return the fan mode, e.g. normal or fresh_air."""
        mode = self._status(self._spec.mode_key)
        return None if mode is None else self._spec.modes.get(mode)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the raw speed and calibration so normalization can be checked."""
        if not self._spec.speed_key:
            return None
        reported = self.coordinator.reported.get(self._device_id)
        return {
            "reported_speed": reported.status.get(self._spec.speed_key)
            if reported
            else None,
            "calibrated_top_speed": self.coordinator.max_speed(self.unique_id),
        }

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the fan on, optionally at a given speed or mode."""
        if percentage == 0:
            await self.async_turn_off()
            return
        values = {self._spec.power_key: 1}
        calibrate = None
        if percentage is not None and self._spec.speed_key:
            raw = to_raw(percentage, self._top_speed)
            values[self._spec.speed_key] = raw
            if raw >= self._spec.speed_range[1]:
                calibrate = (self.unique_id, self._spec.speed_key)
        if preset_mode is not None and self._spec.mode_key:
            values[self._spec.mode_key] = self._mode_value(preset_mode)
        await self._async_send(values, calibrate)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the fan off."""
        await self._async_send({self._spec.power_key: 0})

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the fan speed; 0 turns it off."""
        await self.async_turn_on(percentage=percentage)

    async def async_set_direction(self, direction: str) -> None:
        """Set the fan direction."""
        assert self._spec.direction_key
        await self._async_send(
            {self._spec.direction_key: 1 if direction == DIRECTION_REVERSE else 0}
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the fan mode."""
        assert self._spec.mode_key
        await self._async_send({self._spec.mode_key: self._mode_value(preset_mode)})

    def _mode_value(self, preset_mode: str) -> int:
        return next(v for v, name in self._spec.modes.items() if name == preset_mode)
