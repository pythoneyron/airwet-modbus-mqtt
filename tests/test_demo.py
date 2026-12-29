from pathlib import Path

from airwet.config import MqttConfig, load_config
from airwet.demo import DemoReader
from airwet.models import SensorReading


def test_example_matches_quick_start() -> None:
    path = Path(__file__).resolve().parents[1] / "input.example.json"
    config = load_config(path, env={"APP_MODE": "demo"})
    assert config.mqtt == MqttConfig(host="mosquitto", port=1883, topic="airwet/zones")
    # The subscriber in the README requests 15 messages from one zone in 45 seconds.
    assert 15 * config.poll_interval_seconds < 45
    zone = next(zone for zone in config.zones if zone.id == "237")
    assert zone.enabled and zone.sensor_addresses == (6, 5)
    assert (zone.target, config.hysteresis) == (35, 5)


def test_demo_repeats_the_documented_failures_and_recovery() -> None:
    reader = DemoReader()
    cycles = []
    for _ in range(13):
        reader.begin_cycle()
        cycles.append((reader.read_sensor(6), reader.read_sensor(5)))
    assert cycles[0] == cycles[12] == (SensorReading((30, 220)), SensorReading((32, 240)))
    assert [pair[0].registers for pair in cycles[1:4]] == [(35, 220), (32, 220), (30, 220)]
    assert cycles[5] == (SensorReading(error=128), SensorReading((28, 240)))
    assert cycles[6] == (SensorReading(error=128), SensorReading(error=128))
    assert cycles[7] == (SensorReading((32, 220)), SensorReading((28, 240)))
    assert cycles[8][0] == SensorReading((100, 220))
    assert cycles[10][0] == SensorReading((32, 900))
