import json
import signal
from collections.abc import Iterator
from dataclasses import replace
from threading import Event
from typing import Literal, cast
from unittest.mock import MagicMock, call, patch

import paho.mqtt.client as mqtt
import pytest

from airwet.__main__ import main
from airwet.config import AppConfig, ConfigError, parse_config
from airwet.models import SensorReading, ZoneConfig, ZoneResult, ZoneState
from airwet.mqtt import MqttPublisher
from airwet.polling import StopFlag, poll_once, run_processing_loop


@pytest.fixture
def config(raw_config: dict[str, object]) -> AppConfig:
    return parse_config(raw_config, env={"APP_MODE": "demo"})


def test_poll_once_reads_and_publishes_zones_in_order(config: AppConfig) -> None:
    io = MagicMock()
    io.reader.read_sensor.side_effect = [
        SensorReading(registers=(30, 220)),
        SensorReading(error=128),
        SensorReading(registers=(0, 240)),
    ]
    states: dict[str, ZoneState | None] = {zone.id: ZoneState(True) for zone in config.zones}

    def check_state(zone: ZoneConfig, result: ZoneResult) -> None:
        assert states[zone.id] is result.next_state

    io.publisher.publish.side_effect = check_state
    poll_once(config, io.reader, io.publisher, states, Event())

    assert io.mock_calls == [
        call.reader.begin_cycle(),
        call.reader.read_sensor(2),
        call.publisher.publish(config.zones[0], ZoneResult(30, 22.0, False, None, {})),
        call.reader.read_sensor(6),
        call.reader.read_sensor(5),
        call.publisher.publish(
            config.zones[1], ZoneResult(None, None, False, None, {"6": 128, "5": 129})
        ),
    ]
    assert states == {zone.id: None for zone in config.zones}


def test_third_zone_uses_all_sensors_and_configured_thresholds(
    raw_config: dict[str, object],
) -> None:
    raw_config["hysteresis"] = 3
    zones = cast(dict[str, object], raw_config["zones"])
    zones["west"] = {
        "settings": {
            "name": "Запад",
            "num": 3,
            "hum": {"control": {"active": True, "set": 48}},
            "devs": {f"s{addr}": {"addr": addr, "type": "s"} for addr in (11, 12, 13)},
        }
    }
    config = parse_config(raw_config, env={"APP_MODE": "demo"})
    normal = SensorReading(registers=(30, 240))
    readings = dict.fromkeys((2, 5, 11, 12), normal)
    reader = MagicMock()
    reader.read_sensor.side_effect = readings.__getitem__
    states: dict[str, ZoneState | None] = {}

    # Sensor 13 supplies both extremes, then fails together with sensor 12.
    steps = [
        (normal, SensorReading(registers=(48, 180)), 48, 18.0, False, {}),
        (normal, SensorReading(registers=(46, 180)), 46, 18.0, False, {}),
        (normal, SensorReading(registers=(45, 180)), 45, 18.0, True, {}),
        (normal, SensorReading(registers=(48, 180)), 48, 18.0, False, {}),
        (
            SensorReading(error=129),
            SensorReading(error=128),
            None,
            None,
            False,
            {"12": 129, "13": 128},
        ),
        (
            SensorReading(error=129),
            SensorReading(registers=(46, 180)),
            None,
            18.0,
            False,
            {"12": 129},
        ),
        (normal, SensorReading(registers=(46, 180)), 46, 18.0, True, {}),
    ]
    with patch("airwet.mqtt.mqtt.Client", autospec=True) as factory:
        client = factory.return_value
        client.is_connected.return_value = True
        client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
        client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
        publisher = MqttPublisher(config.mqtt)
        publisher.start()

        for index, (reading_12, reading_13, humidity, temperature, request, errors) in enumerate(
            steps
        ):
            readings[6] = SensorReading(registers=(40 if index == 0 else 38, 240))
            readings[12], readings[13] = reading_12, reading_13
            client.publish.reset_mock()
            reader.reset_mock()
            poll_once(config, reader, publisher, states, Event())

            assert reader.read_sensor.call_args_list == [call(a) for a in (2, 6, 5, 11, 12, 13)]
            publications = [
                (c.args[0], json.loads(c.args[1])) for c in client.publish.call_args_list
            ]
            assert [topic for topic, _ in publications] == [
                "airwet/zones/north",
                "airwet/zones/bedroom-2",
                "airwet/zones/west",
            ]
            assert publications[0][1]["humidity_request"] is False
            assert publications[1][1]["humidity_request"] is False
            message = publications[2][1]
            assert message == {
                "id": "west",
                "num": 3,
                "name": "Запад",
                "enabled": True,
                "target": 48,
                "humidity": humidity,
                "temperature": temperature,
                "humidity_request": request,
                "errors": errors,
            }
            assert message["humidity_request"] is request
        publisher.close()


