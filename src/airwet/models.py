"""Shared values for sensor acquisition, zone calculations and publication."""

from dataclasses import dataclass

NO_CONNECTION = 128
INVALID_DATA = 129


@dataclass(frozen=True, slots=True)
class ZoneConfig:
    id: str
    num: int
    name: str
    enabled: bool
    target: int
    sensor_addresses: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SensorReading:
    registers: tuple[int, int] | None = None
    error: int | None = None

    def __post_init__(self) -> None:
        if (self.registers is None) == (self.error is None):
            raise ValueError("Exactly one of registers or error must be provided")
        if self.error is not None and self.error not in (NO_CONNECTION, INVALID_DATA):
            raise ValueError("Unknown sensor error code")


@dataclass(frozen=True, slots=True)
class ZoneState:
    """History of an enabled zone with valid humidity from the previous cycle."""

    humidity_request: bool
    temperature_error_addresses: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ZoneResult:
    humidity: int | None
    temperature: float | None
    humidity_request: bool
    next_state: ZoneState | None
    errors: dict[str, int]
