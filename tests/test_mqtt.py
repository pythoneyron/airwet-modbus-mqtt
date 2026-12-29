import json
from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import MagicMock, patch

import paho.mqtt.client as mqtt
import pytest

from airwet.config import MqttConfig
from airwet.models import ZoneConfig, ZoneResult, ZoneState
from airwet.mqtt import MqttPublisher

ZONE = ZoneConfig("west", 7, "Запад", True, 48, (6, 5))
CURRENT = ZoneResult(43, 0.0, True, ZoneState(True), {})


@pytest.fixture
def connection() -> Iterator[tuple[MqttPublisher, MagicMock]]:
    with patch("airwet.mqtt.mqtt.Client", autospec=True) as factory:
        client = factory.return_value
        client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
        client.is_connected.return_value = True
        client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
        publisher = MqttPublisher(MqttConfig(host="broker", port=1884, topic="plant/zones"))
        publisher.start()
        try:
            yield publisher, client
        finally:
            publisher.close()


@pytest.mark.parametrize(
    ("enabled", "result"),
    [
        (True, CURRENT),
        (False, ZoneResult(None, None, False, None, {"6": 128, "5": 129})),
    ],
)
def test_message_contract(
    connection: tuple[MqttPublisher, MagicMock], enabled: bool, result: ZoneResult
) -> None:
    publisher, client = connection
    publisher.publish(replace(ZONE, enabled=enabled), result)
    topic, payload = client.publish.call_args.args
    assert topic == "plant/zones/west"
    assert client.publish.call_args.kwargs == {"qos": 1, "retain": False}
    message = json.loads(payload)
    assert message == {
        "id": "west",
        "num": 7,
        "name": "Запад",
        "enabled": enabled,
        "target": 48,
        "humidity": result.humidity,
        "temperature": result.temperature,
        "humidity_request": result.humidity_request,
        "errors": result.errors,
    }
    assert message["enabled"] is enabled
    assert message["humidity_request"] is result.humidity_request


def test_offline_messages_are_skipped_then_publication_resumes(
    connection: tuple[MqttPublisher, MagicMock],
) -> None:
    publisher, client = connection
    client.connect_async.assert_called_once_with(host="broker", port=1884, keepalive=60)
    client.loop_start.assert_called_once()
    client.is_connected.return_value = False
    publisher.publish(ZONE, ZoneResult(None, None, False, None, {"5": 128}))
    client.publish.assert_not_called()
    client.is_connected.return_value = True
    publisher.publish(ZONE, CURRENT)
    client.publish.assert_called_once()
    assert json.loads(client.publish.call_args.args[1])["humidity"] == 43


def test_send_error_does_not_stop_future_updates(
    connection: tuple[MqttPublisher, MagicMock],
) -> None:
    publisher, client = connection
    client.publish.side_effect = OSError("disconnected")
    publisher.publish(ZONE, CURRENT)
    client.publish.side_effect = None
    publisher.publish(ZONE, CURRENT)
    assert client.publish.call_count == 2
