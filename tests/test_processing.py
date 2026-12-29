from dataclasses import replace

import pytest

from airwet.models import SensorReading, ZoneConfig, ZoneResult, ZoneState
from airwet.processing import decode_registers, process_zone

ZONE = ZoneConfig("west", 7, "Запад", True, 48, (6, 5))
OFFLINE = SensorReading(error=128)


def reading(humidity: int, raw_temperature: int = 220) -> SensorReading:
    return SensorReading(registers=(humidity, raw_temperature))


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ((43, 235), (43, 23.5)),
        ((1, 65136), (1, -40.0)),
        ((99, 850), (99, 85.0)),
        ((0, 65535), (None, -0.1)),
        ((100, 0), (None, 0.0)),
        ((45, 65135), (45, None)),
        ((45, 851), (45, None)),
    ],
)
def test_decode_registers(
    words: tuple[int, int], expected: tuple[int | None, float | None]
) -> None:
    assert decode_registers(words) == expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (reading(30, 0), reading(42, 240), (42, 0.0, True, {})),
        (reading(42, 240), reading(30, 0), (42, 0.0, True, {})),
        (OFFLINE, reading(32), (None, None, False, {"6": 128})),
        (OFFLINE, OFFLINE, (None, None, False, {"6": 128, "5": 128})),
        (reading(0, 180), reading(32), (None, 18.0, False, {"6": 129})),
        (reading(48, 900), reading(30), (48, 22.0, False, {"6": 129})),
        (reading(40, 851), reading(30, 900), (40, None, True, {"6": 129, "5": 129})),
    ],
)
def test_zone_aggregates_each_measurement(
    first: SensorReading,
    second: SensorReading,
    expected: tuple[int | None, float | None, bool, dict[str, int]],
) -> None:
    result = process_zone(ZONE, {6: first, 5: second}, ZoneState(True), 5)
    assert (result.humidity, result.temperature, result.humidity_request, result.errors) == expected


def test_request_switches_at_both_thresholds() -> None:
    state: ZoneState | None = None
    for humidity, expected in [(46, True), (47, True), (48, False), (44, False), (43, True)]:
        result = process_zone(ZONE, {6: reading(humidity), 5: reading(30)}, state, 5)
        assert result.humidity_request is expected, humidity
        state = result.next_state


def test_zero_hysteresis_keeps_request_off_at_target() -> None:
    at_target = process_zone(ZONE, {6: reading(48), 5: reading(30)}, ZoneState(False), 0)
    assert at_target.humidity_request is False
    below = process_zone(ZONE, {6: reading(47), 5: reading(30)}, at_target.next_state, 0)
    assert below.humidity_request is True


def test_recovery_clears_each_error_and_restarts_control() -> None:
    readings = {6: OFFLINE, 5: SensorReading(error=129)}
    failed = process_zone(ZONE, readings, ZoneState(False), 5)
    assert failed.errors == {"6": 128, "5": 129}
    readings[6] = reading(46)
    partial = process_zone(ZONE, readings, failed.next_state, 5)
    assert partial.errors == {"5": 129}
    assert partial.humidity_request is False
    readings[5] = reading(30)
    recovered = process_zone(ZONE, readings, partial.next_state, 5)
    assert recovered.errors == {}
    assert recovered.humidity_request is True


def test_each_temperature_recovery_restarts_control_once() -> None:
    state: ZoneState | None = ZoneState(False)
    steps = [
        (46, 900, 900, False),  # Both temperatures fail. Hold the request.
        (46, 900, 900, False),
        (46, 220, 900, True),  # Sensor 6 recovers.
        (48, 220, 900, False),
        (46, 220, 900, False),  # No further recovery yet.
        (46, 220, 240, True),  # Sensor 5 recovers.
    ]
    for step, (humidity, temp_6, temp_5, expected) in enumerate(steps, 1):
        readings = {6: reading(humidity, temp_6), 5: reading(30, temp_5)}
        result = process_zone(ZONE, readings, state, 5)
        assert result.humidity_request is expected, step
        state = result.next_state


def test_reenabled_zone_uses_first_reading_rule() -> None:
    readings = {6: reading(46), 5: reading(30)}
    disabled = process_zone(replace(ZONE, enabled=False), readings, ZoneState(True), 5)
    assert disabled == ZoneResult(46, 22.0, False, None, {})
    assert process_zone(ZONE, readings, disabled.next_state, 5).humidity_request is True
