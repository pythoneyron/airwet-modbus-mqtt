import json
import logging

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion, MQTTErrorCode
from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode

from airwet.config import MqttConfig, ZoneConfig
from airwet.processing import ZoneResult

logger = logging.getLogger(__name__)


def build_payload(zone: ZoneConfig, result: ZoneResult) -> dict[str, object]:
    """Build the MQTT message for the current zone state."""
    return {
        "id": zone.id,
        "num": zone.num,
        "name": zone.name,
        "enabled": zone.enabled,
        "humidity": result.humidity,
        "temperature": result.temperature,
        "target": zone.target,
        "humidity_request": result.humidity_request,
        "errors": dict(result.errors),
    }


class MqttPublisher:
    """Publish current zone states using Paho's background network loop."""

    def __init__(self, config: MqttConfig) -> None:
        self._config = config
        self._started = False
        self._ever_connected = False
        self._outage_reported = False
        self._last_publish_error: MQTTErrorCode | None = None

        self._client = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2)
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.max_queued_messages_set(100)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_connect_fail = self._on_connect_fail

    def start(self) -> None:
        if self._started:
            return
        self._ever_connected = False
        self._outage_reported = False
        self._last_publish_error = None
        self._client.connect_async(host=self._config.host, port=self._config.port, keepalive=60)
        self._started = True
        rc = self._client.loop_start()
        if rc != mqtt.MQTT_ERR_SUCCESS:
            self._started = False
            logger.warning("MQTT network loop could not start: %s", mqtt.error_string(rc))

    def publish(self, zone: ZoneConfig, result: ZoneResult) -> None:
        if not self._client.is_connected():
            return

        topic = f"{self._config.topic}/{zone.id}"
        payload = json.dumps(build_payload(zone, result), ensure_ascii=False)
        try:
            rc = self._client.publish(topic, payload, qos=1, retain=False).rc
        except OSError as exc:
            rc = mqtt.MQTT_ERR_ERRNO
            detail = str(exc)
        else:
            detail = mqtt.error_string(rc)

        if rc == mqtt.MQTT_ERR_SUCCESS:
            self._last_publish_error = None
        elif rc != self._last_publish_error:
            self._last_publish_error = rc
            if rc == mqtt.MQTT_ERR_QUEUE_SIZE:
                logger.error("MQTT queue full for topic=%s", topic)
            else:
                logger.warning("MQTT publish failed for topic=%s: %s", topic, detail)

    def close(self) -> None:
        if not self._started:
            return
        self._started = False
        try:
            self._client.disconnect()
        except OSError as exc:
            logger.warning("MQTT disconnect failed: %s", exc)
        finally:
            self._client.loop_stop()
        logger.info("MQTT client stopped")

    def _on_connect(
        self,
        _client: mqtt.Client,
        _userdata: object,
        _flags: mqtt.ConnectFlags,
        reason_code: ReasonCode,
        _properties: Properties | None,
    ) -> None:
        if not self._started:
            return
        if reason_code.is_failure:
            self._report_connection_failure("MQTT broker refused connection: %s", reason_code)
            return

        if self._ever_connected:
            logger.info("MQTT connection restored")
        else:
            logger.info("MQTT connected to %s:%d", self._config.host, self._config.port)
        self._ever_connected = True
        self._outage_reported = False
        self._last_publish_error = None

    def _on_disconnect(
        self,
        _client: mqtt.Client,
        _userdata: object,
        _flags: mqtt.DisconnectFlags,
        reason_code: ReasonCode,
        _properties: Properties | None,
    ) -> None:
        self._report_connection_failure("MQTT connection lost: %s", reason_code)

    def _on_connect_fail(self, _client: mqtt.Client, _userdata: object) -> None:
        if self._ever_connected:
            self._report_connection_failure("MQTT reconnection attempt failed")
        else:
            self._report_connection_failure("MQTT broker unavailable at startup")

    def _report_connection_failure(self, message: str, *args: object) -> None:
        if not self._started:
            return
        if self._outage_reported:
            logger.debug(message, *args)
        else:
            self._outage_reported = True
            logger.warning(message, *args)
