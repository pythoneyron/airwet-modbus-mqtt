import json
from pathlib import Path
from typing import Any

import pytest

from airwet.config import ConfigError, MqttConfig, load_config, parse_config
from airwet.models import ZoneConfig

RTU = {"APP_MODE": "rtu"}


@pytest.fixture
def data() -> dict[str, Any]:
    return {
        "modbus": {
            "port": "/dev/ttyUSB1",
            "baudRate": 19200,
            "dataBits": 8,
            "parity": "even",
            "stopBits": 1,
            "timeout": 1250,
        },
        "mqtt": {"host": "local", "port": 1883, "topic": "plant/zones"},
        "poll_interval": 375,
        "zones": {
            "west": {
                "settings": {
                    "num": 7,
                    "name": "Запад",
                    "hum": {"ctrl": {"active": False, "set": 48}},
                    "devs": {
                        "first": {"addr": 6, "type": "s"},
                        "valve": {"addr": "ignored", "type": "v"},
                        "last": {"addr": 3, "type": "s"},
                    },
                    "temp": None,
                }
            }
        },
    }


def test_load_normalizes_settings_and_applies_overrides(
    data: dict[str, Any], tmp_path: Path
) -> None:
    path = tmp_path / "custom.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    config = load_config(
        env={**RTU, "CONFIG_PATH": str(path), "MQTT_HOST": "broker", "MQTT_PORT": "1884"}
    )
    assert config.zones == (ZoneConfig("west", 7, "Запад", False, 48, (6, 3)),)
    assert config.mqtt == MqttConfig(host="broker", port=1884, topic="plant/zones")
    assert (config.modbus.timeout_seconds, config.poll_interval_seconds) == (1.25, 0.375)
    assert config.modbus.parity == "E"
    assert config.hysteresis == 5


def test_duplicate_device_key_is_rejected(data: dict[str, Any], tmp_path: Path) -> None:
    path = tmp_path / "duplicate.json"
    path.write_text(json.dumps(data).replace('"last":', '"first":'), encoding="utf-8")
    with pytest.raises(ConfigError, match="duplicate key 'first'"):
        load_config(path, env=RTU)


def test_only_environment_can_select_source(data: dict[str, Any]) -> None:
    data["APP_MODE"] = "demo"
    with pytest.raises(ConfigError, match="APP_MODE"):
        parse_config(data, env={})
    data["hysteresis"] = 3
    config = parse_config(data, env=RTU)
    assert (config.mode, config.hysteresis) == ("rtu", 3)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hum", {}),
        ("hum", {"a": {"set": 35, "active": True}, "b": {"set": 45, "active": False}}),
        ("hum", {"a": {"set": 100, "active": True}}),
        ("hum", {"a": {"set": 40, "active": "false"}}),
        ("devs", {"valve": {"type": "v"}}),
        ("devs", {"bad": {"type": "s", "addr": 0}}),
        ("devs", {"bad": {"type": "s", "addr": 248}}),
    ],
)
def test_invalid_zone_points_to_field(data: dict[str, Any], field: str, value: object) -> None:
    data["zones"]["west"]["settings"][field] = value
    with pytest.raises(ConfigError, match=f"zones.west.settings.{field}"):
        parse_config(data, env=RTU)


def test_rtu_requires_eight_bits_and_unique_addresses(data: dict[str, Any]) -> None:
    data["modbus"]["dataBits"] = 7
    data["zones"]["east"] = data["zones"]["west"]
    with pytest.raises(ConfigError) as exc:
        parse_config(data, env=RTU)
    assert "modbus.dataBits" in str(exc.value)
    assert "duplicates Modbus address 6" in str(exc.value)


def test_invalid_runtime_values_are_reported_together(data: dict[str, Any]) -> None:
    data["mqtt"]["topic"] = "zones/+"
    data["poll_interval"] = 0
    data["hysteresis"] = -1
    with pytest.raises(ConfigError) as exc:
        parse_config(data, env={**RTU, "MQTT_HOST": "broker:1883", "MQTT_PORT": "bad"})
    for field in ("mqtt.topic", "poll_interval", "hysteresis", "MQTT_HOST", "MQTT_PORT"):
        assert field in str(exc.value)
