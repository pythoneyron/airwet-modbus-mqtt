import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import TIMEOUT_MAX
from typing import Literal, NoReturn, cast

_PARITY_CODES = {"none": "N", "even": "E", "odd": "O"}


class ConfigError(Exception):
    """Configuration could not be loaded or validated."""


@dataclass(frozen=True, slots=True)
class ModbusConfig:
    port: str
    baudrate: int
    bytesize: int
    parity: str
    stopbits: int
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class MqttConfig:
    host: str
    port: int
    topic: str


@dataclass(frozen=True, slots=True)
class ZoneConfig:
    id: str
    num: int
    name: str
    enabled: bool
    target: int
    sensor_addresses: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class AppConfig:
    modbus: ModbusConfig
    mqtt: MqttConfig
    zones: tuple[ZoneConfig, ...]
    poll_interval_seconds: float
    hysteresis: int
    mode: Literal["demo", "rtu"]


def _object(value: object, path: str, errors: list[str]) -> dict[str, object] | None:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        errors.append(f"{path} must be a JSON object with string keys")
        return None
    return cast(dict[str, object], value)


def _string(value: object, path: str, errors: list[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{path} must be a non-empty string")
        return None
    return value


def _integer(
    value: object, path: str, errors: list[str], minimum: int = 1, maximum: int | None = None
) -> int | None:
    if type(value) is int and value >= minimum and (maximum is None or value <= maximum):
        return value
    if maximum is not None:
        errors.append(f"{path} must be an integer between {minimum} and {maximum}")
    else:
        description = "a positive integer" if minimum == 1 else "a non-negative integer"
        errors.append(f"{path} must be {description}")
    return None


def _seconds(value: object, path: str, errors: list[str]) -> float | None:
    # Event.wait() and POSIX PySerial's select() must fit Python's timeout range.
    milliseconds = _integer(value, path, errors)
    if milliseconds is None:
        return None
    maximum = int(TIMEOUT_MAX * 1000)
    if milliseconds > maximum:
        errors.append(f"{path} must not exceed {maximum} milliseconds")
        return None
    return milliseconds / 1000


def _topic(value: object, path: str, errors: list[str], *, segment: bool = False) -> str | None:
    topic = _string(value, path, errors)
    if topic is None:
        return None
    if any(char in topic for char in ("+", "#", "\x00")):
        errors.append(f"{path} must not contain MQTT wildcards or NUL")
        return None
    if segment and "/" in topic:
        errors.append(f"{path} must be a single MQTT topic segment")
        return None
    try:
        size = len(topic.encode())
    except UnicodeEncodeError:
        errors.append(f"{path} must be valid UTF-8")
        return None
    if size > 65535:
        errors.append(f"{path} exceeds the MQTT topic limit of 65535 UTF-8 bytes")
        return None
    return topic


def _parse_modbus(value: object, errors: list[str]) -> ModbusConfig | None:
    data = _object(value, "modbus", errors)
    if data is None:
        return None
    port = _string(data.get("port"), "modbus.port", errors)
    baudrate = _integer(data.get("baudRate"), "modbus.baudRate", errors)
    bytesize = _integer(data.get("dataBits"), "modbus.dataBits", errors, 5, 8)
    parity = _string(data.get("parity"), "modbus.parity", errors)
    if parity is not None and parity not in _PARITY_CODES:
        errors.append("modbus.parity must be none, even or odd")
        parity = None
    stopbits = _integer(data.get("stopBits"), "modbus.stopBits", errors, 1, 2)
    timeout = _seconds(data.get("timeout"), "modbus.timeout", errors)
    if (
        port is None
        or baudrate is None
        or bytesize is None
        or parity is None
        or stopbits is None
        or timeout is None
    ):
        return None
    return ModbusConfig(
        port=port,
        baudrate=baudrate,
        bytesize=bytesize,
        parity=_PARITY_CODES[parity],
        stopbits=stopbits,
        timeout_seconds=timeout,
    )


def _parse_mqtt(
    value: object, env: Mapping[str, str], errors: list[str]
) -> tuple[MqttConfig | None, str | None]:
    # A valid base topic is needed for zone validation even if host or port fails.
    data = _object(value, "mqtt", errors)
    if data is None:
        return None, None
    host_path = "MQTT_HOST" if "MQTT_HOST" in env else "mqtt.host"
    host = _string(env.get("MQTT_HOST", data.get("host")), host_path, errors)
    if "MQTT_PORT" in env:
        port_path = "MQTT_PORT"
        try:
            port_value: object = int(env["MQTT_PORT"], 10)
        except ValueError:
            port_value = env["MQTT_PORT"]
    else:
        port_path = "mqtt.port"
        port_value = data.get("port")
    port = _integer(port_value, port_path, errors, maximum=65535)
    topic = _topic(data.get("topic"), "mqtt.topic", errors)
    if host is None or port is None or topic is None:
        return None, topic
    return MqttConfig(host, port, topic), topic


def _parse_humidity(
    value: object, humidity_path: str, errors: list[str]
) -> tuple[bool, int] | None:
    humidity = _object(value, humidity_path, errors)
    if humidity is None:
        return None
    if len(humidity) != 1:
        errors.append(f"{humidity_path} must contain exactly one humidity setting")
        return None
    hum_id, hum_value = next(iter(humidity.items()))
    hum_path = f"{humidity_path}.{hum_id}"
    hum = _object(hum_value, hum_path, errors)
    if hum is None:
        return None
    enabled = hum.get("active")
    if not isinstance(enabled, bool):
        errors.append(f"{hum_path}.active must be a boolean")
        enabled = None
    target = _integer(hum.get("set"), f"{hum_path}.set", errors, 1, 99)
    if enabled is None or target is None:
        return None
    return enabled, target


def _parse_sensor_addresses(
    value: object, devices_path: str, seen: dict[int, str], errors: list[str]
) -> tuple[int, ...] | None:
    devices = _object(value, devices_path, errors)
    if devices is None:
        return None
    previous_errors = len(errors)
    addresses: list[int] = []
    for device_id, value in devices.items():
        device_path = f"{devices_path}.{device_id}"
        device = _object(value, device_path, errors)
        if device is None or _string(device.get("type"), f"{device_path}.type", errors) != "s":
            continue
        address_path = f"{device_path}.addr"
        address = _integer(device.get("addr"), address_path, errors, 1, 247)
        if address is None:
            continue
        if address in seen:
            errors.append(f"{address_path} duplicates Modbus address {address} at {seen[address]}")
            continue
        seen[address] = address_path
        addresses.append(address)
    if len(errors) != previous_errors:
        return None
    if not addresses:
        errors.append(f"{devices_path} must contain at least one sensor with type='s'")
        return None
    return tuple(addresses)


def _parse_zone(
    zone_id: str, value: object, topic: str | None, seen: dict[int, str], errors: list[str]
) -> ZoneConfig | None:
    zone_path = f"zones.{zone_id}"
    valid_id = _topic(zone_id, zone_path, errors, segment=True)
    if valid_id is not None and topic is not None and len(f"{topic}/{valid_id}".encode()) > 65535:
        errors.append(f"{zone_path} full MQTT topic exceeds 65535 UTF-8 bytes")
        valid_id = None

    zone = _object(value, zone_path, errors)
    if zone is None:
        return None
    settings_path = f"{zone_path}.settings"
    settings = _object(zone.get("settings"), settings_path, errors)
    if settings is None:
        return None
    num = _integer(settings.get("num"), f"{settings_path}.num", errors)
    name = _string(settings.get("name"), f"{settings_path}.name", errors)
    humidity = _parse_humidity(settings.get("hum"), f"{settings_path}.hum", errors)
    addresses = _parse_sensor_addresses(settings.get("devs"), f"{settings_path}.devs", seen, errors)
    if valid_id is None or num is None or name is None or humidity is None or addresses is None:
        return None
    enabled, target = humidity
    return ZoneConfig(valid_id, num, name, enabled, target, addresses)


def _raise_validation_errors(errors: list[str]) -> NoReturn:
    unique_errors = list(dict.fromkeys(errors))
    count = len(unique_errors)
    label = "error" if count == 1 else "errors"
    details = "\n".join(f"- {error}" for error in unique_errors)
    raise ConfigError(f"Configuration validation failed. Found {count} {label}:\n\n{details}")


def parse_config(data: object, *, env: Mapping[str, str] | None = None) -> AppConfig:
    """Validate and normalize decoded JSON, using only the supplied environment."""
    environment = {} if env is None else env
    errors: list[str] = []
    root = _object(data, "$", errors)
    if root is None:
        _raise_validation_errors(errors)
    modbus = _parse_modbus(root.get("modbus"), errors)
    mqtt, topic = _parse_mqtt(root.get("mqtt"), environment, errors)
    interval = _seconds(root.get("poll_interval"), "poll_interval", errors)
    hysteresis = _integer(root.get("hysteresis", 5), "hysteresis", errors, minimum=0)
    mode: Literal["demo", "rtu"] | None = None
    match environment.get("APP_MODE", "demo"):
        case "demo":
            mode = "demo"
        case "rtu":
            mode = "rtu"
        case _:
            errors.append("APP_MODE must be demo or rtu")

    zones_data = _object(root.get("zones"), "zones", errors)
    seen: dict[int, str] = {}
    zones: list[ZoneConfig] = []
    if zones_data is not None:
        if not zones_data:
            errors.append("zones must be a non-empty object")
        for zone_id, zone_value in zones_data.items():
            zone = _parse_zone(zone_id, zone_value, topic, seen, errors)
            if zone is not None:
                zones.append(zone)

    if errors:
        _raise_validation_errors(errors)
    assert modbus is not None and mqtt is not None and interval is not None
    assert hysteresis is not None and mode is not None

    return AppConfig(
        modbus=modbus,
        mqtt=mqtt,
        zones=tuple(zones),
        poll_interval_seconds=interval,
        hysteresis=hysteresis,
        mode=mode,
    )


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"invalid JSON constant {value}")


def load_config(path: Path | None = None, *, env: Mapping[str, str] | None = None) -> AppConfig:
    """Read the selected configuration once and return validated settings."""
    environment = os.environ if env is None else env
    if path is None:
        configured_path = environment.get("CONFIG_PATH", "input.example.json")
        if not isinstance(configured_path, str) or not configured_path.strip():
            raise ConfigError("CONFIG_PATH must be a non-empty string")
        path = Path(configured_path)
    if "\x00" in str(path):
        raise ConfigError("CONFIG_PATH must be a valid file path")
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} must be encoded as UTF-8") from exc
    except OSError as exc:
        raise ConfigError(
            f"{path}: cannot read configuration file ({exc.strerror or exc})"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"{path}: invalid JSON ({exc})") from exc
    return parse_config(data, env=environment)
