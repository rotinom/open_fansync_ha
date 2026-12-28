"""Diagnostics for Fanimation FanSync (unofficial).

Downloads get pasted into public issues. Credentials, the account email and
MAC addresses are redacted, and every FanSync device id is swapped for a
letter ("device A") wherever it appears, so one fan still reads as one fan.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import re
from string import ascii_uppercase
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .coordinator import FanSyncConfigEntry

TO_REDACT = {CONF_EMAIL, CONF_PASSWORD, "mac_address", "title", "unique_id"}


def _letter(index: int) -> str:
    """Return A, B, ... Z, AA, AB, ... for 0, 1, ..."""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = ascii_uppercase[rest] + letters
    return letters


def _hide_device_ids(report: dict[str, Any], device_ids: list[str]) -> dict[str, Any]:
    """Return report with each device id replaced, in keys and values alike."""
    if not device_ids:
        return report
    names = {device_id: f"device {_letter(i)}" for i, device_id in enumerate(device_ids)}
    # Longest first, so an id that contains another is replaced whole.
    pattern = re.compile(
        "|".join(re.escape(d) for d in sorted(names, key=len, reverse=True))
    )
    text = pattern.sub(lambda match: names[match.group(0)], json.dumps(report))
    return json.loads(text)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: FanSyncConfigEntry
) -> dict[str, Any]:
    """Return what is needed to debug the integration, without personal data."""
    coordinator = entry.runtime_data

    devices = {}
    for device_id, device in coordinator.reported.items():
        spec = coordinator.specs.get(device_id)
        shown = coordinator.data.get(device_id)
        devices[device_id] = {
            "model": device.model,
            "brand": device.brand,
            "firmware_version": device.firmware_version,
            "fields": device.fields,
            "reported_status": device.status,
            "shown_status": shown.status if shown else None,
            "hide_light": device.hide_light,
            "hide_direction": device.hide_direction,
            "light_hidden": coordinator.light_hidden(device_id),
            "family": spec.family if spec else None,
            "spec": asdict(spec) if spec else None,
        }

    report = {
        "entry": async_redact_data(
            {"title": entry.title, "data": dict(entry.data), "options": dict(entry.options)},
            TO_REDACT,
        ),
        "connected": coordinator.api.connected,
        "update_ok": coordinator.last_update_success,
        "pending_commands": coordinator.pending_commands(),
        "devices": devices,
    }
    return _hide_device_ids(report, sorted(coordinator.reported))
