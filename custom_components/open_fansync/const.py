"""Constants for the Fanimation FanSync (unofficial) integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "open_fansync"

PLATFORMS: Final = [
    Platform.FAN,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Devices push their changes; this full read only catches anything missed.
# Changeable in the options.
UPDATE_INTERVAL: Final = timedelta(minutes=5)

# Reconnecting after a drop is handled by open_fansync (auto_reconnect):
# quick retries backing off to 30 s for 3 minutes, then once a minute.

# After a command, the new values are shown right away and the device's
# pushed change confirms them. If the device has not reported them in time,
# what it actually reports is shown instead, unless it acknowledged the command.
#
# With fast polling on, the device is also re-read every FAST_POLL_INTERVAL
# seconds, and the command must be confirmed within FAST_POLL_ATTEMPTS reads
# (about 3 seconds). With it off, nothing is read and the device has
# CONFIRM_TIMEOUT seconds to report.
FAST_POLL_INTERVAL: Final = 0.5
FAST_POLL_ATTEMPTS: Final = 6
CONFIRM_TIMEOUT: Final = 10.0

# Options
# Before normalization was set per fan: one switch for every fan. Still read
# until a fan's own Normalize speed switch is first changed.
CONF_NORMALIZE_SPEED: Final = "normalize_speed"
# Unique ids of the fans whose speeds are normalized.
CONF_NORMALIZED_FANS: Final = "normalized_fans"
# Check the cloud's TLS certificate. Turning this off keeps the integration
# working if Fanimation's certificate breaks; traffic is still encrypted.
CONF_VERIFY_SSL: Final = "verify_ssl"
DEFAULT_VERIFY_SSL: Final = True
# Device ids of fans that report a light but have no light kit fitted.
CONF_LIGHTLESS: Final = "lightless_devices"
CONF_FAST_POLL: Final = "fast_poll"
DEFAULT_FAST_POLL: Final = True
# Seconds between full reads; 0 turns them off and relies on pushes alone.
CONF_POLL_INTERVAL: Final = "poll_interval"
MAX_POLL_INTERVAL: Final = 3600
# Fan unique_id -> highest speed the fan actually reaches (its calibration).
CONF_FAN_MAX_SPEED: Final = "fan_max_speed"
