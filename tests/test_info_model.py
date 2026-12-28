"""Tests for turning the info-model into entity descriptions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.open_fansync.info_model import describe_device, find_family

from .conftest import INFO_MODEL

INFO_MODEL_LIVE = json.loads(
    (Path(__file__).parent / "fixtures" / "info_model_live.json").read_text()
)


def test_porch_fan_family() -> None:
    """The captured Porch fan gets a fan, a dimmable light and Home Shield."""
    spec = describe_device(INFO_MODEL, "OdynCustom-FDR1L2")
    assert spec.family == "FAN-FDR1L2"

    (fan,) = spec.fans
    assert (fan.power_key, fan.speed_key, fan.speed_range) == ("H00", "H02", (1, 100))
    assert fan.direction_key == "H06"
    assert (fan.mode_key, fan.modes) == ("H01", {0: "normal", 1: "fresh_air"})

    (light,) = spec.lights
    assert (light.power_key, light.brightness_key) == ("H0B", "H0C")
    assert light.color_temp_key is None

    assert [(s.key, s.translation_key) for s in spec.switches] == [("H0D", "home_shield")]


def test_light_only_controller_uses_same_keys_as_light() -> None:
    """On LIGHT-L2, H00/H02 are a light, not a fan."""
    spec = describe_device(INFO_MODEL, "Anything-L2")
    assert spec.family == "LIGHT-L2"
    assert spec.fans == []
    (light,) = spec.lights
    assert (light.power_key, light.brightness_key) == ("H00", "H02")


def test_color_temperature_light() -> None:
    """CCT models get a color temperature attached to the light it belongs to."""
    spec = describe_device(INFO_MODEL, "X-FDR1L3")
    (light,) = spec.lights
    assert light.color_temp_key == "H04"
    assert light.color_temps == [3000, 4000, 5000]


def test_unknown_model() -> None:
    """A model no family matches is reported as unknown."""
    assert find_family(INFO_MODEL, "Mystery-ZZZ9") is None
    assert describe_device(INFO_MODEL, "Mystery-ZZZ9") is None


@pytest.mark.parametrize("family", sorted(INFO_MODEL))
def test_every_family_parses(family: str) -> None:
    """Every family in the captured info-model yields at least one entity."""
    member = INFO_MODEL[family]["informationModel"]["familyMembers"][0]
    model_name = "Test" + member.replace(".*", "").rstrip("$")
    spec = describe_device(INFO_MODEL, model_name)
    assert spec is not None
    assert spec.fans or spec.lights
    if family.startswith("FAN"):
        assert len(spec.fans) == 1
    else:
        assert spec.fans == []


def test_multiple_components_make_multiple_entities() -> None:
    """A guessed device with two lights on different keys gets two lights."""
    info_model = {
        "FAN-TWO": {
            "informationModel": {
                "familyMembers": [".*-TWO$"],
                "components": {
                    "FAN_POWER_AND_SPEED": INFO_MODEL["FAN-FDR1L2"]["informationModel"][
                        "components"
                    ]["FAN_POWER_AND_SPEED"],
                    "FAN_LIGHT": {
                        "models": [
                            {"key": "H0C", "values": {"min": 1, "max": 100}},
                            {"key": "H0B", "values": [{"value": 0}, {"value": 1}]},
                        ]
                    },
                    "UP_LIGHT": {
                        "models": [
                            {"key": "H12", "values": {"min": 1, "max": 100}},
                            {"key": "H11", "values": [{"value": 0}, {"value": 1}]},
                        ]
                    },
                },
            }
        }
    }
    spec = describe_device(info_model, "X-TWO")
    assert [light.power_key for light in spec.lights] == ["H0B", "H11"]
    assert spec.lights[1].brightness_key == "H12"


@pytest.mark.parametrize("family", sorted(f for f in INFO_MODEL_LIVE if f.startswith(("FAN", "LIGHT"))))
def test_every_current_family_parses(family: str) -> None:
    """Every fan and light family in today's info-model yields entities."""
    member = INFO_MODEL_LIVE[family]["informationModel"]["familyMembers"][0]
    spec = describe_device(INFO_MODEL_LIVE, "Test" + member.replace(".*", "").rstrip("$"))
    assert spec is not None
    assert spec.fans or spec.lights


def test_dual_light_fan_gets_up_and_down_light() -> None:
    """LD5 receivers have a second light (FAN_LIGHT2) on H09/H0A."""
    spec = describe_device(INFO_MODEL_LIVE, "TorchAire64-FD6R1LD5")
    assert [(l.power_key, l.brightness_key) for l in spec.lights] == [
        ("H0B", "H0C"),
        ("H09", "H0A"),
    ]
    assert spec.lights[0].color_temp_key == "H04"


def test_non_fan_device_gets_no_entities() -> None:
    """The info-model also lists an air conditioner family; it is not a fan."""
    spec = describe_device(INFO_MODEL_LIVE, "type1-1")
    assert spec is not None
    assert spec.fans == [] and spec.lights == []
