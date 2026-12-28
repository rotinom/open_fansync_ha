"""Tests for the wrapper around open_fansync's async client."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

from open_fansync import (
    AuthFailed,
    DeviceAck,
    DeviceChangeEvent,
    FanSyncConnectionError,
    GetDeviceResponse,
    ListDevicesResponse,
    RequestFailed,
)
import pytest

from custom_components.open_fansync.api import (
    FanSyncApi,
    FanSyncAuthError,
    FanSyncError,
)

from .conftest import DEVICE_ID


def get_response(**status: int) -> GetDeviceResponse:
    return GetDeviceResponse(
        id=3,
        status="ok",
        response="get",
        data={
            "users": [],
            "status": {"H00": 1, "H02": 40, **status},
            "fields": ["H00", "H02"],
            "profile": {
                "module": {
                    "firmware_version": "0.0.0",
                    "local_ip": "192.0.2.10",
                    "ssid": "my-wifi",
                    "mac_address": "AABBCCDDEEFF",
                },
                "esh": {
                    "brand": "Fanimation",
                    "esh_version": "0.0.4",
                    "class": 0,
                    "device_id": "F",
                    "model": "OdynCustom-FDR1L2",
                },
            },
            "device": DEVICE_ID,
            "connected": 1,
            "device_state": "idle",
        },
    )


LISTED = ListDevicesResponse(
    id=2,
    status="ok",
    data=[
        {
            "device": DEVICE_ID,
            "properties": {
                "displayName": "Porch",
                "deviceHasBeenConfigured": True,
                "ignoreUpdateVersion": "",
            },
        },
        # Entries without a device id are not devices.
        {
            "properties": {
                "displayName": "Ghost",
                "deviceHasBeenConfigured": False,
                "ignoreUpdateVersion": "",
            },
        },
    ],
)


@pytest.fixture
def client() -> Generator[MagicMock]:
    """Replace open_fansync's FanSyncClient with a connected fake."""
    with patch(
        "custom_components.open_fansync.api.FanSyncClient", autospec=True
    ) as client_class:
        client = client_class.return_value
        client.connected = True
        client.list_devices.return_value = LISTED
        client.get_device.side_effect = lambda device_id: get_response()
        yield client


def make_api() -> FanSyncApi:
    return FanSyncApi(MagicMock(), "user@example.com", "pw")


async def test_fetch_devices(client: MagicMock) -> None:
    """Listed devices are read one by one into FanSyncDevice records."""
    devices = await make_api().fetch_devices()

    assert list(devices) == [DEVICE_ID]
    device = devices[DEVICE_ID]
    assert (device.name, device.model, device.status) == (
        "Porch",
        "OdynCustom-FDR1L2",
        {"H00": 1, "H02": 40},
    )
    client.get_device.assert_awaited_once_with(DEVICE_ID)


async def test_fetch_device_reads_only_that_device(client: MagicMock) -> None:
    """After a full fetch, one device is read without listing again."""
    api = make_api()
    await api.fetch_devices()
    client.get_device.side_effect = lambda device_id: get_response(H02=55)

    device = await api.fetch_device(DEVICE_ID)

    assert device.status["H02"] == 55
    assert device.name == "Porch"
    client.list_devices.assert_awaited_once()


async def test_refused_request_is_not_retried(client: MagicMock) -> None:
    """A request the cloud answers with an error is sent once and reported."""
    client.set_device.side_effect = RequestFailed("set", {"status": "error"})
    with pytest.raises(FanSyncError):
        await make_api().set_values(DEVICE_ID, {"H00": 0})
    client.login.assert_not_awaited()
    assert client.set_device.await_count == 1


async def test_auth_failure(client: MagicMock) -> None:
    """A rejected login is a FanSyncAuthError, not retried."""
    client.login.side_effect = AuthFailed("bad")
    with pytest.raises(FanSyncAuthError):
        await make_api().login()


async def test_events_and_acks_are_passed_on(client: MagicMock) -> None:
    """Pushes reach subscribers as plain device ids and status dicts."""
    api = make_api()
    changes: list[Any] = []
    acks: list[Any] = []
    api.subscribe(lambda *args: changes.append(args))
    api.subscribe_acks(lambda *args: acks.append(args))

    client.subscribe.call_args.args[0](
        DeviceChangeEvent(
            event="device_change",
            data={"device": DEVICE_ID, "changes": {"status": {"H02": 50}}},
        )
    )
    client.subscribe_acks.call_args.args[0](
        DeviceAck(device=DEVICE_ID, request_id=4, values={"H02": 50}, ok=True)
    )

    assert changes == [(DEVICE_ID, {"H02": 50})]
    assert acks == [(DEVICE_ID, {"H02": 50}, True)]


async def test_close(client: MagicMock) -> None:
    """close() closes the client."""
    await make_api().close()
    client.close.assert_awaited_once()


def test_client_gets_the_shared_session() -> None:
    """The client uses Home Assistant's HTTP session, not its own."""
    session = MagicMock()
    with patch("custom_components.open_fansync.api.FanSyncClient") as client_class:
        FanSyncApi(session, "user@example.com", "pw")
    client_class.assert_called_once_with(
        "user@example.com", "pw", session, verify_ssl=True, auto_reconnect=True
    )


