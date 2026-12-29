from collections.abc import Iterator
from unittest.mock import MagicMock, call, patch

import pytest
from pymodbus.exceptions import ModbusIOException
from pymodbus.pdu import ExceptionResponse
from pymodbus.pdu.register_message import ReadHoldingRegistersResponse
from serial import SerialTimeoutException  # type: ignore[import-untyped]

from airwet.config import ModbusConfig
from airwet.modbus import ModbusReader
from airwet.models import SensorReading

LINE = ModbusConfig(
    port="/dev/ttyUSB1", baudRate=38400, dataBits=8, parity="odd", stopBits=1, timeout=1250
)


@pytest.fixture
def factory() -> Iterator[MagicMock]:
    with patch("airwet.modbus.ModbusSerialClient", autospec=True) as constructor:
        client = constructor.return_value
        client.socket = MagicMock()
        client.connected = False
        client.is_socket_open.return_value = False
        client.connect.return_value = True
        yield constructor


@pytest.mark.parametrize(
    "line",
    [
        LINE,
        ModbusConfig(
            port="/dev/ttyUSB0", baudRate=9600, dataBits=8, parity="even", stopBits=2, timeout=500
        ),
    ],
)
def test_serial_settings(factory: MagicMock, line: ModbusConfig) -> None:
    reader = ModbusReader(line)
    reader.begin_cycle()
    assert factory.return_value.socket.write_timeout == line.timeout_seconds
    factory.assert_called_once_with(
        port=line.port,
        baudrate=line.baudrate,
        bytesize=8,
        parity=line.parity,
        stopbits=line.stopbits,
        timeout=line.timeout_seconds,
        retries=0,
    )


def test_timeout_does_not_break_the_next_sensor(factory: MagicMock) -> None:
    client = factory.return_value
    reader = ModbusReader(LINE)
    reader.begin_cycle()
    client.is_socket_open.return_value = True
    client.read_holding_registers.side_effect = [
        ModbusIOException,
        ReadHoldingRegistersResponse(registers=[32, 65535]),
    ]
    assert reader.read_sensor(6) == SensorReading(error=128)
    assert reader.read_sensor(5) == SensorReading(registers=(32, 65535))
    assert client.read_holding_registers.call_args_list == [
        call(address=1, count=2, device_id=6),
        call(address=1, count=2, device_id=5),
    ]
    client.close.assert_not_called()


def test_broken_port_is_retried_next_cycle(factory: MagicMock) -> None:
    client = factory.return_value
    reader = ModbusReader(LINE)
    client.connect.side_effect = [False, True, True]
    reader.begin_cycle()
    assert reader.read_sensor(6) == SensorReading(error=128)
    client.read_holding_registers.assert_not_called()

    reader.begin_cycle()
    client.is_socket_open.return_value = True
    client.read_holding_registers.side_effect = [
        SerialTimeoutException,
        ReadHoldingRegistersResponse(registers=[40, 210]),
    ]
    assert reader.read_sensor(6) == SensorReading(error=128)
    assert reader.read_sensor(5) == SensorReading(error=128)
    client.close.assert_called_once()
    client.is_socket_open.return_value = False
    reader.begin_cycle()
    client.is_socket_open.return_value = True
    assert reader.read_sensor(5) == SensorReading(registers=(40, 210))
    assert client.connect.call_count == 3


@pytest.mark.parametrize(
    "response",
    [ExceptionResponse(3, exception_code=2), ReadHoldingRegistersResponse(registers=[30])],
)
def test_invalid_reply_is_not_a_timeout(factory: MagicMock, response: object) -> None:
    reader = ModbusReader(LINE)
    reader.begin_cycle()
    client = factory.return_value
    client.is_socket_open.return_value = True
    client.read_holding_registers.return_value = response
    assert reader.read_sensor(6) == SensorReading(error=129)
