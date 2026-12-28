from threading import Event

from airwet.config import AppConfig
from airwet.demo import DemoReader
from airwet.modbus import ModbusReader
from airwet.mqtt import MqttPublisher
from airwet.processing import SensorReading, process_zone


def poll_once(
    config: AppConfig,
    reader: ModbusReader | DemoReader,
    publisher: MqttPublisher,
    states: dict[str, bool | None],
    stop_event: Event,
) -> None:
    """Read each zone sequentially and publish its complete current state."""
    if stop_event.is_set():
        return
    reader.begin_cycle()

    for zone in config.zones:
        readings: dict[int, SensorReading] = {}
        for address in zone.sensor_addresses:
            if stop_event.is_set():
                return
            readings[address] = reader.read_sensor(address)
        if stop_event.is_set():
            return

        result = process_zone(
            zone=zone,
            readings=readings,
            previous_state=states.get(zone.id),
            hysteresis=config.hysteresis,
        )
        states[zone.id] = result.next_state
        publisher.publish(zone, result)


def run_processing_loop(
    config: AppConfig,
    reader: ModbusReader | DemoReader,
    publisher: MqttPublisher,
    stop_event: Event,
) -> None:
    """Poll immediately, then wait between complete cycles until stopped."""
    states: dict[str, bool | None] = {}
    while not stop_event.is_set():
        poll_once(config, reader, publisher, states, stop_event)
        if stop_event.is_set():
            break
        stop_event.wait(config.poll_interval_seconds)
