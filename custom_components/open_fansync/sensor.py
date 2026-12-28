"""Fault sensor for Fanimation FanSync (unofficial)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FanSyncConfigEntry, FanSyncCoordinator
from .entity import FanSyncEntity
from .info_model import DeviceSpec

# State keys; their words are in translations/<language>.json, so every state
# can be translated. Fanimation's fault codes are 250-269.
NO_FAULT = "none"
UNKNOWN_FAULT = "unknown"
FAULT_CODES = range(250, 270)
OPTIONS = [NO_FAULT, *(f"code_{code}" for code in FAULT_CODES), UNKNOWN_FAULT]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanSyncConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a fault sensor for each device that reports its fault register."""
    coordinator = entry.runtime_data
    async_add_entities(
        FanSyncErrorSensor(coordinator, device_id, spec)
        for device_id, spec in coordinator.specs.items()
        if spec.error_key
        and spec.error_key in coordinator.reported[device_id].status
    )


class FanSyncErrorSensor(FanSyncEntity, SensorEntity):
    """The fault a device reports, in the words of Fanimation's device list."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "fault"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = OPTIONS

    def __init__(
        self, coordinator: FanSyncCoordinator, device_id: str, spec: DeviceSpec
    ) -> None:
        """Initialize the sensor."""
        assert spec.error_key
        super().__init__(coordinator, device_id, spec.error_key)
        self._key = spec.error_key
        # Fanimation's English description, for the attributes.
        self._texts = spec.error_texts

    @property
    def native_value(self) -> str | None:
        """Return the fault as a state key."""
        code = self._status(self._key)
        if code is None:
            return None
        if code == 0:
            return NO_FAULT
        return f"code_{code}" if code in FAULT_CODES else UNKNOWN_FAULT

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the raw code and Fanimation's description of it."""
        code = self._status(self._key)
        return {"code": code, "description": self._texts.get(code) if code else None}
