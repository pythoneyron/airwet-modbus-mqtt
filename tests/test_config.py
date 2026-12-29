from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path
from threading import TIMEOUT_MAX
from typing import cast
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from airwet.config import (
    ConfigError,
    MqttConfig,
    load_config,
    parse_config,
)
from airwet.models import ZoneConfig

_ZONE = "zones.bedroom-2.settings"


def _messages(error: ConfigError) -> list[str]:
    return [line.removeprefix("- ") for line in str(error).splitlines() if line.startswith("- ")]


def test_load_config_normalizes_models(config_file: Path) -> None:
    config = load_config(config_file, env={"APP_MODE": "demo"})
    modbus = config.modbus
    assert (modbus.port, modbus.baudrate, modbus.bytesize) == ("/dev/ttyUSB0", 19200, 8)
    assert (modbus.parity, modbus.stopbits, modbus.timeout_seconds) == ("N", 1, 0.5)
    assert config.mqtt == MqttConfig(host="localhost", port=1883, topic="airwet/zones")
    assert config.zones == (
        ZoneConfig("north", 1, "Зона 1", False, 35, (2,)),
        ZoneConfig("bedroom-2", 2, "Детская и Спальня", True, 40, (6, 5)),
    )
    assert (config.poll_interval_seconds, config.hysteresis, config.mode) == (1.0, 5, "demo")


def test_configuration_is_immutable(raw_config: dict[str, object]) -> None:
    config = parse_config(raw_config)
    for model, field, value, error in (
        (config, "hysteresis", 1, ValidationError),
        (config.modbus, "port", "/dev/ttyUSB1", ValidationError),
        (config.mqtt, "port", 1884, ValidationError),
        (config.zones[0], "target", 45, FrozenInstanceError),
    ):
        with pytest.raises(error):
            setattr(model, field, value)
    assert isinstance(config.zones, tuple)
    assert all(isinstance(zone.sensor_addresses, tuple) for zone in config.zones)


@pytest.mark.parametrize(
    ("bytesize", "parity", "expected"), [(5, "even", "E"), (6, "odd", "O"), (7, "none", "N")]
)
def test_modbus_normalization(
    raw_config: dict[str, object], bytesize: int, parity: str, expected: str
) -> None:
    modbus = cast(dict[str, object], raw_config["modbus"])
    modbus.update(dataBits=bytesize, parity=parity, stopBits=2, timeout=1000)
    config = parse_config(raw_config).modbus
    assert (config.port, config.baudrate, config.bytesize) == ("/dev/ttyUSB0", 19200, bytesize)
    assert (config.parity, config.stopbits, config.timeout_seconds) == (expected, 2, 1.0)


@pytest.mark.parametrize("bytesize", [5, 6, 7])
def test_rtu_requires_eight_data_bits(raw_config: dict[str, object], bytesize: int) -> None:
    cast(dict[str, object], raw_config["modbus"])["dataBits"] = bytesize
    with pytest.raises(ConfigError, match="modbus.dataBits must be 8 in RTU mode"):
        parse_config(raw_config, env={"APP_MODE": "rtu"})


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
        ("modbus", {1: "invalid key"}),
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
    with pytest.raises(ConfigError, match="valid dictionary"):
        parse_config([])


def test_missing_required_fields(
    raw_config: dict[str, object], zone_settings: dict[str, object]
) -> None:
    del zone_settings["name"]
    del raw_config["modbus"]
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
        "modbus Field required",
        f"{_ZONE}.name Field required",
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", " "),
        ("port", "/dev/ttyUSB0\x00"),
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
        ("port", 1883.0),
        ("port", True),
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


@pytest.mark.parametrize("source", ["json", "env"])
@pytest.mark.parametrize(
    "host",
    [
        "",
        "mqtt..local",
        ".mqtt",
        "a" * 64,
        "a." * 127 + "a",
        "\ud800",
        "mqtt\x00.local",
        "mqtt local",
        "mqtt\t.local",
        "mqtt\u00a0.local",
        "mqtt.local ",
        "http://mqtt.local",
        "mqtt.local:1883",
    ],
)
def test_invalid_mqtt_host(raw_config: dict[str, object], source: str, host: str) -> None:
    env = {}
    if source == "env":
        env["MQTT_HOST"] = host
    else:
        cast(dict[str, object], raw_config["mqtt"])["host"] = host
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config, env=env)
    messages = _messages(exc.value)
    field = "MQTT_HOST" if source == "env" else "mqtt.host"
    assert len(messages) == 1
    assert messages[0].startswith(f"{field} ")


@pytest.mark.parametrize("source", ["json", "env"])
@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "mosquitto",
        "mqtt_broker",
        "mqtt-broker",
        "127.0.0.1",
        "::1",
        "2001:db8::1",
        "mqtt.example.com",
        "mqtt.example.com.",
        "münchen.example",
        "a" * 63,
    ],
)
def test_valid_mqtt_host(raw_config: dict[str, object], source: str, host: str) -> None:
    env = {}
    if source == "env":
        env["MQTT_HOST"] = host
    else:
        cast(dict[str, object], raw_config["mqtt"])["host"] = host
    with patch("socket.getaddrinfo", side_effect=AssertionError("DNS during validation")):
        assert parse_config(raw_config, env=env).mqtt.host == host


def test_full_topic_length(raw_config: dict[str, object]) -> None:
    mqtt = cast(dict[str, object], raw_config["mqtt"])
    mqtt["topic"] = "я" * 32767
    mqtt["port"] = 0
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == ["mqtt.port Input should be greater than or equal to 1"]
    mqtt["port"] = 1883
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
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
        ("name", "\ud800"),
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
    [(6, "zones.bedroom-2"), (2, "zones.north")],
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
        f"zones.bedroom-2 duplicates Modbus address {address} at {conflict}"
    ]


