from dataclasses import replace
from types import MappingProxyType

import pytest

from airwet.models import SensorReading, ZoneConfig, ZoneResult, ZoneState
from airwet.processing import (
    calculate_humidity_request,
    decode_registers,
    process_zone,
)


@pytest.fixture
def zone() -> ZoneConfig:
    return ZoneConfig("237", 2, "Детская и Спальня", True, 35, (6, 5))


@pytest.mark.parametrize(("registers", "error"), [(None, None), ((30, 220), 128), (None, 130)])
def test_invalid_sensor_reading(registers: tuple[int, int] | None, error: int | None) -> None:
    with pytest.raises(ValueError):
        SensorReading(registers=registers, error=error)


@pytest.mark.parametrize(
    ("registers", "expected"),
    [
        ((43, 235), (43, 23.5)),
        ((30, 0), (30, 0.0)),
        ((45, 65535), (45, -0.1)),
        ((1, 65136), (1, -40.0)),
        ((99, 850), (99, 85.0)),
        ((45, 851), (45, None)),
        ((45, 65135), (45, None)),
        ((0, 220), (None, 22.0)),
        ((100, 220), (None, 22.0)),
        ((65535, 32768), (None, None)),
    ],
)
def test_decode_registers(
    registers: tuple[int, int], expected: tuple[int | None, float | None]
) -> None:
    assert decode_registers(registers) == expected


@pytest.mark.parametrize("addresses", [(6, 5), (5, 6)])
def test_aggregate_zone_readings(zone: ZoneConfig, addresses: tuple[int, ...]) -> None:
    readings = {
        6: SensorReading(registers=(30, 0)),
        5: SensorReading(registers=(32, 240)),
        2: SensorReading(error=128),
        3: SensorReading(registers=(99, 65136)),
    }
    result = process_zone(
        replace(zone, sensor_addresses=addresses), MappingProxyType(readings), None, 5
    )
    assert result == ZoneResult(32, 0.0, True, ZoneState(True), {})


@pytest.mark.parametrize(
    ("readings", "expected"),
    [
        pytest.param(
            {6: SensorReading(error=128), 5: SensorReading(registers=(32, 240))},
            ZoneResult(None, None, False, None, {"6": 128}),
            id="one-unavailable",
        ),
        pytest.param(
            {6: SensorReading(error=128), 5: SensorReading(error=128)},
            ZoneResult(None, None, False, None, {"6": 128, "5": 128}),
            id="all-unavailable",
        ),
        pytest.param(
            {5: SensorReading(registers=(32, 240))},
            ZoneResult(None, None, False, None, {"6": 128}),
            id="missing-reading",
        ),
        pytest.param({}, ZoneResult(None, None, False, None, {"6": 128, "5": 128}), id="empty"),
        pytest.param(
            {6: SensorReading(error=128), 5: SensorReading(registers=(0, 210))},
            ZoneResult(None, None, False, None, {"6": 128, "5": 129}),
            id="connection-and-invalid-humidity",
        ),
        pytest.param(
            {6: SensorReading(error=129), 5: SensorReading(error=128)},
            ZoneResult(None, None, False, None, {"6": 129, "5": 128}),
            id="exception-and-connection",
        ),
        pytest.param(
            {6: SensorReading(registers=(0, 180)), 5: SensorReading(registers=(32, 240))},
            ZoneResult(None, 18.0, False, None, {"6": 129}),
            id="invalid-humidity",
        ),
        pytest.param(
            {6: SensorReading(registers=(100, 851)), 5: SensorReading(registers=(32, 240))},
            ZoneResult(None, 24.0, False, None, {"6": 129}),
            id="both-parameters-invalid",
        ),
        pytest.param(
            {6: SensorReading(error=129), 5: SensorReading(registers=(32, 240))},
            ZoneResult(None, 24.0, False, None, {"6": 129}),
            id="protocol-exception",
        ),
        pytest.param(
            {6: SensorReading(registers=(42, 900)), 5: SensorReading(registers=(32, 240))},
            ZoneResult(42, 24.0, False, ZoneState(False, frozenset({"6"})), {"6": 129}),
            id="invalid-temperature",
        ),
        pytest.param(
            {6: SensorReading(registers=(30, 900)), 5: SensorReading(registers=(32, 851))},
            ZoneResult(
                32, None, True, ZoneState(True, frozenset({"6", "5"})), {"6": 129, "5": 129}
            ),
            id="all-temperatures-invalid",
        ),
    ],
)
def test_sensor_errors(
    zone: ZoneConfig, readings: dict[int, SensorReading], expected: ZoneResult
) -> None:
    assert process_zone(zone, readings, ZoneState(True), 5) == expected


