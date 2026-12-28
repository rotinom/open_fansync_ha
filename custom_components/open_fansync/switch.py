"""Switch platform for Fanimation FanSync (unofficial): Home Shield and settings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanSyncConfigEntry, FanSyncCoordinator
from .entity import FanSettingEntity, FanSyncEntity
from .info_model import SwitchSpec


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a switch for each on/off setting the device's model describes."""
    coordinator = entry.runtime_data
    async_add_entities(
        FanSyncSwitch(coordinator, device_id, switch)
        for device_id, spec in coordinator.specs.items()
        for switch in spec.switches
        # The family lists Home Shield, but not every device has it.
        if switch.key in coordinator.reported[device_id].status
    )
    async_add_entities(
        NormalizeSpeedSwitch(coordinator, device_id, fan.power_key, index)
        for device_id, spec in coordinator.specs.items()
        for index, fan in enumerate(spec.fans)
        if fan.speed_key
    )


class FanSyncSwitch(FanSyncEntity, SwitchEntity):
    """An on/off setting of a FanSync device."""

    _attr_entity_category = EntityCategory.CONFIG
    # Home Shield (away mode) also stops the fan when turned on; few need it.
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: FanSyncCoordinator, device_id: str, spec: SwitchSpec
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_id, spec.key)
        self._spec = spec
        self._attr_translation_key = spec.translation_key

    @property
    def is_on(self) -> bool | None:
        """Return whether the setting is on."""
        value = self._status(self._spec.key)
        return None if value is None else value == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._async_send({self._spec.key: 1})

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._async_send({self._spec.key: 0})


class NormalizeSpeedSwitch(FanSettingEntity, SwitchEntity):
    """Show a fan's real top speed as 100%.

    Fans calibrate themselves when installed, so many never report 100%.
    """

    def __init__(
        self,
        coordinator: FanSyncCoordinator,
        device_id: str,
        power_key: str,
        index: int,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_id, power_key, index, "normalize_speed")

    @property
    def is_on(self) -> bool:
        """Return whether the fan's speed is normalized."""
        return self.coordinator.normalizes(self._fan_unique_id)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Normalize the fan's speed."""
        self.coordinator.async_set_normalized(self._fan_unique_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Show the fan's speed as it reports it."""
        self.coordinator.async_set_normalized(self._fan_unique_id, False)
