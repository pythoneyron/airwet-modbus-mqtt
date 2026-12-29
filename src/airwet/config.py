import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import TIMEOUT_MAX
from typing import Annotated, Literal, NoReturn

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

_PARITY_CODES = {"none": "N", "even": "E", "odd": "O"}


class ConfigError(Exception):
    """Configuration could not be loaded or validated."""


def _non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must be a non-empty string")
    return value


def _utf8(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("must be valid UTF-8") from exc
    return value


def _topic(value: str) -> str:
    if any(char in value for char in ("+", "#", "\x00")):
        raise ValueError("must not contain MQTT wildcards or NUL")
    if len(value.encode("utf-8")) > 65535:
        raise ValueError("exceeds the MQTT topic limit of 65535 UTF-8 bytes")
    return value


def _zone_segment(value: str) -> str:
    if "/" in value:
        raise ValueError("must be a single MQTT topic segment")
    return value


NonBlank = Annotated[str, AfterValidator(_non_blank)]
Utf8Name = Annotated[NonBlank, AfterValidator(_utf8)]
MqttTopic = Annotated[Utf8Name, AfterValidator(_topic)]
ZoneId = Annotated[MqttTopic, AfterValidator(_zone_segment)]
Address = Annotated[int, Field(ge=1, le=247)]
HumidityTarget = Annotated[int, Field(ge=1, le=99)]
# Event.wait() and POSIX PySerial's select() share Python's timeout range.
Milliseconds = Annotated[int, Field(gt=0, le=int(TIMEOUT_MAX * 1000))]


class _ConfigModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def require_string_keys(cls, value: object) -> object:
        if isinstance(value, dict) and not all(isinstance(key, str) for key in value):
            raise ValueError("must be a JSON object with string keys")
        return value


class ModbusConfig(_ConfigModel):
    port: NonBlank
    baudrate: int = Field(alias="baudRate", gt=0)
    bytesize: int = Field(alias="dataBits", ge=5, le=8)
    parity_name: Literal["none", "even", "odd"] = Field(alias="parity")
    stopbits: int = Field(alias="stopBits", ge=1, le=2)
    timeout_ms: Milliseconds = Field(alias="timeout")

    @field_validator("port")
    @classmethod
    def validate_port(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("must not contain NUL")
        return value

    @property
    def parity(self) -> str:
        return _PARITY_CODES[self.parity_name]

    @property
    def timeout_seconds(self) -> float:
        return self.timeout_ms / 1000


class MqttConfig(_ConfigModel):
    host: NonBlank
    port: int = Field(ge=1, le=65535)
    topic: MqttTopic


@dataclass(frozen=True, slots=True)
class ZoneConfig:
    id: str
    num: int
    name: str
    enabled: bool
    target: int
    sensor_addresses: tuple[int, ...]


class _Humidity(_ConfigModel):
    active: bool
    set: HumidityTarget


class _Device(_ConfigModel):
    type: NonBlank
    addr: Address | None = Field(default=None, validate_default=True)

    @field_validator("addr", mode="before")
    @classmethod
    def sensor_address(cls, value: object, info: ValidationInfo) -> object:
        if info.data.get("type") != "s":
            return None
        if value is None:
            raise ValueError("must be an integer between 1 and 247")
        return value


class _ZoneSettings(_ConfigModel):
    num: int = Field(gt=0)
    name: Utf8Name
    hum: dict[str, _Humidity]
    devs: dict[str, _Device]

    @field_validator("hum", mode="before")
    @classmethod
    def require_one_humidity(cls, value: object) -> object:
        if isinstance(value, dict) and len(value) != 1:
            raise ValueError("must contain exactly one humidity setting")
        return value

    @field_validator("devs")
    @classmethod
    def require_sensor(cls, devices: dict[str, _Device]) -> dict[str, _Device]:
        if not any(device.type == "s" for device in devices.values()):
            raise ValueError("must contain at least one sensor with type='s'")
        return devices


class _Zone(_ConfigModel):
    settings: _ZoneSettings


_ZONES: TypeAdapter[dict[str, _Zone]] = TypeAdapter(
    Annotated[dict[ZoneId, _Zone], Field(min_length=1)]
)
_TOPIC: TypeAdapter[str] = TypeAdapter(MqttTopic)
_ZONE_ID: TypeAdapter[str] = TypeAdapter(ZoneId)
_DEVICE: TypeAdapter[_Device] = TypeAdapter(_Device)
_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])