@pytest.mark.parametrize(
    ("humidity", "previous_state", "hysteresis", "expected"),
    [
        (32, None, 5, True),
        (35, None, 5, False),
        (36, None, 5, False),
        (34, True, 5, True),
        (35, True, 5, False),
        (36, True, 5, False),
        (32, False, 5, False),
        (30, False, 5, True),
        (29, False, 5, True),
        (34, False, 0, True),
        (35, False, 0, False),
        (36, False, 0, False),
        (1, False, 35, False),
    ],
)
def test_humidity_request(
    zone: ZoneConfig, humidity: int, previous_state: bool | None, hysteresis: int, expected: bool
) -> None:
    assert calculate_humidity_request(zone, humidity, previous_state, hysteresis) == (
        expected,
        expected,
    )


def test_control_sequence(zone: ZoneConfig) -> None:
    steps = [
        (SensorReading(registers=(32, 220)), True, True, True),
        (SensorReading(registers=(35, 220)), True, False, False),
        (SensorReading(registers=(32, 220)), True, False, False),
        (SensorReading(registers=(30, 220)), True, True, True),
        (SensorReading(registers=(34, 220)), True, True, True),
        (SensorReading(error=128), True, False, None),
        (SensorReading(registers=(32, 220)), True, True, True),
        (SensorReading(registers=(0, 220)), True, False, None),
        (SensorReading(registers=(32, 220)), True, True, True),
        (SensorReading(registers=(32, 220)), False, False, None),
        (SensorReading(registers=(32, 220)), True, True, True),
    ]
    state: ZoneState | None = None
    for cycle, (reading, enabled, request, next_state) in enumerate(steps, start=1):
        readings = {6: reading, 5: SensorReading(registers=(28, 240))}
        result = process_zone(replace(zone, enabled=enabled), readings, state, 5)
        expected_state = ZoneState(next_state) if next_state is not None else None
        assert (result.humidity_request, result.next_state) == (request, expected_state), cycle
        state = result.next_state


@pytest.mark.parametrize(
    ("initial_humidity", "initial_request", "recovered_humidity", "recovered_request"),
    [
        (35, False, 32, True),
        (32, True, 32, True),
        (35, False, 35, False),
        (32, True, 36, False),
    ],
)
def test_temperature_error_preserves_history_until_recovery(
    zone: ZoneConfig,
    initial_humidity: int,
    initial_request: bool,
    recovered_humidity: int,
    recovered_request: bool,
) -> None:
    steps = [
        (initial_humidity, 220, 22.0, initial_request, {}),
        (32, 900, 24.0, initial_request, {"6": 129}),
        (32, 900, 24.0, initial_request, {"6": 129}),
        (recovered_humidity, 220, 22.0, recovered_request, {}),
        (34, 220, 22.0, recovered_request, {}),
        (35, 220, 22.0, False, {}),
        (32, 220, 22.0, False, {}),
        (30, 220, 22.0, True, {}),
    ]
    state: ZoneState | None = None
    for cycle, (humidity, raw_temperature, temperature, request, errors) in enumerate(steps, 1):
        readings = {
            6: SensorReading(registers=(humidity, raw_temperature)),
            5: SensorReading(registers=(28, 240)),
        }
        result = process_zone(zone, readings, state, 5)
        assert result == ZoneResult(
            humidity, temperature, request, ZoneState(request, frozenset(errors)), errors
        ), cycle
        state = result.next_state


