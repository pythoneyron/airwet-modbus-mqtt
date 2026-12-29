import json
import os
from collections.abc import Mapping
from ipaddress import ip_address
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

from airwet.models import ZoneConfig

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
# Keep intervals within Python's timeout range, including POSIX PySerial's select().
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

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        if any(char.isspace() or char == "\x00" for char in value):
            raise ValueError("must not contain whitespace or NUL")
        try:
            hostname = value.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("must be a valid IP address or hostname") from exc
        try:
            ip_address(value)
        except ValueError:
            if len(hostname.removesuffix(".")) > 253 or any(
                not (char.isalnum() or char in ".-_") for char in hostname
            ):
                raise ValueError("must be a valid IP address or hostname") from None
        return value


class _Humidity(_ConfigModel):
    active: bool
    set: HumidityTarget


class _Device(_ConfigModel):
    # The address validator reads the previously validated type from info.data.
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


_ZONES_ADAPTER: TypeAdapter[dict[str, _Zone]] = TypeAdapter(
    Annotated[dict[ZoneId, _Zone], Field(min_length=1)]
)


class AppConfig(_ConfigModel):
    modbus: ModbusConfig
    mqtt: MqttConfig
    poll_interval_ms: Milliseconds = Field(alias="poll_interval")
    hysteresis: int = Field(default=5, ge=0)
    mode: Literal["demo", "rtu"] = Field(alias="APP_MODE")
    zones: tuple[ZoneConfig, ...]

    @property
    def poll_interval_seconds(self) -> float:
        return self.poll_interval_ms / 1000

    @field_validator("zones", mode="before")
    @classmethod
    def normalize_zones(cls, value: object) -> tuple[ZoneConfig, ...]:
        zones = []
        for zone_id, zone in _ZONES_ADAPTER.validate_python(value, strict=True).items():
            settings = zone.settings
            humidity_settings = next(iter(settings.hum.values()))
            addresses = tuple(
                device.addr for device in settings.devs.values() if device.addr is not None
            )
            zones.append(
                ZoneConfig(
                    id=zone_id,
                    num=settings.num,
                    name=settings.name,
                    enabled=humidity_settings.active,
                    target=humidity_settings.set,
                    sensor_addresses=addresses,
                )
            )
        return tuple(zones)


def _check_config_consistency(config: AppConfig) -> list[str]:
    """Check relationships between already validated settings."""
    zone_path_by_address: dict[int, str] = {}
    errors: list[str] = []
    if config.mode == "rtu" and config.modbus.bytesize != 8:
        errors.append("modbus.dataBits must be 8 in RTU mode")
    for zone in config.zones:
        zone_path = f"zones.{zone.id}"
        if len(f"{config.mqtt.topic}/{zone.id}".encode()) > 65535:
            errors.append(f"{zone_path} full MQTT topic exceeds 65535 UTF-8 bytes")
        for address in zone.sensor_addresses:
            first_zone_path = zone_path_by_address.get(address)
            if first_zone_path is not None:
                errors.append(
                    f"{zone_path} duplicates Modbus address {address} at {first_zone_path}"
                )
            else:
                zone_path_by_address[address] = zone_path
    return errors


def _apply_environment(data: object, env: Mapping[str, str]) -> object:
    if not isinstance(data, dict):
        return data
    result = dict(data)
    result["APP_MODE"] = env.get("APP_MODE")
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


def _format_validation_errors(exc: ValidationError, env: Mapping[str, str]) -> list[str]:
    messages = []
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        path = ".".join(str(part) for part in error["loc"] if part != "[key]") or "$"
        if path == "mqtt.host" and "MQTT_HOST" in env:
            path = "MQTT_HOST"
        elif path == "mqtt.port" and "MQTT_PORT" in env:
            path = "MQTT_PORT"
        message = error["msg"].removeprefix("Value error, ")
        messages.append(f"{path} {message}")
    return messages


def parse_config(data: object, *, env: Mapping[str, str] | None = None) -> AppConfig:
    """Apply environment overrides, validate the input and check related settings."""
    environment = {} if env is None else env
    prepared = _apply_environment(data, environment)
    try:
        config = AppConfig.model_validate(prepared)
    except ValidationError as exc:
        errors = _format_validation_errors(exc, environment)
    else:
        errors = _check_config_consistency(config)
        if not errors:
            return config

    unique_errors = list(dict.fromkeys(errors))
    count = len(unique_errors)
    label = "error" if count == 1 else "errors"
    details = "\n".join(f"- {error}" for error in unique_errors)
    raise ConfigError(f"Configuration validation failed. Found {count} {label}:\n\n{details}")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # A repeated device key would silently remove a sensor before model validation.
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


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
        data: object = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} must be encoded as UTF-8") from exc
    except OSError as exc:
        raise ConfigError(
            f"{path}: cannot read configuration file ({exc.strerror or exc})"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"{path}: invalid JSON ({exc})") from exc
    return parse_config(data, env=environment)
