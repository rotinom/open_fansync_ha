"""Turn the FanSync info-model into per-device entity descriptions.

The cloud's info-model (GET /api:1/info-model) lists device families. Each
family names the model numbers it covers (as regexes) and its components,
such as FAN_POWER_AND_SPEED or FAN_LIGHT, with the status keys each one
reads and writes. The same key means different things in different
families: on a light-only controller H00/H02 are light power and dimmer,
on a fan they are fan power and speed. So nothing here hardcodes keys.

Components are grouped by the power key they toggle: one fan or light per
distinct power key. Modifiers (direction, mode, color temperature) attach
to whichever entity's power key disables them. Only one fan and one light
per device have been observed; a device reporting more gets one entity
for each, which is a guess at how such devices would look.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re
from typing import Any

_LOGGER = logging.getLogger(__name__)

_ON_OFF = {0, 1}

# LIGHT_POWER and LIGHT_POWER_AND_DIMMER on light-only controllers; FAN_LIGHT,
# FAN_LIGHT2 (the up light on dual-light LD5 receivers) and so on, on fans.
_LIGHT_COMPONENT = re.compile(r"^LIGHT_POWER|_LIGHT\d*$")


@dataclass
class FanSpec:
    """One fan on a device."""

    power_key: str
    speed_key: str | None = None
    speed_range: tuple[int, int] = (1, 100)
    direction_key: str | None = None
    mode_key: str | None = None
    # Mode value -> preset name, e.g. {0: "normal", 1: "fresh_air"}
    modes: dict[int, str] = field(default_factory=dict)


@dataclass
class LightSpec:
    """One light on a device."""

    power_key: str
    brightness_key: str | None = None
    brightness_range: tuple[int, int] = (1, 100)
    color_temp_key: str | None = None
    # Supported color temperatures in kelvin, e.g. [3000, 4000, 5000]
    color_temps: list[int] = field(default_factory=list)


@dataclass
class SwitchSpec:
    """An on/off setting such as Home Shield."""

    key: str
    translation_key: str


@dataclass
class DeviceSpec:
    """Everything one device model can do."""

    family: str
    fans: list[FanSpec] = field(default_factory=list)
    lights: list[LightSpec] = field(default_factory=list)
    switches: list[SwitchSpec] = field(default_factory=list)
    # The fault register and what its codes mean; 0 means no fault.
    error_key: str | None = None
    error_texts: dict[int, str] = field(default_factory=dict)

    @property
    def power_keys(self) -> set[str]:
        """Return the keys that switch a fan or light on and off."""
        return {fan.power_key for fan in self.fans} | {
            light.power_key for light in self.lights
        }


def _text_suffix(text: str) -> str:
    """Turn 'INFORMATION_MODEL.NATURAL' into 'natural'."""
    return text.rsplit(".", 1)[-1].lower()


# The info-model names some fan modes differently from the FanSync app and
# Fanimation's marketing; presets use the names people know.
_MODE_NAMES = {"natural": "fresh_air"}


def _mode_name(text: str) -> str:
    """Turn 'INFORMATION_MODEL.NATURAL' into the preset 'fresh_air'."""
    name = _text_suffix(text)
    return _MODE_NAMES.get(name, name)


def _split_models(
    component: dict[str, Any],
) -> tuple[str | None, tuple[str, tuple[int, int]] | None, tuple[str, list[dict]] | None]:
    """Return the component's (toggle key, range model, choice model)."""
    toggle = None
    ranged = None
    choice = None
    for model in component.get("models", []):
        key = model.get("key")
        values = model.get("values")
        if not key:
            continue
        if isinstance(values, dict) and "min" in values and "max" in values:
            ranged = (key, (int(values["min"]), int(values["max"])))
        elif isinstance(values, list):
            if {v.get("value") for v in values} == _ON_OFF:
                toggle = key
            else:
                choice = (key, values)
    return toggle, ranged, choice


def _disabled_by(component: dict[str, Any]) -> set[str]:
    """Keys whose value 0 disables this component (its parent's power key)."""
    keys: set[str] = set()
    for model in component.get("models", []):
        for disable in model.get("disable", []):
            for condition in disable.get("conditions", []):
                if condition.get("op") == "eq" and condition.get("target") == 0:
                    keys.add(condition["key"])
    return keys


def find_family(info_model: dict[str, Any], model_name: str) -> str | None:
    """Return the family whose member regexes match a device model number."""
    for family, entry in info_model.items():
        members = entry.get("informationModel", {}).get("familyMembers", [])
        if any(re.match(pattern, model_name) for pattern in members):
            return family
    return None


def describe_device(info_model: dict[str, Any], model_name: str) -> DeviceSpec | None:
    """Build the entity descriptions for a device model, or None if unknown."""
    family = find_family(info_model, model_name)
    if family is None:
        return None
    components: dict[str, dict] = info_model[family]["informationModel"]["components"]
    spec = DeviceSpec(family=family)
    fans: dict[str, FanSpec] = {}
    lights: dict[str, LightSpec] = {}
    modifiers: list[tuple[str, dict]] = []

    for name, component in components.items():
        toggle, ranged, choice = _split_models(component)
        if "TIMER" in name or "LEARN_LOAD" in name:
            continue
        if "HOME_SHIELD" in name and toggle:
            spec.switches.append(SwitchSpec(key=toggle, translation_key="home_shield"))
        elif name.startswith("FAN_POWER") and toggle:
            fan = fans.setdefault(toggle, FanSpec(power_key=toggle))
            if ranged:
                fan.speed_key, fan.speed_range = ranged
        elif _LIGHT_COMPONENT.search(name) and toggle:
            light = lights.setdefault(toggle, LightSpec(power_key=toggle))
            if ranged:
                light.brightness_key, light.brightness_range = ranged
        elif choice or toggle:
            modifiers.append((name, component))
        else:
            _LOGGER.debug("Ignoring component %s of %s", name, family)

    for name, component in modifiers:
        toggle, _, choice = _split_models(component)
        parents = _disabled_by(component)
        if name.endswith("DIRECTION") and toggle:
            for fan in fans.values():
                if fan.power_key in parents or len(fans) == 1:
                    fan.direction_key = toggle
                    break
        elif name.endswith("_MODE") and choice:
            key, values = choice
            for fan in fans.values():
                if fan.power_key in parents or len(fans) == 1:
                    fan.mode_key = key
                    fan.modes = {
                        int(v["value"]): _mode_name(v["text"]) for v in values
                    }
                    break
        elif name.endswith("_MODE") and toggle:
            # Two-value modes look like toggles; treat 0/1 as normal/fresh air.
            for fan in fans.values():
                if fan.power_key in parents or len(fans) == 1:
                    fan.mode_key = toggle
                    fan.modes = {
                        int(v["value"]): _mode_name(v["text"])
                        for v in component["models"][0]["values"]
                    }
                    break
        elif name.endswith("_CCT") and choice:
            key, values = choice
            for light in lights.values():
                if light.power_key in parents or len(lights) == 1:
                    light.color_temp_key = key
                    light.color_temps = sorted(int(v["value"]) for v in values)
                    break
        else:
            _LOGGER.debug("Ignoring component %s of %s", name, family)

    spec.fans = list(fans.values())
    spec.lights = list(lights.values())
    for error_field in info_model[family]["informationModel"].get("errorFields", []):
        if error_field.get("key"):
            spec.error_key = error_field["key"]
            spec.error_texts = {
                int(v["value"]): v["text"] for v in error_field.get("values", [])
            }
            break
    return spec