def test_loop_preserves_independent_states_while_mqtt_is_offline(
    raw_config: dict[str, object],
) -> None:
    raw_config["poll_interval"] = 375
    config = parse_config(raw_config, env={"APP_MODE": "demo"})
    config = config.model_copy(
        update={"zones": tuple(replace(zone, enabled=True, target=35) for zone in config.zones)}
    )
    reader = MagicMock()
    reader.read_sensor.side_effect = [
        SensorReading(registers=(35, 220)),
        SensorReading(registers=(35, 220)),
        SensorReading(registers=(28, 240)),
        SensorReading(registers=(32, 220)),
        SensorReading(registers=(32, 900)),
        SensorReading(registers=(28, 240)),
        SensorReading(registers=(32, 220)),
        SensorReading(registers=(32, 900)),
        SensorReading(registers=(28, 240)),
        SensorReading(registers=(32, 220)),
        SensorReading(registers=(32, 220)),
        SensorReading(registers=(28, 240)),
        SensorReading(registers=(32, 220)),
        SensorReading(registers=(34, 220)),
        SensorReading(registers=(28, 240)),
    ]
    stop_event = Event()

    with patch("airwet.mqtt.mqtt.Client", autospec=True) as factory:
        client = factory.return_value
        client.is_connected.return_value = False
        client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
        client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
        publisher = MqttPublisher(config.mqtt)
        publisher.start()

        def wait(_interval: float) -> bool:
            completed = reader.begin_cycle.call_count
            if completed <= 4:
                client.publish.assert_not_called()
                if completed == 4:
                    client.is_connected.return_value = True
            else:
                stop_event.set()
            return stop_event.is_set()

        with patch.object(stop_event, "wait", side_effect=wait) as wait_mock:
            run_processing_loop(config, reader, publisher, stop_event)
        publisher.close()

        assert wait_mock.call_args_list == [call(0.375)] * 5
        assert reader.begin_cycle.call_count == 5
        assert reader.read_sensor.call_args_list == [call(2), call(6), call(5)] * 5
        assert client.publish.call_count == 2
        first, second = [json.loads(c.args[1]) for c in client.publish.call_args_list]
        assert (first["id"], first["humidity"], first["humidity_request"]) == ("north", 32, False)
        assert (second["id"], second["humidity"], second["humidity_request"]) == (
            "bedroom-2",
            34,
            True,
        )
        assert first["errors"] == second["errors"] == {}


def test_already_stopped_does_not_begin_cycle(config: AppConfig) -> None:
    io = MagicMock()
    stop_event = Event()
    stop_event.set()
    poll_once(config, io.reader, io.publisher, {}, stop_event)
    run_processing_loop(config, io.reader, io.publisher, stop_event)
    assert io.mock_calls == []


@pytest.mark.parametrize(
    ("stop_at", "addresses", "published"), [(2, (2,), 0), (6, (2, 6), 1), (5, (2, 6, 5), 1)]
)
def test_shutdown_during_reading(
    config: AppConfig, stop_at: int, addresses: tuple[int, ...], published: int
) -> None:
    reader = MagicMock()
    publisher = MagicMock()
    stop_event = Event()

    def read_sensor(address: int) -> SensorReading:
        if address == stop_at:
            stop_event.set()
        return SensorReading(registers=(30, 220))

    reader.read_sensor.side_effect = read_sensor
    with patch.object(stop_event, "wait") as wait:
        run_processing_loop(config, reader, publisher, stop_event)
    reader.begin_cycle.assert_called_once_with()
    assert reader.read_sensor.call_args_list == [call(address) for address in addresses]
    assert publisher.publish.call_count == published
    wait.assert_not_called()


def test_shutdown_during_begin_cycle(config: AppConfig) -> None:
    io = MagicMock()
    stop_event = Event()
    io.reader.begin_cycle.side_effect = stop_event.set
    states: dict[str, ZoneState | None] = {}
    poll_once(config, io.reader, io.publisher, states, stop_event)
    assert io.mock_calls == [call.reader.begin_cycle()]
    assert states == {}


def test_shutdown_between_zones(config: AppConfig) -> None:
    io = MagicMock()
    stop_event = Event()
    io.reader.read_sensor.return_value = SensorReading(registers=(30, 220))
    io.publisher.publish.side_effect = lambda *_args: stop_event.set()
    poll_once(config, io.reader, io.publisher, {}, stop_event)
    io.reader.read_sensor.assert_called_once_with(2)
    io.publisher.publish.assert_called_once()


