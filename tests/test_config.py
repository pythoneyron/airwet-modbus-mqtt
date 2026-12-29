from copy import deepcopy
from pathlib import Path
from threading import TIMEOUT_MAX
from typing import cast
from unittest.mock import patch

import pytest

from airwet.config import (
    AppConfig,
    ConfigError,
    ModbusConfig,
    MqttConfig,
    ZoneConfig,
    load_config,
    parse_config,
)

_ZONE = "zones.bedroom-2.settings"


def _messages(error: ConfigError) -> list[str]:
    return [line.removeprefix("- ") for line in str(error).splitlines() if line.startswith("- ")]


def test_load_config_normalizes_models(config_file: Path) -> None:
    assert load_config(config_file, env={}) == AppConfig(
        modbus=ModbusConfig("/dev/ttyUSB0", 19200, 8, "N", 1, 0.5),
        mqtt=MqttConfig("localhost", 1883, "airwet/zones"),
        zones=(
            ZoneConfig("north", 1, "Зона 1", False, 35, (2,)),
            ZoneConfig("bedroom-2", 2, "Детская и Спальня", True, 40, (6, 5)),
        ),
        poll_interval_seconds=1.0,
        hysteresis=5,
        mode="demo",
    )


@pytest.mark.parametrize(
    ("bytesize", "parity", "expected"), [(5, "even", "E"), (6, "odd", "O"), (7, "none", "N")]
)
def test_modbus_normalization(
    raw_config: dict[str, object], bytesize: int, parity: str, expected: str
) -> None:
    modbus = cast(dict[str, object], raw_config["modbus"])
    modbus.update(dataBits=bytesize, parity=parity, stopBits=2, timeout=1000)
    assert parse_config(raw_config).modbus == ModbusConfig(
        "/dev/ttyUSB0", 19200, bytesize, expected, 2, 1.0
    )


def test_hysteresis(raw_config: dict[str, object]) -> None:
    del raw_config["hysteresis"]
    assert parse_config(raw_config).hysteresis == 5
    raw_config["hysteresis"] = 0
    assert parse_config(raw_config).hysteresis == 0


def test_parse_config_does_not_mutate_input(raw_config: dict[str, object]) -> None:
    original = deepcopy(raw_config)
    config = parse_config(raw_config, env={"MQTT_PORT": "1884"})
    assert config.mqtt.port == 1884
    assert raw_config == original


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("modbus", []),
        ("mqtt", None),
        ("poll_interval", 0),
        ("hysteresis", -1),
        ("hysteresis", False),
        ("zones", {}),
    ],
)
def test_invalid_general_config(raw_config: dict[str, object], field: str, value: object) -> None:
    raw_config[field] = value
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value)[0].startswith(f"{field} ")


def test_invalid_root() -> None:
    with pytest.raises(ConfigError, match="JSON object"):
        parse_config([])


def test_missing_required_fields(
    raw_config: dict[str, object], zone_settings: dict[str, object]
) -> None:
    del zone_settings["name"]
    del raw_config["modbus"]
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
        "modbus must be a JSON object with string keys",
        f"{_ZONE}.name must be a non-empty string",
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", " "),
        ("baudRate", 0),
        ("baudRate", True),
        ("baudRate", "19200"),
        ("dataBits", 4),
        ("dataBits", 9),
        ("parity", "mark"),
        ("stopBits", 1.5),
        ("stopBits", 3),
        ("timeout", -1),
    ],
)
def test_invalid_modbus(raw_config: dict[str, object], field: str, value: object) -> None:
    modbus = cast(dict[str, object], raw_config["modbus"])
    modbus[field] = value
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value)[0].startswith(f"modbus.{field} ")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host", " "),
        ("port", 0),
        ("port", 65536),
        ("port", "1883"),
        ("topic", ""),
        ("topic", "airwet/+"),
        ("topic", "airwet/#"),
        ("topic", "airwet/\x00"),
        ("topic", "\ud800"),
        pytest.param("topic", "a" * 65536, id="oversized-topic"),
    ],
)
def test_invalid_mqtt(raw_config: dict[str, object], field: str, value: object) -> None:
    mqtt = cast(dict[str, object], raw_config["mqtt"])
    mqtt[field] = value
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value)[0].startswith(f"mqtt.{field} ")


def test_full_topic_length(raw_config: dict[str, object]) -> None:
    mqtt = cast(dict[str, object], raw_config["mqtt"])
    mqtt["topic"] = "a" * 65535
    mqtt["port"] = 0
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
        "mqtt.port must be an integer between 1 and 65535",
        "zones.north full MQTT topic exceeds 65535 UTF-8 bytes",
        "zones.bedroom-2 full MQTT topic exceeds 65535 UTF-8 bytes",
    ]


