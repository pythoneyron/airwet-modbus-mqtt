import struct
from collections.abc import Iterator
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, call, patch

import pytest
from pymodbus.client import ModbusSerialClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from pymodbus.pdu import ExceptionResponse
from pymodbus.pdu.register_message import ReadHoldingRegistersResponse, ReadInputRegistersResponse
from serial import SerialException, SerialTimeoutException  # type: ignore[import-untyped]

from airwet.config import ModbusConfig, parse_config
from airwet.modbus import ModbusReader
from airwet.models import SensorReading

_CONFIG = ModbusConfig(
    port="/dev/ttyUSB0", baudRate=9600, dataBits=8, parity="even", stopBits=2, timeout=500
)


@pytest.fixture
def client_factory() -> Iterator[MagicMock]:
    with patch("airwet.modbus.ModbusSerialClient", autospec=True) as factory:
        client = factory.return_value
        client.connected = False
        client.is_socket_open.return_value = False
        client.connect.return_value = True
        yield factory


@pytest.fixture
def reader(client_factory: MagicMock) -> ModbusReader:
    reader = ModbusReader(_CONFIG)
    reader.begin_cycle()
    client_factory.return_value.connected = True
    client_factory.return_value.is_socket_open.return_value = True
    return reader


def test_rtu_timeout_from_config(raw_config: dict[str, object], client_factory: MagicMock) -> None:
    cast(dict[str, object], raw_config["modbus"])["timeout"] = 1250
    config = parse_config(raw_config, env={"APP_MODE": "rtu"})
    ModbusReader(config.modbus)
    assert client_factory.call_args.kwargs["timeout"] == 1.25


def test_single_client_and_raw_registers(reader: ModbusReader, client_factory: MagicMock) -> None:
    client_factory.assert_called_once_with(
        port="/dev/ttyUSB0",
        baudrate=9600,
        bytesize=8,
        parity="E",
        stopbits=2,
        timeout=0.5,
        retries=0,
    )
    client = client_factory.return_value
    client.read_holding_registers.side_effect = [
        ReadHoldingRegistersResponse(registers=[43, 235]),
        ReadHoldingRegistersResponse(registers=[0, 65535]),
        ReadHoldingRegistersResponse(registers=[65535, 0]),
    ]
    assert reader.read_sensor(6) == SensorReading(registers=(43, 235))
    assert reader.read_sensor(5) == SensorReading(registers=(0, 65535))
    reader.begin_cycle()
    assert reader.read_sensor(2) == SensorReading(registers=(65535, 0))

    client_factory.assert_called_once()
    client.connect.assert_called_once_with()
    assert client.read_holding_registers.call_args_list == [
        call(address=1, count=2, device_id=6),
        call(address=1, count=2, device_id=5),
        call(address=1, count=2, device_id=2),
    ]


@pytest.mark.parametrize(
    "failure", [False, ConnectionException, SerialException, ModbusIOException]
)
def test_unavailable_port_retried_next_cycle(client_factory: MagicMock, failure: object) -> None:
    client = client_factory.return_value
    client.connect.side_effect = [failure, True]
    reader = ModbusReader(_CONFIG)
    reader.begin_cycle()
    assert reader.read_sensor(6) == SensorReading(error=128)
    assert reader.read_sensor(5) == SensorReading(error=128)
    client.connect.assert_called_once_with()
    client.read_holding_registers.assert_not_called()

    reader.begin_cycle()
    client.connected = True
    client.is_socket_open.return_value = True
    client.read_holding_registers.return_value = ReadHoldingRegistersResponse(registers=[30, 220])
    assert reader.read_sensor(6) == SensorReading(registers=(30, 220))
    assert client.connect.call_count == 2
    client_factory.assert_called_once()


@pytest.mark.parametrize("error", [ModbusIOException, TimeoutError, SerialTimeoutException])
def test_sensor_timeout_keeps_line_open(
    reader: ModbusReader, client_factory: MagicMock, error: type[Exception]
) -> None:
    client = client_factory.return_value
    client.read_holding_registers.side_effect = [
        error,
        ReadHoldingRegistersResponse(registers=[32, 240]),
    ]
    assert reader.read_sensor(6) == SensorReading(error=128)
    assert reader.read_sensor(5) == SensorReading(registers=(32, 240))
    client.close.assert_not_called()
    client.connect.assert_called_once_with()
    assert client.read_holding_registers.call_args_list == [
        call(address=1, count=2, device_id=6),
        call(address=1, count=2, device_id=5),
    ]


@pytest.mark.parametrize("error", [ConnectionException, SerialException, OSError])
def test_transport_error_defers_reconnect(
    reader: ModbusReader, client_factory: MagicMock, error: type[Exception]
) -> None:
    client = client_factory.return_value
    client.read_holding_registers.side_effect = [
        error,
        ReadHoldingRegistersResponse(registers=[32, 240]),
    ]
    assert reader.read_sensor(6) == SensorReading(error=128)
    assert reader.read_sensor(5) == SensorReading(error=128)
    client.close.assert_called_once_with()
    client.read_holding_registers.assert_called_once_with(address=1, count=2, device_id=6)
    client.connect.assert_called_once_with()

    client.connected = False
    client.is_socket_open.return_value = False
    reader.begin_cycle()
    client.is_socket_open.return_value = True
    assert reader.read_sensor(5) == SensorReading(registers=(32, 240))
    assert client.connect.call_count == 2


