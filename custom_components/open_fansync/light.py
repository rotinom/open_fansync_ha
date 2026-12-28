"""Light platform for Fanimation FanSync (unofficial)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .coordinator import FanSyncConfigEntry, FanSyncCoordinator
from .entity import FanSyncEntity
from .info_model import LightSpec


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one light entity per light the device's model describes."""
    coordinator = entry.runtime_data
    async_add_entities(
        FanSyncLight(coordinator, device_id, light, index, has_fan=bool(spec.fans))
        for device_id, spec in coordinator.specs.items()
        if not coordinator.light_hidden(device_id)
        for index, light in enumerate(spec.lights)
    )


class FanSyncLight(FanSyncEntity, LightEntity):
    """A light of a FanSync device."""

    def __init__(
        self,
        coordinator: FanSyncCoordinator,
        device_id: str,
        spec: LightSpec,
        index: int,
        has_fan: bool,
    ) -> None:
        """Initialize the light."""
        super().__init__(coordinator, device_id, spec.power_key)
        self._spec = spec
        if index == 0 and not has_fan:
            # A light-only controller: the light is the device.
            self._attr_name = None
        elif index == 0:
            self._attr_translation_key = "light"
        else:
            self._attr_translation_key = "numbered_light"
            self._attr_translation_placeholders = {"number": str(index + 1)}

        if spec.color_temp_key and spec.color_temps:
            mode = ColorMode.COLOR_TEMP
            self._attr_min_color_temp_kelvin = spec.color_temps[0]
            self._attr_max_color_temp_kelvin = spec.color_temps[-1]
        elif spec.brightness_key:
            mode = ColorMode.BRIGHTNESS
        else:
            mode = ColorMode.ONOFF
        self._attr_color_mode = mode
        self._attr_supported_color_modes = {mode}

    @property
    def is_on(self) -> bool | None:
        """Return whether the light is on."""
        power = self._status(self._spec.power_key)
        return None if power is None else power == 1

    @property
    def brightness(self) -> int | None:
        """Return the brightness on Home Assistant's 0-255 scale."""
        percent = self._status(self._spec.brightness_key)
        if not percent:
            return None
        return value_to_brightness(self._spec.brightness_range, percent)

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the color temperature."""
        return self._status(self._spec.color_temp_key)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, optionally with brightness or color temperature.

        Only what needs to change is sent. A light that is off ignores a color
        sent with the turn-on, so the color follows as a second write.
        """
        values: dict[str, int] = {}
        if not self.is_on:
            values[self._spec.power_key] = 1
        later: dict[str, int] = {}
        if ATTR_BRIGHTNESS in kwargs and self._spec.brightness_key:
            low, high = self._spec.brightness_range
            values[self._spec.brightness_key] = max(
                low,
                min(
                    high,
                    round(
                        brightness_to_value(
                            self._spec.brightness_range, kwargs[ATTR_BRIGHTNESS]
                        )
                    ),
                ),
            )
        if ATTR_COLOR_TEMP_KELVIN in kwargs and self._spec.color_temp_key:
            # The device only offers a few fixed temperatures; pick the closest.
            wanted = kwargs[ATTR_COLOR_TEMP_KELVIN]
            later[self._spec.color_temp_key] = min(
                self._spec.color_temps, key=lambda kelvin: abs(kelvin - wanted)
            )
        if self._spec.power_key not in values:
            # Already lit: everything fits in one write.
            values |= later
            later = {}
        if values:
            await self._async_send(values)
        if later:
            await self._async_send(later)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self._async_send({self._spec.power_key: 0})