class AppConfig(_ConfigModel):
    modbus: ModbusConfig
    mqtt: MqttConfig
    poll_interval_ms: Milliseconds = Field(alias="poll_interval")
    hysteresis: int = Field(default=5, ge=0)
    mode: Literal["demo", "rtu"] = Field(default="demo", alias="APP_MODE")
    zones: tuple[ZoneConfig, ...]

    @property
    def poll_interval_seconds(self) -> float:
        return self.poll_interval_ms / 1000

    @field_validator("zones", mode="before")
    @classmethod
    def normalize_zones(cls, value: object) -> tuple[ZoneConfig, ...]:
        zones = []
        for zone_id, zone in _ZONES.validate_python(value, strict=True).items():
            settings = zone.settings
            humidity = next(iter(settings.hum.values()))
            addresses = tuple(
                device.addr for device in settings.devs.values() if device.addr is not None
            )
            zones.append(
                ZoneConfig(
                    zone_id, settings.num, settings.name, humidity.active, humidity.set, addresses
                )
            )
        return tuple(zones)


def _validated[T](adapter: TypeAdapter[T], value: object) -> T | None:
    try:
        return adapter.validate_python(value, strict=True)
    except ValidationError:
        return None


def _children(value: object) -> dict[str, object]:
    return _validated(_OBJECT, value) or {}


def _cross_errors(data: object) -> list[str]:
    """Check independent relationships even when a sibling field failed validation."""
    root = _children(data)
    topic = _validated(_TOPIC, _children(root.get("mqtt")).get("topic"))
    seen: dict[int, str] = {}
    errors: list[str] = []
    for zone_id, value in _children(root.get("zones")).items():
        zone_path = f"zones.{zone_id}"
        valid_id = _validated(_ZONE_ID, zone_id)
        if (
            topic is not None
            and valid_id is not None
            and len(f"{topic}/{valid_id}".encode()) > 65535
        ):
            errors.append(f"{zone_path} full MQTT topic exceeds 65535 UTF-8 bytes")
        settings = _children(_children(value).get("settings"))
        for device_id, raw_device in _children(settings.get("devs")).items():
            device = _validated(_DEVICE, raw_device)
            if device is None or device.addr is None:
                continue
            path = f"{zone_path}.settings.devs.{device_id}.addr"
            if device.addr in seen:
                errors.append(
                    f"{path} duplicates Modbus address {device.addr} at {seen[device.addr]}"
                )
            else:
                seen[device.addr] = path
    return errors


def _apply_environment(data: object, env: Mapping[str, str]) -> object:
    if not isinstance(data, dict):
        return data
    result = dict(data)
    result["APP_MODE"] = env.get("APP_MODE", "demo")
    if isinstance(mqtt := result.get("mqtt"), dict):
        mqtt = dict(mqtt)
        if "MQTT_HOST" in env:
            mqtt["host"] = env["MQTT_HOST"]
        if "MQTT_PORT" in env:
            try:
                mqtt["port"] = int(env["MQTT_PORT"], 10)
            except ValueError:
                mqtt["port"] = env["MQTT_PORT"]
        result["mqtt"] = mqtt
    return result


def parse_config(data: object, *, env: Mapping[str, str] | None = None) -> AppConfig:
    """Validate decoded JSON with environment overrides and independent relationships."""
    environment = {} if env is None else env
    prepared = _apply_environment(data, environment)
    errors: list[str] = []
    try:
        config = AppConfig.model_validate(prepared)
    except ValidationError as exc:
        for error in exc.errors(include_url=False, include_input=False, include_context=False):
            path = ".".join(str(part) for part in error["loc"] if part != "[key]") or "$"
            if path == "mqtt.host" and "MQTT_HOST" in environment:
                path = "MQTT_HOST"
            elif path == "mqtt.port" and "MQTT_PORT" in environment:
                path = "MQTT_PORT"
            message = error["msg"].removeprefix("Value error, ")
            errors.append(f"{path} {message}")
        errors.extend(_cross_errors(prepared))
    else:
        errors = _cross_errors(prepared)
        if not errors:
            return config
    unique_errors = list(dict.fromkeys(errors))
    count = len(unique_errors)
    label = "error" if count == 1 else "errors"
    details = "\n".join(f"- {error}" for error in unique_errors)
    raise ConfigError(f"Configuration validation failed. Found {count} {label}:\n\n{details}")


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