@pytest.mark.parametrize("zone_id", ["", "a/b", "a+#", "\ud800"])
def test_invalid_zone_id(
    raw_config: dict[str, object], zone_settings: dict[str, object], zone_id: str
) -> None:
    raw_config["zones"] = {zone_id: {"settings": zone_settings}}
    with pytest.raises(ConfigError, match=r"- zones\."):
        parse_config(raw_config)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("num", 0),
        ("name", " "),
        ("hum", {}),
        ("hum", {"one": {}, "two": {}}),
        ("devs", {}),
        ("devs", {"valve": {"type": "v"}}),
        ("devs", []),
    ],
)
def test_invalid_zone_settings(
    raw_config: dict[str, object], zone_settings: dict[str, object], field: str, value: object
) -> None:
    zone_settings[field] = value
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value)[0].startswith(f"{_ZONE}.{field} ")


@pytest.mark.parametrize(
    ("setting", "field"),
    [
        ({"set": 40}, "active"),
        ({"active": 1, "set": 40}, "active"),
        ({"active": "true", "set": 40}, "active"),
        ({"active": True, "set": 0}, "set"),
        ({"active": True, "set": 100}, "set"),
    ],
)
def test_invalid_humidity(
    raw_config: dict[str, object],
    zone_settings: dict[str, object],
    setting: dict[str, object],
    field: str,
) -> None:
    zone_settings["hum"] = {"custom-humidity": setting}
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value)[0].startswith(f"{_ZONE}.hum.custom-humidity.{field} ")


@pytest.mark.parametrize("address", [None, 0, 248, True, "6"])
def test_invalid_sensor_address(
    raw_config: dict[str, object], zone_settings: dict[str, object], address: object
) -> None:
    zone_settings["devs"] = {"sensor": {"type": "s", "addr": address}}
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value)[0].startswith(f"{_ZONE}.devs.sensor.addr ")


@pytest.mark.parametrize(
    ("address", "conflict"),
    [(6, f"{_ZONE}.devs.sensor-a.addr"), (2, "zones.north.settings.devs.sensor-north.addr")],
)
def test_duplicate_addresses(
    raw_config: dict[str, object], zone_settings: dict[str, object], address: int, conflict: str
) -> None:
    zone_settings["devs"] = {
        "sensor-a": {"type": "s", "addr": 6},
        "sensor-b": {"type": "s", "addr": address},
    }
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
        f"{_ZONE}.devs.sensor-b.addr duplicates Modbus address {address} at {conflict}"
    ]


def test_environment_precedence(raw_config: dict[str, object]) -> None:
    raw_config["mqtt"] = {"host": "", "port": "invalid", "topic": "airwet/zones"}
    config = parse_config(
        raw_config, env={"MQTT_HOST": "broker", "MQTT_PORT": "1884", "APP_MODE": "rtu"}
    )
    assert config.mqtt == MqttConfig("broker", 1884, "airwet/zones")
    assert config.mode == "rtu"


@pytest.mark.parametrize(
    ("json_mode", "env", "expected"),
    [
        ("rtu", {}, "demo"),
        ("invalid", {}, "demo"),
        (None, {}, "demo"),
        ("demo", {"APP_MODE": "rtu"}, "rtu"),
        ("rtu", {"APP_MODE": "demo"}, "demo"),
    ],
)
def test_mode_from_environment(
    raw_config: dict[str, object], json_mode: object, env: dict[str, str], expected: str
) -> None:
    raw_config["mode"] = json_mode
    assert parse_config(raw_config, env=env).mode == expected


@pytest.mark.parametrize(
    ("name", "value", "description"),
    [
        ("MQTT_HOST", " ", "a non-empty string"),
        ("MQTT_PORT", "abc", "an integer between 1 and 65535"),
        ("MQTT_PORT", "65536", "an integer between 1 and 65535"),
        ("MQTT_PORT", "", "an integer between 1 and 65535"),
        ("APP_MODE", "invalid", "demo or rtu"),
        ("APP_MODE", "", "demo or rtu"),
    ],
)
def test_invalid_environment(
    raw_config: dict[str, object], name: str, value: str, description: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config, env={name: value})
    assert _messages(exc.value) == [f"{name} must be {description}"]