def test_verify_ssl_is_passed_on() -> None:
    """Turning certificate checks off reaches the library."""
    with patch("custom_components.open_fansync.api.FanSyncClient") as client_class:
        api = FanSyncApi(MagicMock(), "user@example.com", "pw", verify_ssl=False)
    assert api.verify_ssl is False
    assert client_class.call_args.kwargs["verify_ssl"] is False


async def test_certificate_error(client: MagicMock) -> None:
    """A rejected certificate gets its own error, so the user can be told what to do."""
    from open_fansync import CertificateError

    from custom_components.open_fansync.api import FanSyncCertificateError

    client.login.side_effect = CertificateError("bad cert")
    with pytest.raises(FanSyncCertificateError):
        await make_api().login()



async def test_unusable_reply_is_not_retried(client: MagicMock) -> None:
    """An answer the library can't parse is an error, not a reason to reconnect.

    With only one device on the account, that device failing fails the update.
    """
    from open_fansync import InvalidResponse

    client.get_device.side_effect = InvalidResponse("get", {"status": "ok", "data": {}})
    api = make_api()
    with pytest.raises(FanSyncError):
        await api.fetch_devices()
    client.login.assert_not_awaited()


async def test_requests_are_not_retried_or_reconnected(client: MagicMock) -> None:
    """Reconnecting is the library's job: a dropped request just fails, once."""
    client.set_device.side_effect = FanSyncConnectionError("gone")
    with pytest.raises(FanSyncError):
        await make_api().set_values(DEVICE_ID, {"H00": 0})
    assert client.set_device.await_count == 1
    client.login.assert_not_awaited()
    client.close.assert_not_awaited()


async def test_not_connected_has_its_own_error(client: MagicMock) -> None:
    """While the library is reconnecting, requests fail fast with a clear error."""
    from open_fansync import NotConnected

    from custom_components.open_fansync.api import FanSyncNotConnected

    client.set_device.side_effect = NotConnected("Not connected to FanSync")
    with pytest.raises(FanSyncNotConnected):
        await make_api().set_values(DEVICE_ID, {"H00": 0})


async def test_websocket_login_refusal_is_not_an_auth_error(client: MagicMock) -> None:
    """The password got past HTTP; a websocket refusal is the cloud, not the user."""
    from open_fansync import WebsocketAuthException

    client.login.side_effect = WebsocketAuthException("refused")
    with pytest.raises(FanSyncError) as err:
        await make_api().login()
    assert not isinstance(err.value, FanSyncAuthError)


SECOND = "0123456789abcdef"


def listed_twice() -> ListDevicesResponse:
    return ListDevicesResponse(
        id=2,
        status="ok",
        data=[
            {"device": DEVICE_ID, "properties": {"displayName": "Porch"}},
            {"device": SECOND, "properties": {"displayName": "Den"}},
        ],
    )


async def test_one_bad_device_does_not_break_the_account(client: MagicMock) -> None:
    """A device that doesn't answer is skipped; the others still update."""
    from open_fansync import TimedOutException

    client.list_devices.return_value = listed_twice()

    def get(device_id: str) -> GetDeviceResponse:
        if device_id == SECOND:
            raise TimedOutException("no answer")
        return get_response()

    client.get_device.side_effect = get
    devices = await make_api().fetch_devices()
    assert list(devices) == [DEVICE_ID]


async def test_every_device_failing_fails_the_update(client: MagicMock) -> None:
    """If no device answers, that's an outage, not a partial result."""
    from open_fansync import TimedOutException

    client.list_devices.return_value = listed_twice()
    client.get_device.side_effect = TimedOutException("no answer")
    with pytest.raises(FanSyncError):
        await make_api().fetch_devices()


async def test_dropping_mid_update_is_not_a_partial_result(client: MagicMock) -> None:
    """Losing the connection part way through fails the update as a whole."""
    from open_fansync import NotConnected

    from custom_components.open_fansync.api import FanSyncNotConnected

    client.list_devices.return_value = listed_twice()

    def get(device_id: str) -> GetDeviceResponse:
        if device_id == SECOND:
            raise NotConnected("gone")
        return get_response()

    client.get_device.side_effect = get
    with pytest.raises(FanSyncNotConnected):
        await make_api().fetch_devices()


async def test_fetched_lists_are_copies(client: MagicMock) -> None:
    """Changing a fetched device's status or fields never touches the library's."""
    response = get_response()
    client.get_device.side_effect = lambda device_id: response
    device = (await make_api().fetch_devices())[DEVICE_ID]
    device.status["H00"] = 0
    device.fields.append("H99")
    assert response.data.status["H00"] == 1
    assert "H99" not in response.data.fields


async def test_reconnect_callbacks_are_passed_on(client: MagicMock) -> None:
    """Reconnects and reconnect errors reach the integration, errors translated."""
    api = make_api()
    reconnected: list[bool] = []
    errors: list[Exception] = []
    api.on_reconnect(lambda: reconnected.append(True))
    api.on_reconnect_error(errors.append)
    dropped: list[bool] = []
    api.on_disconnect(lambda: dropped.append(True))

    client.on_reconnect.call_args.args[0]()
    client.on_reconnect_error.call_args.args[0](AuthFailed("bad"))
    client.on_disconnect.call_args.args[0]()

    assert reconnected == [True]
    assert dropped == [True]
    assert isinstance(errors[0], FanSyncAuthError)
