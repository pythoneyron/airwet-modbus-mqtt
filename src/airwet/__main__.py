import logging
import signal
from threading import Event
from types import FrameType

from airwet.config import ConfigError, load_config
from airwet.demo import DemoReader
from airwet.modbus import ModbusReader
from airwet.mqtt import MqttPublisher
from airwet.polling import run_processing_loop

logger = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = load_config()
    except ConfigError as exc:
        logger.error("%s", exc)
        return 1

    stop_event = Event()

    def request_stop(_signum: int, _frame: FrameType | None) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    sensor_count = sum(len(zone.sensor_addresses) for zone in config.zones)
    logger.info(
        "Airwet starting (mode=%s, zones=%d, sensors=%d, poll_interval=%gs)",
        config.mode,
        len(config.zones),
        sensor_count,
        config.poll_interval_seconds,
    )

    reader: ModbusReader | DemoReader = (
        DemoReader() if config.mode == "demo" else ModbusReader(config.modbus)
    )
    publisher: MqttPublisher | None = None
    try:
        publisher = MqttPublisher(config.mqtt)
        try:
            publisher.start()
        except (RuntimeError, OSError) as exc:
            logger.error("MQTT initialization failed: %s", exc)
            return 1
        run_processing_loop(config, reader, publisher, stop_event)
    finally:
        try:
            reader.close()
        finally:
            if publisher is not None:
                publisher.close()
            logger.info("Airwet stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
