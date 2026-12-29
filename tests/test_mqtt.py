import json
import logging
from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import MagicMock, call, patch

import paho.mqtt.client as mqtt
import pytest
from paho.mqtt.enums import CallbackAPIVersion, MQTTErrorCode
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from airwet.config import MqttConfig, ZoneConfig
from airwet.mqtt import MqttPublisher, build_payload
from airwet.processing import ZoneResult

_CONFIG = MqttConfig(host="broker.test", port=1884, topic="custom/zones")
_ZONE = ZoneConfig("237", 2, "Детская и Спальня", True, 35, (6, 5))


@pytest.fixture
def client_factory() -> Iterator[MagicMock]:
    with patch("airwet.mqtt.mqtt.Client", autospec=True) as factory:
        client = factory.return_value
        client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
        client.disconnect.return_value = mqtt.MQTT_ERR_NO_CONN
        client.is_connected.return_value = False
        client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
        yield factory


@pytest.fixture
def publisher(client_factory: MagicMock) -> MqttPublisher:
    publisher = MqttPublisher(_CONFIG)
    publisher.start()
    return publisher


@pytest.fixture
def result() -> ZoneResult:
    return ZoneResult(32, 22.0, True, True, {})


def _connect(client: MagicMock, reason: str = "Success") -> None:
    client.on_connect(
        client,
        None,
        mqtt.ConnectFlags(False),
        ReasonCode(PacketTypes.CONNACK, aName=reason),
        None,
    )


def _disconnect(client: MagicMock, reason: str = "Unspecified error") -> None:
    client.on_disconnect(
        client,
        None,
        mqtt.DisconnectFlags(False),
        ReasonCode(PacketTypes.DISCONNECT, aName=reason),
        None,
    )


@pytest.mark.parametrize(
    ("enabled", "result", "measurements"),
    [
        (
            True,
            ZoneResult(32, 22.0, True, True, {}),
            {"humidity": 32, "temperature": 22.0, "humidity_request": True, "errors": {}},
        ),
        (
            False,
            ZoneResult(None, None, False, None, {"6": 128, "5": 129}),
            {
                "humidity": None,
                "temperature": None,
                "humidity_request": False,
                "errors": {"6": 128, "5": 129},
            },
        ),
        (
            True,
            ZoneResult(None, 0.0, False, None, {"6": 129}),
            {"humidity": None, "temperature": 0.0, "humidity_request": False, "errors": {"6": 129}},
        ),
    ],
)
def test_build_payload(enabled: bool, result: ZoneResult, measurements: dict[str, object]) -> None:
    payload = build_payload(replace(_ZONE, enabled=enabled), result)
    assert payload == {
        "id": "237",
        "num": 2,
        "name": "Детская и Спальня",
        "enabled": enabled,
        "target": 35,
        **measurements,
    }
    assert payload["errors"] is not result.errors


def test_client_settings(publisher: MqttPublisher, client_factory: MagicMock) -> None:
    client = client_factory.return_value
    publisher.start()
    client_factory.assert_called_once_with(callback_api_version=CallbackAPIVersion.VERSION2)
    client.reconnect_delay_set.assert_called_once_with(min_delay=1, max_delay=30)
    client.max_queued_messages_set.assert_called_once_with(100)
    client.connect_async.assert_called_once_with(host="broker.test", port=1884, keepalive=60)
    client.loop_start.assert_called_once_with()
    assert callable(client.on_connect)
    assert callable(client.on_disconnect)
    assert callable(client.on_connect_fail)


@pytest.mark.parametrize(
    "result",
    [ZoneResult(32, 22.0, True, True, {}), ZoneResult(None, None, False, None, {"6": 128})],
)
def test_publish_serializes_payload(
    publisher: MqttPublisher, client_factory: MagicMock, result: ZoneResult
) -> None:
    client = client_factory.return_value
    client.is_connected.return_value = True
    publisher.publish(_ZONE, result)
    args, kwargs = client.publish.call_args
    topic, payload = args
    assert topic == "custom/zones/237"
    assert kwargs == {"qos": 1, "retain": False}
    assert json.loads(payload) == build_payload(_ZONE, result)
    assert "Детская и Спальня" in payload
    if result.humidity is None:
        assert '"humidity": null' in payload
        assert '"temperature": null' in payload
    client.is_connected.assert_called_once_with()
    client.publish.return_value.wait_for_publish.assert_not_called()


def test_startup_offline_skips_messages_and_recovers(
    publisher: MqttPublisher,
    client_factory: MagicMock,
    result: ZoneResult,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = client_factory.return_value
    caplog.set_level(logging.DEBUG, logger="airwet.mqtt")
    for _ in range(4):
        client.on_connect_fail(client, None)
        publisher.publish(_ZONE, result)
        publisher.publish(replace(_ZONE, id="236"), result)
    client.publish.assert_not_called()
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        "MQTT broker unavailable at startup"
    ]

    client.is_connected.return_value = True
    _connect(client)
    current = ZoneResult(39, 24.0, False, False, {})
    publisher.publish(_ZONE, current)
    client.publish.assert_called_once()
    assert json.loads(client.publish.call_args.args[1]) == build_payload(_ZONE, current)
    assert "MQTT connected to broker.test:1884" in caplog.messages


