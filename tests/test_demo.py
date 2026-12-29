import pytest

from airwet.demo import DemoReader
from airwet.models import SensorReading, ZoneConfig
from airwet.processing import process_zone


@pytest.mark.parametrize(
    ("step", "expected_6", "expected_5"),
    [
        (1, SensorReading(registers=(30, 220)), SensorReading(registers=(32, 240))),
        (2, SensorReading(registers=(35, 220)), SensorReading(registers=(32, 240))),
        (3, SensorReading(registers=(32, 220)), SensorReading(registers=(28, 240))),
        (4, SensorReading(registers=(30, 220)), SensorReading(registers=(28, 240))),
        (5, SensorReading(registers=(34, 220)), SensorReading(registers=(28, 240))),
        (6, SensorReading(error=128), SensorReading(registers=(28, 240))),
        (7, SensorReading(error=128), SensorReading(error=128)),
        (8, SensorReading(registers=(32, 220)), SensorReading(registers=(28, 240))),
        (9, SensorReading(registers=(100, 220)), SensorReading(registers=(28, 240))),
        (10, SensorReading(registers=(32, 220)), SensorReading(registers=(28, 240))),
        (11, SensorReading(registers=(32, 900)), SensorReading(registers=(28, 240))),
        (12, SensorReading(registers=(32, 220)), SensorReading(registers=(28, 240))),
        (13, SensorReading(registers=(30, 220)), SensorReading(registers=(32, 240))),
    ],
)
def test_demo_scenario(step: int, expected_6: SensorReading, expected_5: SensorReading) -> None:
    reader = DemoReader()
    for _ in range(step):
        reader.begin_cycle()
    assert reader.read_sensor(5) == expected_5
    assert reader.read_sensor(6) == expected_6
    assert reader.read_sensor(5) == expected_5
    assert reader.read_sensor(6) == expected_6


def test_demo_read_order_does_not_change_scenario() -> None:
    first = DemoReader()
    second = DemoReader()
    addresses = (2, 6, 5, 1, 247)
    for _ in range(13):
        first.begin_cycle()
        second.begin_cycle()
        readings = {address: first.read_sensor(address) for address in addresses}
        assert readings == {address: second.read_sensor(address) for address in reversed(addresses)}
        assert readings == {address: first.read_sensor(address) for address in addresses}


@pytest.mark.parametrize("address", [2, 1, 3, 247])
def test_demo_stable_sensors(address: int) -> None:
    reader = DemoReader()
    for _ in range(13):
        reader.begin_cycle()
        assert reader.read_sensor(address) == SensorReading(registers=(40, 230))
    reader.close()
    reader.close()


def test_demo_zone_processing() -> None:
    zone = ZoneConfig("237", 2, "Детская и Спальня", True, 35, (6, 5))
    reader = DemoReader()
    expected = [
        (True, {}),
        (False, {}),
        (False, {}),
        (True, {}),
        (True, {}),
        (False, {"6": 128}),
        (False, {"6": 128, "5": 128}),
        (True, {}),
        (False, {"6": 129}),
        (True, {}),
        (True, {"6": 129}),
        (True, {}),
    ]
    state: bool | None = None
    for request, errors in expected:
        reader.begin_cycle()
        readings = {address: reader.read_sensor(address) for address in zone.sensor_addresses}
        result = process_zone(zone, readings, state, 5)
        assert result.humidity_request is request
        assert result.errors == errors
        state = result.next_state