def test_stop_flag_waits_until_deadline() -> None:
    now = 0.0

    def advance(seconds: float) -> None:
        nonlocal now
        assert 0 < seconds <= 0.1
        now += seconds

    with (
        patch("airwet.polling.monotonic", side_effect=lambda: now),
        patch("airwet.polling.sleep", side_effect=advance),
    ):
        assert StopFlag().wait(0.25) is False
    assert now == pytest.approx(0.25)


def test_stop_flag_interrupts_long_wait() -> None:
    flag = StopFlag()
    with patch("airwet.polling.sleep", side_effect=lambda _seconds: flag.set()) as sleep:
        assert flag.wait(3600)
    sleep.assert_called_once_with(0.1)
    assert flag.is_set()


@pytest.fixture
def app_dependencies(config: AppConfig) -> Iterator[MagicMock]:
    deps = MagicMock()
    deps.load_config.return_value = config
    with (
        patch.multiple(
            "airwet.__main__",
            load_config=deps.load_config,
            DemoReader=deps.DemoReader,
            ModbusReader=deps.ModbusReader,
            MqttPublisher=deps.MqttPublisher,
            run_processing_loop=deps.run_processing_loop,
        ),
        patch("airwet.__main__.signal.signal", deps.register_signal),
    ):
        yield deps


@pytest.mark.parametrize("mode", ["demo", "rtu"])
def test_main_selects_reader_and_closes_components(
    config: AppConfig, app_dependencies: MagicMock, mode: Literal["demo", "rtu"]
) -> None:
    deps = app_dependencies
    config = config.model_copy(update={"mode": mode})
    deps.load_config.return_value = config

    def stop_loop(_config: AppConfig, _reader: object, _publisher: object, event: StopFlag) -> None:
        assert not event.is_set()
        handlers = dict(c.args for c in deps.register_signal.call_args_list)
        assert set(handlers) == {signal.SIGINT, signal.SIGTERM}
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        assert event.is_set()

    deps.run_processing_loop.side_effect = stop_loop
    assert main() == 0
    deps.load_config.assert_called_once_with()
    if mode == "demo":
        deps.DemoReader.assert_called_once_with()
        deps.ModbusReader.assert_not_called()
        reader = deps.DemoReader.return_value
    else:
        deps.ModbusReader.assert_called_once_with(config.modbus)
        deps.DemoReader.assert_not_called()
        reader = deps.ModbusReader.return_value
    deps.MqttPublisher.assert_called_once_with(config.mqtt)
    deps.MqttPublisher.return_value.start.assert_called_once_with()
    deps.run_processing_loop.assert_called_once()
    assert deps.run_processing_loop.call_args.args[:3] == (
        config,
        reader,
        deps.MqttPublisher.return_value,
    )
    reader.close.assert_called_once_with()
    deps.MqttPublisher.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("error", [RuntimeError, OSError])
def test_main_mqtt_start_failure_closes_components(
    app_dependencies: MagicMock, error: type[Exception]
) -> None:
    deps = app_dependencies
    deps.MqttPublisher.return_value.start.side_effect = error
    assert main() == 1
    deps.run_processing_loop.assert_not_called()
    deps.DemoReader.return_value.close.assert_called_once_with()
    deps.MqttPublisher.return_value.close.assert_called_once_with()


@pytest.mark.parametrize(
    "failure", ["processing", "reader_close", "publisher_close", "publisher_init"]
)
def test_main_cleanup_after_unexpected_error(app_dependencies: MagicMock, failure: str) -> None:
    deps = app_dependencies
    failing_method = {
        "processing": deps.run_processing_loop,
        "reader_close": deps.DemoReader.return_value.close,
        "publisher_close": deps.MqttPublisher.return_value.close,
        "publisher_init": deps.MqttPublisher,
    }[failure]
    failing_method.side_effect = ValueError("unexpected failure")
    with pytest.raises(ValueError, match="unexpected failure"):
        main()
    deps.DemoReader.return_value.close.assert_called_once_with()
    if failure != "publisher_init":
        deps.MqttPublisher.return_value.close.assert_called_once_with()


def test_main_invalid_config_does_not_initialize_clients(app_dependencies: MagicMock) -> None:
    deps = app_dependencies
    deps.load_config.side_effect = ConfigError("invalid configuration")
    assert main() == 1
    assert deps.mock_calls == [call.load_config()]