@pytest.mark.parametrize(
    ("initial_temperature_5", "initial_temperature", "initial_errors"),
    [(900, None, {"6": 129, "5": 129}), (240, 24.0, {"6": 129})],
)
def test_temperature_recovery_detected_per_sensor(
    zone: ZoneConfig,
    initial_temperature_5: int,
    initial_temperature: float | None,
    initial_errors: dict[str, int],
) -> None:
    steps = [
        (32, 900, initial_temperature_5, initial_temperature, False, initial_errors),
        (32, 220, 900, 22.0, True, {"5": 129}),
        (35, 220, 900, 22.0, False, {"5": 129}),
        (32, 220, 900, 22.0, False, {"5": 129}),
        (32, 220, 240, 22.0, True, {}),
    ]
    state: ZoneState | None = ZoneState(False)
    for cycle, (humidity, temperature_6, temperature_5, temperature, request, errors) in enumerate(
        steps, 1
    ):
        readings = {
            6: SensorReading(registers=(humidity, temperature_6)),
            5: SensorReading(registers=(28, temperature_5)),
        }
        result = process_zone(zone, readings, state, 5)
        assert result == ZoneResult(
            humidity, temperature, request, ZoneState(request, frozenset(errors)), errors
        ), cycle
        state = result.next_state


@pytest.mark.parametrize(
    ("recovery_registers", "expected"),
    [
        (((32, 220), (0, 240)), ZoneResult(None, 22.0, False, None, {"5": 129})),
        (
            ((32, 900), (28, 240)),
            ZoneResult(32, 24.0, True, ZoneState(True, frozenset({"6"})), {"6": 129}),
        ),
    ],
)
def test_humidity_error_takes_priority_over_temperature_recovery(
    zone: ZoneConfig,
    recovery_registers: tuple[tuple[int, int], tuple[int, int]],
    expected: ZoneResult,
) -> None:
    steps = [
        (
            (32, 900),
            (28, 240),
            ZoneResult(32, 24.0, False, ZoneState(False, frozenset({"6"})), {"6": 129}),
        ),
        ((32, 900), (0, 240), ZoneResult(None, 24.0, False, None, {"6": 129, "5": 129})),
        (*recovery_registers, expected),
        ((32, 220), (28, 240), ZoneResult(32, 22.0, True, ZoneState(True), {})),
    ]
    state: ZoneState | None = ZoneState(False)
    for registers_6, registers_5, expected_result in steps:
        readings = {6: SensorReading(registers_6), 5: SensorReading(registers_5)}
        result = process_zone(zone, readings, state, 5)
        assert result == expected_result
        state = result.next_state


def test_disabled_zone_calculates_readings_and_errors(zone: ZoneConfig) -> None:
    readings = {6: SensorReading(registers=(32, 851)), 5: SensorReading(registers=(28, 240))}
    result = process_zone(replace(zone, enabled=False), readings, ZoneState(True), 5)
    assert result == ZoneResult(32, 24.0, False, None, {"6": 129})


def test_errors_belong_to_current_cycle(zone: ZoneConfig) -> None:
    readings = {6: SensorReading(error=128), 5: SensorReading(error=129)}
    failed = process_zone(zone, readings, ZoneState(True), 5)
    readings[6] = SensorReading(registers=(32, 220))
    partial = process_zone(zone, readings, failed.next_state, 5)
    readings[5] = SensorReading(registers=(28, 240))
    recovered = process_zone(zone, readings, partial.next_state, 5)

    assert failed == ZoneResult(None, None, False, None, {"6": 128, "5": 129})
    assert partial == ZoneResult(None, 22.0, False, None, {"5": 129})
    assert recovered == ZoneResult(32, 22.0, True, ZoneState(True), {})
    assert process_zone(zone, readings, recovered.next_state, 5).errors is not recovered.errors
