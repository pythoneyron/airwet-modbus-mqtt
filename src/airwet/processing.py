from collections.abc import Mapping

from airwet.models import (
    INVALID_DATA,
    NO_CONNECTION,
    SensorReading,
    ZoneConfig,
    ZoneResult,
    ZoneState,
)


def decode_registers(registers: tuple[int, int]) -> tuple[int | None, float | None]:
    """Decode two UINT16 words, interpreting temperature as signed tenths of a degree."""
    humidity, raw_temperature = registers
    if raw_temperature >= 0x8000:
        raw_temperature -= 0x10000
    temperature = raw_temperature / 10
    return (
        humidity if 1 <= humidity <= 99 else None,
        temperature if -40 <= temperature <= 85 else None,
    )


def aggregate_readings(
    zone: ZoneConfig,
    readings: Mapping[int, SensorReading],
) -> tuple[int | None, float | None, dict[str, int]]:
    """Aggregate current zone readings and collect all device errors."""
    humidities: list[int] = []
    temperatures: list[float] = []
    errors: dict[str, int] = {}

    for address in zone.sensor_addresses:
        reading = readings.get(address)
        if reading is None or reading.error == NO_CONNECTION:
            errors[str(address)] = NO_CONNECTION
            continue
        if reading.registers is None:
            errors[str(address)] = INVALID_DATA
            continue

        humidity, temperature = decode_registers(reading.registers)
        if humidity is None or temperature is None:
            errors[str(address)] = INVALID_DATA
        if humidity is not None:
            humidities.append(humidity)
        if temperature is not None:
            temperatures.append(temperature)

    if NO_CONNECTION in errors.values():
        return None, None, errors

    humidity = None
    if len(humidities) == len(zone.sensor_addresses):
        humidity = max(humidities, default=None)
    return humidity, min(temperatures, default=None), errors


def calculate_humidity_request(
    zone: ZoneConfig,
    humidity: int | None,
    previous_state: bool | None,
    hysteresis: int,
) -> tuple[bool, bool | None]:
    """Return the current request and the hysteresis state for the next cycle."""
    if not zone.enabled or humidity is None:
        return False, None

    request = humidity < zone.target
    if previous_state is False:
        request = request and humidity <= zone.target - hysteresis
    return request, request


def process_zone(
    zone: ZoneConfig,
    readings: Mapping[int, SensorReading],
    previous_state: ZoneState | None,
    hysteresis: int,
) -> ZoneResult:
    """Process a single zone for one polling cycle."""
    humidity, temperature, errors = aggregate_readings(zone, readings)
    previous_request = previous_state.humidity_request if previous_state is not None else None
    if previous_state is not None and previous_state.temperature_errors.difference(errors):
        previous_request = None

    request, next_request = calculate_humidity_request(zone, humidity, previous_request, hysteresis)
    # With valid humidity, the remaining sensor errors can only be temperature errors.
    # A disabled zone or invalid humidity already resets the entire control history.
    next_state = ZoneState(next_request, frozenset(errors)) if next_request is not None else None
    return ZoneResult(humidity, temperature, request, next_state, errors)
