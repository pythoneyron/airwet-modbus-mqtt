from time import monotonic, sleep
from typing import Protocol

from airwet.models import SensorReading, ZoneConfig, ZoneResult, ZoneState
from airwet.processing import process_zone


class PollingSettings(Protocol):
    @property
    def zones(self) -> tuple[ZoneConfig, ...]: ...

    @property
    def hysteresis(self) -> int: ...

    @property
    def poll_interval_seconds(self) -> float: ...


class SensorReader(Protocol):
    def begin_cycle(self) -> None: ...
    def read_sensor(self, address: int) -> SensorReading: ...


class ZonePublisher(Protocol):
    def publish(self, zone: ZoneConfig, result: ZoneResult) -> None: ...


class StopSignal(Protocol):
    def is_set(self) -> bool: ...
    def wait(self, timeout: float) -> bool: ...


class StopFlag:
    """Stop a polling loop in the main thread without acquiring locks in signal handlers."""

    def __init__(self) -> None:
        self._requested = False

    def set(self) -> None:
        self._requested = True

    def is_set(self) -> bool:
        return self._requested

    def wait(self, timeout: float) -> bool:
        deadline = monotonic() + timeout
        while not self._requested:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            sleep(min(remaining, 0.1))
        return self._requested


def poll_once(
    config: PollingSettings,
    reader: SensorReader,
    publisher: ZonePublisher,
    zone_states: dict[str, ZoneState | None],
    stop_event: StopSignal,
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
            previous_state=zone_states.get(zone.id),
            hysteresis=config.hysteresis,
        )
        zone_states[zone.id] = result.next_state
        publisher.publish(zone, result)


def run_polling_loop(
    config: PollingSettings,
    reader: SensorReader,
    publisher: ZonePublisher,
    stop_event: StopSignal,
) -> None:
    """Poll immediately, then wait between complete cycles until stopped."""
    zone_states: dict[str, ZoneState | None] = {}
    while not stop_event.is_set():
        poll_once(config, reader, publisher, zone_states, stop_event)
        if stop_event.is_set():
            break
        stop_event.wait(config.poll_interval_seconds)
