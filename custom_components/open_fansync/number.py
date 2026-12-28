"""Number platform for Fanimation FanSync (unofficial): each fan's top speed."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanSyncConfigEntry, FanSyncCoordinator
from .entity import FanSettingEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a top speed setting for each fan with a speed."""
    coordinator = entry.runtime_data
    async_add_entities(
        TopSpeedNumber(coordinator, device_id, fan.power_key, index)
        for device_id, spec in coordinator.specs.items()
        for index, fan in enumerate(spec.fans)
        if fan.speed_key
    )


class TopSpeedNumber(FanSettingEntity, NumberEntity):
    """The highest speed a fan reports, shown as 100% when normalizing.

    Learned when the fan is set to 100%, or typed in. Unavailable while the
    fan's Normalize speed switch is off, since nothing uses it then.
    """

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        coordinator: FanSyncCoordinator,
        device_id: str,
        power_key: str,
        index: int,
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator, device_id, power_key, index, "top_speed")

    @property
    def available(self) -> bool:
        """Return whether the setting is in use."""
        return super().available and self.coordinator.normalizes(self._fan_unique_id)

    @property
    def native_value(self) -> int | None:
        """Return the fan's top speed, if known yet."""
        return self.coordinator.max_speed(self._fan_unique_id)

    async def async_set_native_value(self, value: float) -> None:
        """Record a top speed typed in by the user."""
        self.coordinator.async_set_max_speed(self._fan_unique_id, round(value))