def test_collects_business_errors(
    raw_config: dict[str, object], zone_settings: dict[str, object]
) -> None:
    cast(dict[str, object], raw_config["mqtt"])["topic"] = "a" * 65535
    zone_settings["devs"] = {
        "sensor-a": {"type": "s", "addr": 6},
        "sensor-b": {"type": "s", "addr": 2},
        "sensor-c": {"type": "s", "addr": 6},
    }
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    assert _messages(exc.value) == [
        "zones.north full MQTT topic exceeds 65535 UTF-8 bytes",
        "zones.bedroom-2 full MQTT topic exceeds 65535 UTF-8 bytes",
        "zones.bedroom-2 duplicates Modbus address 2 at zones.north",
        "zones.bedroom-2 duplicates Modbus address 6 at zones.bedroom-2",
    ]


def test_environment_precedence(raw_config: dict[str, object]) -> None:
    raw_config["mqtt"] = {"host": "", "port": "invalid", "topic": "airwet/zones"}
    config = parse_config(
        raw_config, env={"MQTT_HOST": "broker", "MQTT_PORT": "1884", "APP_MODE": "rtu"}
    )
    assert config.mqtt == MqttConfig(host="broker", port=1884, topic="airwet/zones")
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
        ("MQTT_HOST", " ", "must be a non-empty string"),
        ("MQTT_PORT", "abc", "Input should be a valid integer"),
        ("MQTT_PORT", "65536", "Input should be less than or equal to 65535"),
        ("MQTT_PORT", "", "Input should be a valid integer"),
        ("APP_MODE", "invalid", "Input should be 'demo' or 'rtu'"),
        ("APP_MODE", "", "Input should be 'demo' or 'rtu'"),
    ],
)
def test_invalid_environment(
    raw_config: dict[str, object], name: str, value: str, description: str
) -> None:
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config, env={name: value})
    assert _messages(exc.value) == [f"{name} {description}"]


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
        "modbus.parity Input should be 'none', 'even' or 'odd'",
        "mqtt.port Input should be less than or equal to 65535",
        "poll_interval Input should be greater than 0",
        "zones.north.settings.devs.sensor-north.addr Input should be less than or equal to 247",
        f"{_ZONE}.hum.custom-humidity.active Input should be a valid boolean",
        f"{_ZONE}.hum.custom-humidity.set Input should be less than or equal to 99",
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
        f"{_ZONE}.num Input should be greater than 0",
        f"{_ZONE}.name must be a non-empty string",
        f"{_ZONE}.hum Input should be a valid dictionary",
        f"{_ZONE}.devs.bad-type.type Field required",
        f"{_ZONE}.devs.bad-address.addr Input should be greater than or equal to 1",
    ]


@pytest.mark.parametrize("parent", [{}, {"settings": None}, []])
def test_invalid_zone_parent_has_one_error(raw_config: dict[str, object], parent: object) -> None:
    raw_config["zones"] = {"broken": parent}
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    path = "zones.broken" if isinstance(parent, list) else "zones.broken.settings"
    messages = _messages(exc.value)
    assert len(messages) == 1
    assert messages[0].startswith(f"{path} ")
    assert "Field required" in messages[0] or "valid dictionary" in messages[0]


@pytest.mark.parametrize("milliseconds", [int(TIMEOUT_MAX * 1000) + 1, 10**17, 10**400])
def test_excessive_intervals(raw_config: dict[str, object], milliseconds: int) -> None:
    raw_config["poll_interval"] = milliseconds
    cast(dict[str, object], raw_config["modbus"])["timeout"] = milliseconds
    with pytest.raises(ConfigError) as exc:
        parse_config(raw_config)
    maximum = int(TIMEOUT_MAX * 1000)
    assert _messages(exc.value) == [
        f"modbus.timeout Input should be less than or equal to {maximum}",
        f"poll_interval Input should be less than or equal to {maximum}",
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
    example = config_file.with_name("input.example.json")
    example.write_text(config_file.read_text().replace('"localhost"', '"mosquitto"'))
    assert load_config(env={}).mode == "demo"
    assert load_config(env={"CONFIG_FILE": "./input.example.json"}).mode == "demo"
    assert load_config(env={"CONFIG_PATH": str(config_file), "APP_MODE": "rtu"}).mode == "rtu"
    with pytest.raises(ConfigError, match="CONFIG_PATH"):
        load_config(env={"CONFIG_PATH": ""})


@pytest.mark.parametrize("mode", ["demo", "rtu"])
def test_custom_config_requires_explicit_mode(config_file: Path, mode: str) -> None:
    config_file.write_text(config_file.read_text().replace('"localhost"', '"mosquitto"'))
    with pytest.raises(ConfigError, match="Set APP_MODE"):
        load_config(config_file, env={})
    assert load_config(config_file, env={"APP_MODE": mode}).mode == mode


@pytest.mark.parametrize(
    "env",
    [{"CONFIG_FILE": "./input.json"}, {"MQTT_HOST": "broker"}, {"MQTT_PORT": "1884"}],
)
def test_example_with_custom_source_or_broker_requires_mode(
    config_file: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    monkeypatch.chdir(config_file.parent)
    example = Path("input.example.json")
    example.write_text(config_file.read_text().replace('"localhost"', '"mosquitto"'))
    with pytest.raises(ConfigError, match="Set APP_MODE"):
        load_config(env=env)
    assert load_config(env={**env, "APP_MODE": "demo"}).mode == "demo"


def test_example_with_changed_broker_requires_mode(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(config_file.parent)
    Path("input.example.json").write_bytes(config_file.read_bytes())
    with pytest.raises(ConfigError, match="Set APP_MODE"):
        load_config(env={})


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
