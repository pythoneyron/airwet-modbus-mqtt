from pathlib import Path
from threading import Event
from unittest.mock import MagicMock

from airwet.config import load_config
from airwet.demo import DemoReader
from airwet.models import SensorReading, ZoneResult, ZoneState
from airwet.polling import poll_once


def test_demo_reads_are_stable_and_scenario_repeats() -> None:
    first = DemoReader()
    second = DemoReader()
    addresses = (2, 6, 5, 1, 3, 247)
    for step in range(1, 14):
        first.begin_cycle()
        second.begin_cycle()
        readings = {address: first.read_sensor(address) for address in addresses}
        assert readings == {address: second.read_sensor(address) for address in reversed(addresses)}
        assert readings == {address: first.read_sensor(address) for address in addresses}
        assert all(
            readings[address] == SensorReading(registers=(40, 230)) for address in (2, 1, 3, 247)
        )
        if step in (1, 13):
            assert readings[6] == SensorReading(registers=(30, 220))
            assert readings[5] == SensorReading(registers=(32, 240))
    first.close()
    second.close()


def test_demo_zone_processing() -> None:
    config = load_config(
        Path(__file__).resolve().parents[1] / "input.example.json", env={"APP_MODE": "demo"}
    )
    reader = DemoReader()
    publisher = MagicMock()
    expected = [
        (32, 22.0, True, {}),
        (35, 22.0, False, {}),
        (32, 22.0, False, {}),
        (30, 22.0, True, {}),
        (34, 22.0, True, {}),
        (None, None, False, {"6": 128}),
        (None, None, False, {"6": 128, "5": 128}),
        (32, 22.0, True, {}),
        (None, 22.0, False, {"6": 129}),
        (32, 22.0, True, {}),
        (32, 24.0, True, {"6": 129}),
        (32, 22.0, True, {}),
    ]
    states: dict[str, ZoneState | None] = {}
    for step, snapshot in enumerate(expected, start=1):
        publisher.reset_mock()
        poll_once(config, reader, publisher, states, Event())
        assert publisher.publish.call_count == 2
        first, second = [call.args for call in publisher.publish.call_args_list]
        assert (first[0].id, second[0].id) == ("236", "237")
        assert first[1] == ZoneResult(40, 23.0, False, ZoneState(False), {})
        result = second[1]
        actual = result.humidity, result.temperature, result.humidity_request, result.errors
        assert actual == snapshot, f"demo step {step}"
