"""Base entity for Fanimation FanSync (unofficial)."""

from __future__ import annotations

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import FanSyncDevice
from .const import DOMAIN
from .coordinator import FanSyncCoordinator


class FanSyncEntity(CoordinatorEntity[FanSyncCoordinator]):
    """An entity backed by one status key group of a FanSync device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: FanSyncCoordinator, device_id: str, key: str
    ) -> None:
        """Initialize the entity; key is the status key that identifies it."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._attr_unique_id = f"{device_id}_{key}"
        device = self.device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            connections={(CONNECTION_NETWORK_MAC, device.mac_address)},
            manufacturer=device.brand,
            model=device.model,
            name=device.name,
            sw_version=device.firmware_version,
        )

    @property
    def device(self) -> FanSyncDevice:
        """Return what the device last reported."""
        return self.coordinator.data[self._device_id]

    @property
    def available(self) -> bool:
        """Return whether the device is on the account and its state is current."""
        return (
            super().available and not self.coordinator.offline and self._device_known
        )


    @property
    def _device_known(self) -> bool:
        return self._device_id in self.coordinator.data

    def _status(self, key: str | None) -> int | None:
        if key is None:
            return None
        return self.device.status.get(key)

    async def _async_send(
        self, values: dict[str, int], calibrate: tuple[str, str] | None = None
    ) -> None:
        await self.coordinator.async_send(self._device_id, values, calibrate)


class FanSettingEntity(FanSyncEntity):
    """A setting of the integration's for one fan, kept in Home Assistant.

    It needs no cloud connection, so it stays usable during an outage.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: FanSyncCoordinator,
        device_id: str,
        power_key: str,
        index: int,
        setting: str,
    ) -> None:
        """Initialize; setting names it, as in its translation key."""
        super().__init__(coordinator, device_id, f"{power_key}_{setting}")
        # The fan this setting belongs to.
        self._fan_unique_id = f"{device_id}_{power_key}"
        if index == 0:
            self._attr_translation_key = setting
        else:
            self._attr_translation_key = f"numbered_{setting}"
            self._attr_translation_placeholders = {"number": str(index + 1)}

    @property
    def available(self) -> bool:
        """Return whether the fan is still on the account."""
        return self._device_known
