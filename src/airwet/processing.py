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

    zone_humidity = None
    if len(humidities) == len(zone.sensor_addresses):
        zone_humidity = max(humidities, default=None)
    return zone_humidity, min(temperatures, default=None), errors


def _needs_humidification(
    humidity: int, *, target: int, hysteresis: int, previous_request: bool | None
) -> bool:
    """Apply hysteresis to an enabled zone with valid humidity."""
    if humidity >= target:
        return False
    if previous_request is False:
        return humidity <= target - hysteresis
    return True


def process_zone(
    zone: ZoneConfig,
    readings: Mapping[int, SensorReading],
    previous_state: ZoneState | None,
    hysteresis: int,
) -> ZoneResult:
    """Process a single zone for one polling cycle."""
    humidity, temperature, errors = aggregate_readings(zone, readings)
    if not zone.enabled or humidity is None:
        return ZoneResult(
            humidity, temperature, humidity_request=False, next_state=None, errors=errors
        )

    # With valid humidity, only temperature errors can remain.
    previous_request = None
    if previous_state is not None:
        recovered_sensors = previous_state.temperature_error_addresses - errors.keys()
        if not recovered_sensors:
            previous_request = previous_state.humidity_request

    request = _needs_humidification(
        humidity,
        target=zone.target,
        hysteresis=hysteresis,
        previous_request=previous_request,
    )
    next_state = ZoneState(humidity_request=request, temperature_error_addresses=frozenset(errors))
    return ZoneResult(
        humidity, temperature, humidity_request=request, next_state=next_state, errors=errors
    )