def test_reconnection_logs_state_changes(
    publisher: MqttPublisher,
    client_factory: MagicMock,
    result: ZoneResult,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = client_factory.return_value
    caplog.set_level(logging.DEBUG, logger="airwet.mqtt")
    client.is_connected.return_value = True
    _connect(client)
    publisher.publish(_ZONE, result)

    client.is_connected.return_value = False
    _disconnect(client)
    for _ in range(4):
        client.on_connect_fail(client, None)
        publisher.publish(_ZONE, result)
    assert client.publish.call_count == 1

    client.is_connected.return_value = True
    _connect(client)
    current = ZoneResult(35, 22.0, False, False, {})
    publisher.publish(_ZONE, current)
    assert client.publish.call_count == 2
    assert json.loads(client.publish.call_args.args[1]) == build_payload(_ZONE, current)
    client.connect_async.assert_called_once()
    client.loop_start.assert_called_once()
    client_factory.assert_called_once()

    client.is_connected.return_value = False
    _disconnect(client)
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        "MQTT connection lost: Unspecified error",
        "MQTT connection lost: Unspecified error",
    ]
    assert "MQTT connection restored" in caplog.messages


def test_broker_refuses_connection(
    publisher: MqttPublisher,
    client_factory: MagicMock,
    result: ZoneResult,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = client_factory.return_value
    for _ in range(3):
        _connect(client, "Not authorized")
        _disconnect(client)
        publisher.publish(_ZONE, result)
    client.publish.assert_not_called()
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        "MQTT broker refused connection: Not authorized"
    ]


@pytest.mark.parametrize(
    ("rc", "level", "message"),
    [
        (mqtt.MQTT_ERR_NO_CONN, logging.WARNING, "MQTT publish failed"),
        (mqtt.MQTT_ERR_CONN_LOST, logging.WARNING, "MQTT publish failed"),
        (mqtt.MQTT_ERR_QUEUE_SIZE, logging.ERROR, "MQTT queue full"),
    ],
)
def test_publish_failure(
    publisher: MqttPublisher,
    client_factory: MagicMock,
    result: ZoneResult,
    caplog: pytest.LogCaptureFixture,
    rc: MQTTErrorCode,
    level: int,
    message: str,
) -> None:
    client = client_factory.return_value
    client.is_connected.return_value = True
    client.publish.return_value.rc = rc
    publisher.publish(_ZONE, result)
    publisher.publish(replace(_ZONE, id="236"), result)
    failures = [r for r in caplog.records if r.levelno == level]
    assert len(failures) == 1
    assert message in failures[0].message

    client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
    publisher.publish(_ZONE, result)
    client.publish.return_value.rc = rc
    publisher.publish(_ZONE, result)
    assert len([r for r in caplog.records if r.levelno == level]) == 2
    assert result == ZoneResult(32, 22.0, True, True, {})
    client.publish.return_value.wait_for_publish.assert_not_called()


def test_publish_oserror_and_programming_error(
    publisher: MqttPublisher,
    client_factory: MagicMock,
    result: ZoneResult,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = client_factory.return_value
    client.is_connected.return_value = True
    client.publish.side_effect = OSError("broken pipe")
    publisher.publish(_ZONE, result)
    publisher.publish(_ZONE, result)
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        "MQTT publish failed for topic=custom/zones/237: broken pipe"
    ]
    client.publish.side_effect = ValueError
    with pytest.raises(ValueError):
        publisher.publish(_ZONE, result)


@pytest.mark.parametrize("connected", [True, False])
def test_close_is_idempotent(
    publisher: MqttPublisher,
    client_factory: MagicMock,
    caplog: pytest.LogCaptureFixture,
    connected: bool,
) -> None:
    client = client_factory.return_value
    caplog.set_level(logging.INFO, logger="airwet.mqtt")
    client.is_connected.return_value = connected
    if connected:
        _connect(client)
        client.disconnect.side_effect = lambda: _disconnect(client, "Normal disconnection")

    publisher.close()
    publisher.close()
    messages_after_close = caplog.messages.copy()
    _connect(client)
    client.on_connect_fail(client, None)
    assert caplog.messages == messages_after_close
    assert client.method_calls[-2:] == [call.disconnect(), call.loop_stop()]
    client.disconnect.assert_called_once_with()
    client.loop_stop.assert_called_once_with()
    assert caplog.messages.count("MQTT client stopped") == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_close_stops_loop_after_disconnect_error(
    publisher: MqttPublisher, client_factory: MagicMock
) -> None:
    client = client_factory.return_value
    client.disconnect.side_effect = OSError
    publisher.close()
    client.loop_stop.assert_called_once_with()


def test_loop_start_failure(client_factory: MagicMock) -> None:
    client = client_factory.return_value
    client.loop_start.return_value = mqtt.MQTT_ERR_INVAL
    publisher = MqttPublisher(_CONFIG)
    with pytest.raises(RuntimeError, match="MQTT network loop could not start"):
        publisher.start()
    publisher.close()
    client.disconnect.assert_called_once_with()
    client.loop_stop.assert_called_once_with()
