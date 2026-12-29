from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call, patch

import pytest

from airwet.models import SensorReading, ZoneConfig
from airwet.polling import StopFlag, poll_once, run_polling_loop

NORTH = ZoneConfig("north", 1, "Север", False, 48, (2,))
EAST = ZoneConfig("east", 2, "Восток", True, 48, (6, 5))
WEST = ZoneConfig("west", 3, "Запад", True, 48, (11, 12, 13))
SETTINGS = SimpleNamespace(zones=(NORTH, EAST, WEST), hysteresis=3, poll_interval_seconds=0.375)


def test_polling_is_sequential_and_publishes_each_completed_zone() -> None:
    io = MagicMock()
    io.reader.read_sensor.return_value = SensorReading(registers=(30, 220))
    poll_once(SETTINGS, io.reader, io.publisher, {}, Event())
    assert io.mock_calls == [
        call.reader.begin_cycle(),
        call.reader.read_sensor(2),
        call.publisher.publish(NORTH, ANY),
        call.reader.read_sensor(6),
        call.reader.read_sensor(5),
        call.publisher.publish(EAST, ANY),
        call.reader.read_sensor(11),
        call.reader.read_sensor(12),
        call.reader.read_sensor(13),
        call.publisher.publish(WEST, ANY),
    ]


def test_per_zone_hysteresis_and_poll_interval() -> None:
    reader = MagicMock()
    publisher = MagicMock()
    stop = Event()
    # At 46% the two enabled zones have different requests because only west reached 48%.
    zone_peaks = [(30, 48), (46, 46), (46, 45)]
    reader.read_sensor.side_effect = [
        SensorReading(registers=(humidity, 220))
        for east, west in zone_peaks
        for humidity in (30, east, 30, 30, 30, west)
    ]

    def wait(seconds: float) -> bool:
        assert seconds == 0.375
        if reader.begin_cycle.call_count == len(zone_peaks):
            stop.set()
        return stop.is_set()

    with patch.object(stop, "wait", side_effect=wait):
        run_polling_loop(SETTINGS, reader, publisher, stop)
    requests: dict[str, list[bool]] = {zone.id: [] for zone in SETTINGS.zones}
    for publication in publisher.publish.call_args_list:
        zone, result = publication.args
        requests[zone.id].append(result.humidity_request)
    assert requests["east"] == [True, True, True]
    assert requests["west"] == [False, False, True]


def test_shutdown_mid_zone_skips_partial_result() -> None:
    stop = Event()
    reader = MagicMock()
    publisher = MagicMock()

    def read(address: int) -> SensorReading:
        if address == 6:
            stop.set()
        return SensorReading(registers=(32, 220))

    reader.read_sensor.side_effect = read
    poll_once(SETTINGS, reader, publisher, {}, stop)
    assert reader.read_sensor.call_args_list == [call(2), call(6)]
    publisher.publish.assert_called_once_with(NORTH, ANY)


@pytest.mark.parametrize("interrupt", [False, True])
def test_wait_stops_at_deadline_or_on_signal(interrupt: bool) -> None:
    flag = StopFlag()
    now = 0.0

    def advance(seconds: float) -> None:
        nonlocal now
        assert 0 < seconds <= 0.1
        now += seconds
        if interrupt:
            flag.set()

    with (
        patch("airwet.polling.monotonic", side_effect=lambda: now),
        patch("airwet.polling.sleep", side_effect=advance),
    ):
        assert flag.wait(0.25) is interrupt
    assert now == pytest.approx(0.1 if interrupt else 0.25)