def test_collects_independent_errors(
    raw_config: dict[str, object], zone_settings: dict[str, object]
) -> None:
    cast(dict[str, object], raw_config["modbus"])["parity"] = "mark"
    cast(dict[str, object], raw_config["mqtt"])["port"] = 65536
    raw_config["poll_interval"] = 0
    zones = cast(dict[str, dict[str, dict[str, object]]], raw_config["zones"])
    zones["north"]["settings"]["devs"] = {"sensor-north": {"type": "s", "addr": 248}}
    zone_settings["hum"] = {"custom-humidity": {"active": 1, "set": 100}}
    original = deepcopy(raw_config)
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert str(exc.value).startswith("Configuration validation failed. Found 6 errors:\n\n")
    assert _messages(exc.value) == [
        "modbus.parity must be none, even or odd",
        "mqtt.port must be an integer between 1 and 65535",
        "poll_interval must be a positive integer",
        "zones.north.settings.devs.sensor-north.addr must be an integer between 1 and 247",
        f"{_ZONE}.hum.custom-humidity.active must be a boolean",
        f"{_ZONE}.hum.custom-humidity.set must be an integer between 1 and 99",
    ]
    assert raw_config == original


def test_collects_zone_errors_without_cascading(
    raw_config: dict[str, object], zone_settings: dict[str, object]
) -> None:
    zone_settings.update(
        num=0,
        name="",
        hum=None,
        devs={
            "bad-type": {},
            "bad-address": {"type": "s", "addr": 0},
            "duplicate": {"type": "s", "addr": 2},
        },
    )
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
        f"{_ZONE}.num must be a positive integer",
        f"{_ZONE}.name must be a non-empty string",
        f"{_ZONE}.hum must be a JSON object with string keys",
        f"{_ZONE}.devs.bad-type.type must be a non-empty string",
        f"{_ZONE}.devs.bad-address.addr must be an integer between 1 and 247",
        f"{_ZONE}.devs.duplicate.addr duplicates Modbus address 2 "
        "at zones.north.settings.devs.sensor-north.addr",
    ]


@pytest.mark.parametrize("parent", [{}, {"settings": None}, []])
def test_invalid_zone_parent_has_one_error(raw_config: dict[str, object], parent: object) -> None:
    raw_config["zones"] = {"broken": parent}
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    path = "zones.broken" if isinstance(parent, list) else "zones.broken.settings"
    assert _messages(exc.value) == [f"{path} must be a JSON object with string keys"]


@pytest.mark.parametrize("milliseconds", [int(TIMEOUT_MAX * 1000) + 1, 10**17, 10**400])
def test_excessive_intervals(raw_config: dict[str, object], milliseconds: int) -> None:
    raw_config["poll_interval"] = milliseconds
    cast(dict[str, object], raw_config["modbus"])["timeout"] = milliseconds
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    maximum = int(TIMEOUT_MAX * 1000)
    assert _messages(exc.value) == [
        f"modbus.timeout must not exceed {maximum} milliseconds",
        f"poll_interval must not exceed {maximum} milliseconds",
    ]


def test_maximum_intervals(raw_config: dict[str, object]) -> None:
    raw_config["poll_interval"] = maximum = int(TIMEOUT_MAX * 1000)
    cast(dict[str, object], raw_config["modbus"])["timeout"] = maximum
    config = parse_config(raw_config)
    assert config.poll_interval_seconds == maximum / 1000 <= TIMEOUT_MAX
    assert config.modbus.timeout_seconds == maximum / 1000 <= TIMEOUT_MAX


def test_config_path(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(config_file.parent)
    monkeypatch.setenv("CONFIG_PATH", "missing.json")
    config_file.with_name("input.example.json").write_bytes(config_file.read_bytes())
    assert load_config(env={}).mode == "demo"
    assert load_config(env={"CONFIG_PATH": str(config_file), "APP_MODE": "rtu"}).mode == "rtu"
    with pytest.raises(ConfigError, match="CONFIG_PATH"):
        load_config(env={"CONFIG_PATH": ""})


@pytest.mark.parametrize(
    ("content", "message"),
    [(None, "cannot read configuration file"), (b'{"zones":', "invalid JSON"), (b"\xff", "UTF-8")],
)
def test_file_errors(tmp_path: Path, content: bytes | None, message: str) -> None:
    path = tmp_path / "config.json"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ConfigError, match=message) as exc:
        load_config(path, env={})
    assert str(path) in str(exc.value)


def test_permission_error(config_file: Path) -> None:
    with (
        patch.object(Path, "read_text", side_effect=PermissionError("access denied")),
        pytest.raises(ConfigError, match="access denied"),
    ):
        load_config(config_file, env={})
