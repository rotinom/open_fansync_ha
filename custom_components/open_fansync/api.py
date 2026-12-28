"""FanSync cloud access for the integration, built on open_fansync's async client.

This turns the library's models into FanSyncDevice records and maps its
exceptions to the ones the integration cares about. The library keeps the
connection up (auto_reconnect); requests made while it is down fail at once
with FanSyncNotConnected instead of each trying to log in.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
import logging
from typing import Any, TypeVar

import aiohttp
from open_fansync import (
    AuthFailed,
    CertificateError,
    DeviceAck,
    DeviceChangeEvent,
    FanSyncClient,
    NotConnected,
    WebsocketAuthException,
)
from open_fansync import FanSyncError as LibraryError

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

ChangeCallback = Callable[[str, dict[str, int]], None]
AckCallback = Callable[[str, dict[str, int], bool], None]


class FanSyncError(Exception):
    """Communication with the FanSync cloud failed."""


class FanSyncAuthError(FanSyncError):
    """The FanSync cloud rejected the password."""


class FanSyncCertificateError(FanSyncError):
    """The FanSync cloud's TLS certificate failed verification."""


class FanSyncNotConnected(FanSyncError):
    """The connection is down; it is being re-established in the background."""


@dataclass
class FanSyncDevice:
    """State of one device on the account."""

    device_id: str
    name: str
    brand: str
    model: str
    firmware_version: str
    mac_address: str
    fields: list[str]
    status: dict[str, int] = field(default_factory=dict)
    # Set in the phone app. Only True is trusted: an unset flag proves nothing.
    hide_light: bool = False
    hide_direction: bool = False


class FanSyncApi:
    """One logged-in connection to the FanSync cloud, shared by all devices."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        verify_ssl: bool = True,
    ) -> None:
        """Create the client; nothing connects until login()."""
        self.verify_ssl = verify_ssl
        self._client = FanSyncClient(
            email, password, session, verify_ssl=verify_ssl, auto_reconnect=True
        )
        # Device names and hardware details, from the last full fetch.
        self._devices: dict[str, FanSyncDevice] = {}

    @property
    def connected(self) -> bool:
        """Return whether the websocket is open."""
        return self._client.connected

    async def login(self) -> None:
        """Log in and open the websocket; the library keeps it open from then on."""
        await _guard(self._client.login())

    async def close(self) -> None:
        """Close the websocket and stop reconnecting."""
        await self._client.close()

    async def fetch_info_model(self) -> dict[str, Any]:
        """Download the device-family descriptions; no login needed."""
        return await _guard(self._client.fetch_info_model())

    async def fetch_devices(self) -> dict[str, FanSyncDevice]:
        """Return the current state of every device that answered.

        A device that fails to answer is left out (its entities show as
        unavailable) rather than failing the whole account. Only if every
        device fails is it an error.
        """
        listed = await _guard(self._client.list_devices())
        devices: dict[str, FanSyncDevice] = {}
        failures: list[str] = []
        for entry in listed.data:
            if not entry.device:
                continue
            try:
                got = (await _guard(self._client.get_device(entry.device))).data
            except FanSyncNotConnected:
                raise
            except FanSyncError as err:
                _LOGGER.warning("Could not read FanSync device %s: %s", entry.device, err)
                failures.append(entry.device)
                continue
            devices[got.device] = FanSyncDevice(
                device_id=got.device,
                name=entry.properties.displayName,
                brand=got.profile.esh.brand,
                model=got.profile.esh.model,
                firmware_version=got.profile.module.firmware_version,
                mac_address=got.profile.module.mac_address,
                fields=list(got.fields),
                status=dict(got.status),
                hide_light=entry.properties.hideLightDimmer is True,
                hide_direction=entry.properties.hideFanDirection is True,
            )
        if failures and not devices:
            raise FanSyncError(f"No FanSync device answered ({len(failures)} tried)")
        self._devices = devices
        return {
            device_id: replace(device, status=dict(device.status), fields=list(device.fields))
            for device_id, device in devices.items()
        }

    async def fetch_device(self, device_id: str) -> FanSyncDevice:
        """Return the current state of one device."""
        cached = self._devices.get(device_id)
        if cached is None:
            devices = await self.fetch_devices()
            if device_id not in devices:
                raise FanSyncError(f"Device {device_id} is not on the account")
            return devices[device_id]
        got = (await _guard(self._client.get_device(device_id))).data
        cached.fields = list(got.fields)
        return replace(cached, status=dict(got.status), fields=list(got.fields))

    async def set_values(self, device_id: str, values: dict[str, int]) -> None:
        """Send new status values to a device.

        This returns once the cloud accepts the request. The device's own
        acknowledgement arrives later through subscribe_acks().
        """
        await _guard(self._client.set_device(device_id, values))

    def subscribe(self, callback: ChangeCallback) -> Callable[[], None]:
        """Call callback(device_id, changed_status) when a device reports a change."""

        def _on_event(event: DeviceChangeEvent) -> None:
            callback(event.data.device, dict(event.data.changes.status))

        return self._client.subscribe(_on_event)

    def subscribe_acks(self, callback: AckCallback) -> Callable[[], None]:
        """Call callback(device_id, values, ok) when a device acknowledges a set."""

        def _on_ack(ack: DeviceAck) -> None:
            callback(ack.device, dict(ack.values), ack.ok)

        return self._client.subscribe_acks(_on_ack)

    def on_disconnect(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call callback when the websocket drops; reconnecting starts by itself."""
        return self._client.on_disconnect(callback)

    def on_reconnect(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call callback once the connection is back."""
        return self._client.on_reconnect(callback)

    def on_reconnect_error(
        self, callback: Callable[[FanSyncError], None]
    ) -> Callable[[], None]:
        """Call callback(error) after each failed reconnect attempt.

        A FanSyncAuthError means the password was refused and retrying stopped.
        """

        def _on_error(err: Exception) -> None:
            callback(_translate(err))

        return self._client.on_reconnect_error(_on_error)


def _translate(err: BaseException) -> FanSyncError:
    """Return this module's exception for a library exception."""
    if isinstance(err, FanSyncError):
        return err
    message = str(err) or type(err).__name__
    if isinstance(err, WebsocketAuthException):
        # The password was just accepted over HTTP; this is a cloud glitch.
        return FanSyncError(message)
    if isinstance(err, AuthFailed):
        return FanSyncAuthError(message)
    if isinstance(err, CertificateError):
        return FanSyncCertificateError(message)
    if isinstance(err, NotConnected):
        return FanSyncNotConnected("Not connected to FanSync; reconnecting")
    return FanSyncError(message)


async def _guard(awaitable: Awaitable[_T]) -> _T:
    """Await, turning library exceptions into this module's."""
    try:
        return await awaitable
    except LibraryError as err:
        raise _translate(err) from err
