import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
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


def _object(value: object, path: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ConfigError(f"{path} must be a JSON object with string keys")
    return cast(dict[str, object], value)


def _string(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{path} must be a non-empty string")
    return value


def _integer(value: object, path: str, minimum: int = 1, maximum: int | None = None) -> int:
    if type(value) is int and value >= minimum and (maximum is None or value <= maximum):
        return value
    if maximum is not None:
        raise ConfigError(f"{path} must be an integer between {minimum} and {maximum}")
    description = "a positive integer" if minimum == 1 else "a non-negative integer"
    raise ConfigError(f"{path} must be {description}")


def _seconds(value: object, path: str) -> float:
    milliseconds = _integer(value, path)
    try:
        return milliseconds / 1000
    except OverflowError as exc:
        raise ConfigError(f"{path} is too large to represent in seconds") from exc


def _topic(value: object, path: str, *, segment: bool = False) -> str:
    topic = _string(value, path)
    if any(char in topic for char in ("+", "#", "\x00")):
        raise ConfigError(f"{path} must not contain MQTT wildcards or NUL")
    if segment and "/" in topic:
        raise ConfigError(f"{path} must be a single MQTT topic segment")
    try:
        size = len(topic.encode())
    except UnicodeEncodeError as exc:
        raise ConfigError(f"{path} must be valid UTF-8") from exc
    if size > 65535:
        raise ConfigError(f"{path} exceeds the MQTT topic limit of 65535 UTF-8 bytes")
    return topic


def _parse_modbus(value: object) -> ModbusConfig:
    data = _object(value, "modbus")
    port = _string(data.get("port"), "modbus.port")
    baudrate = _integer(data.get("baudRate"), "modbus.baudRate")
    bytesize = _integer(data.get("dataBits"), "modbus.dataBits", 5, 8)
    parity = _string(data.get("parity"), "modbus.parity")
    if parity not in _PARITY_CODES:
        raise ConfigError("modbus.parity must be none, even or odd")
    return ModbusConfig(
        port=port,
        baudrate=baudrate,
        bytesize=bytesize,
        parity=_PARITY_CODES[parity],
        stopbits=_integer(data.get("stopBits"), "modbus.stopBits", 1, 2),
        timeout_seconds=_seconds(data.get("timeout"), "modbus.timeout"),
    )


def _parse_mqtt(value: object, env: Mapping[str, str]) -> MqttConfig:
    data = _object(value, "mqtt")
    host_path = "mqtt.host (MQTT_HOST)" if "MQTT_HOST" in env else "mqtt.host"
    host = _string(env.get("MQTT_HOST", data.get("host")), host_path)
    port_value = data.get("port")
    port_path = "mqtt.port"
    if "MQTT_PORT" in env:
        port_path = "mqtt.port (MQTT_PORT)"
        try:
            port_value = int(env["MQTT_PORT"], 10)
        except ValueError as exc:
            raise ConfigError(f"{port_path} must be an integer between 1 and 65535") from exc
    return MqttConfig(
        host=host,
        port=_integer(port_value, port_path, maximum=65535),
        topic=_topic(data.get("topic"), "mqtt.topic"),
    )


def _parse_zone(zone_id: str, value: object, seen: dict[int, str]) -> ZoneConfig:
    path = f"zones.{zone_id}"
    _topic(zone_id, path, segment=True)
    zone = _object(value, path)
    path += ".settings"
    settings = _object(zone.get("settings"), path)
    num = _integer(settings.get("num"), f"{path}.num")
    name = _string(settings.get("name"), f"{path}.name")

    humidity = _object(settings.get("hum"), f"{path}.hum")
    if len(humidity) != 1:
        raise ConfigError(f"{path}.hum must contain exactly one humidity setting")
    hum_id, hum_value = next(iter(humidity.items()))
    hum_path = f"{path}.hum.{hum_id}"
    hum = _object(hum_value, hum_path)
    enabled = hum.get("active")
    if not isinstance(enabled, bool):
        raise ConfigError(f"{hum_path}.active must be a boolean")
    target = _integer(hum.get("set"), f"{hum_path}.set", 1, 99)

    devices_path = f"{path}.devs"
    devices = _object(settings.get("devs"), devices_path)
    addresses: list[int] = []
    for device_id, value in devices.items():
        device_path = f"{devices_path}.{device_id}"
        device = _object(value, device_path)
        if _string(device.get("type"), f"{device_path}.type") != "s":
            continue
        address_path = f"{device_path}.addr"
        address = _integer(device.get("addr"), address_path, 1, 247)
        if address in seen:
            raise ConfigError(
                f"{address_path} duplicates Modbus address {address} at {seen[address]}"
            )
        seen[address] = address_path
        addresses.append(address)
    if not addresses:
        raise ConfigError(f"{devices_path} must contain at least one sensor with type='s'")

    return ZoneConfig(zone_id, num, name, enabled, target, tuple(addresses))


def parse_config(data: object, *, env: Mapping[str, str] | None = None) -> AppConfig:
    """Validate and normalize decoded JSON, using only the supplied environment."""
    environment = {} if env is None else env
    root = _object(data, "$")
    modbus = _parse_modbus(root.get("modbus"))
    mqtt = _parse_mqtt(root.get("mqtt"), environment)
    interval = _seconds(root.get("poll_interval"), "poll_interval")
    hysteresis = _integer(root.get("hysteresis", 5), "hysteresis", minimum=0)
    mode = environment.get("APP_MODE", root.get("mode", "demo"))
    if not isinstance(mode, str) or mode not in ("demo", "rtu"):
        path = "APP_MODE" if "APP_MODE" in environment else "mode"
        raise ConfigError(f"{path} must be demo or rtu")

    zones_data = _object(root.get("zones"), "zones")
    if not zones_data:
        raise ConfigError("zones must be a non-empty object")
    seen: dict[int, str] = {}
    zones: list[ZoneConfig] = []
    for zone_id, zone_value in zones_data.items():
        zone = _parse_zone(zone_id, zone_value, seen)
        if len(f"{mqtt.topic}/{zone.id}".encode()) > 65535:
            raise ConfigError(f"zones.{zone.id} full MQTT topic exceeds 65535 UTF-8 bytes")
        zones.append(zone)

    return AppConfig(
        modbus=modbus,
        mqtt=mqtt,
        zones=tuple(zones),
        poll_interval_seconds=interval,
        hysteresis=hysteresis,
        mode=cast(Literal["demo", "rtu"], mode),
    )


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"invalid JSON constant {value}")


def load_config(path: Path | None = None, *, env: Mapping[str, str] | None = None) -> AppConfig:
    """Read the selected configuration once and return validated settings."""
    environment = os.environ if env is None else env
    if path is None:
        path = Path(_string(environment.get("CONFIG_PATH", "input.example.json"), "CONFIG_PATH"))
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