def test_closed_socket_is_discarded_before_connect(
    reader: ModbusReader, client_factory: MagicMock
) -> None:
    client = client_factory.return_value
    client.is_socket_open.return_value = False
    reader.begin_cycle()
    client.close.assert_called_once_with()
    assert client.connect.call_count == 2


@pytest.mark.parametrize("during_read", [True, False])
def test_closed_socket_is_detected_within_cycle(
    reader: ModbusReader, client_factory: MagicMock, during_read: bool
) -> None:
    client = client_factory.return_value
    client.is_socket_open.side_effect = [True, False] if during_read else [False]
    client.read_holding_registers.side_effect = ModbusIOException
    assert reader.read_sensor(6) == SensorReading(error=128)
    assert reader.read_sensor(5) == SensorReading(error=128)
    client.close.assert_called_once_with()
    client.connect.assert_called_once_with()
    assert client.read_holding_registers.call_count == int(during_read)


def test_protocol_exception_is_logged(
    reader: ModbusReader, client_factory: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    client = client_factory.return_value
    client.read_holding_registers.side_effect = [
        ExceptionResponse(3, exception_code=2, device_id=6),
        ReadHoldingRegistersResponse(registers=[32, 240]),
    ]
    assert reader.read_sensor(6) == SensorReading(error=129)
    assert "device_addr=6 modbus_exception_code=0x02" in caplog.messages
    assert reader.read_sensor(5) == SensorReading(registers=(32, 240))
    client.close.assert_not_called()


def test_invalid_register_frame_keeps_line_open(
    reader: ModbusReader, client_factory: MagicMock
) -> None:
    client = client_factory.return_value
    client.read_holding_registers.side_effect = [
        struct.error,
        ReadHoldingRegistersResponse(registers=[32, 240]),
    ]
    assert reader.read_sensor(6) == SensorReading(error=129)
    assert reader.read_sensor(5) == SensorReading(registers=(32, 240))
    client.close.assert_not_called()


@pytest.mark.parametrize(
    "response",
    [
        SimpleNamespace(),
        SimpleNamespace(registers=30),
        ReadHoldingRegistersResponse(registers=[30]),
        ReadHoldingRegistersResponse(registers=[30, 220, 240]),
        ReadInputRegistersResponse(registers=[30, 220]),
        SimpleNamespace(registers=[True, 220]),
        SimpleNamespace(registers=[30, False]),
        SimpleNamespace(registers=[-1, 220]),
        SimpleNamespace(registers=[30, 65536]),
        SimpleNamespace(registers=[65536, 220]),
        SimpleNamespace(registers=[30, -1]),
    ],
)
def test_malformed_response(
    reader: ModbusReader, client_factory: MagicMock, response: object
) -> None:
    client = client_factory.return_value
    client.read_holding_registers.return_value = response
    assert reader.read_sensor(6) == SensorReading(error=129)
    client.close.assert_not_called()


@pytest.mark.parametrize("response", [None, ModbusIOException("No response")])  # type: ignore[no-untyped-call]
def test_missing_response(
    reader: ModbusReader, client_factory: MagicMock, response: object
) -> None:
    client_factory.return_value.read_holding_registers.return_value = response
    assert reader.read_sensor(6) == SensorReading(error=128)
    client_factory.return_value.close.assert_not_called()


def test_close_is_idempotent(reader: ModbusReader, client_factory: MagicMock) -> None:
    client = client_factory.return_value
    reader.close()
    reader.close()
    assert client.close.call_count == 2
    assert reader.read_sensor(6) == SensorReading(error=128)
    client.read_holding_registers.assert_not_called()


def test_close_failure_discards_socket(reader: ModbusReader, client_factory: MagicMock) -> None:
    client = client_factory.return_value
    client.close.side_effect = OSError
    reader.close()
    assert client.socket is None
    assert reader.read_sensor(6) == SensorReading(error=128)


def test_unexpected_error_propagates(reader: ModbusReader, client_factory: MagicMock) -> None:
    client_factory.return_value.read_holding_registers.side_effect = ValueError
    with pytest.raises(ValueError):
        reader.read_sensor(6)


def test_pymodbus_reuses_mocked_serial_port_after_timeouts() -> None:
    with (
        patch("pymodbus.client.serial.serial.serial_for_url") as open_port,
        patch.object(ModbusSerialClient, "recv", return_value=b""),
    ):
        port = open_port.return_value
        port.is_open = True
        port.in_waiting = 0
        port.write.return_value = 8
        reader = ModbusReader(_CONFIG)
        reader.begin_cycle()
        for address in range(1, 6):
            assert reader.read_sensor(address) == SensorReading(error=128)
        reader.begin_cycle()
        open_port.assert_called_once()
        assert port.write.call_count == 5
        reader.close()
        port.close.assert_called_once_with()
