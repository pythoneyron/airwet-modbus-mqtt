import logging
import struct

from pymodbus.client import ModbusSerialClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from pymodbus.pdu import ExceptionResponse, ModbusPDU

from airwet.config import ModbusConfig
from airwet.models import INVALID_DATA, NO_CONNECTION, SensorReading

logger = logging.getLogger(__name__)


def _reading_from_response(address: int, response: object) -> SensorReading:
    if response is None:
        return SensorReading(error=NO_CONNECTION)
    if isinstance(response, ExceptionResponse):
        logger.warning(
            "device_addr=%d modbus_exception_code=0x%02x", address, response.exception_code
        )
        return SensorReading(error=INVALID_DATA)
    if not isinstance(response, ModbusPDU) or response.function_code != 3:
        return SensorReading(error=INVALID_DATA)

    registers = response.registers
    if not isinstance(registers, (list, tuple)) or len(registers) != 2:
        return SensorReading(error=INVALID_DATA)
    if not all(type(word) is int and 0 <= word <= 0xFFFF for word in registers):
        return SensorReading(error=INVALID_DATA)
    return SensorReading(registers=(registers[0], registers[1]))


class ModbusReader:
    """Read sensors sequentially through a single Modbus RTU client."""

    def __init__(self, config: ModbusConfig) -> None:
        self._write_timeout = config.timeout_seconds
        self._client = ModbusSerialClient(
            port=config.port,
            baudrate=config.baudrate,
            bytesize=config.bytesize,
            parity=config.parity,
            stopbits=config.stopbits,
            timeout=config.timeout_seconds,
            retries=0,
        )
        self._line_ready = False

    def begin_cycle(self) -> None:
        self._line_ready = False
        if self._client.is_socket_open():
            self._line_ready = True
            return

        # PyModbus connect() reuses an existing socket, even if it is closed.
        if self._client.connected:
            self.close()
        try:
            if not self._client.connect() or self._client.socket is None:
                return
            # PyModbus 3.11 configures the read timeout only.
            self._client.socket.write_timeout = self._write_timeout
            self._line_ready = True
        except (ConnectionException, ModbusIOException, OSError) as exc:
            logger.warning("Cannot open Modbus serial port: %s", exc)
            self.close()

    def read_sensor(self, address: int) -> SensorReading:
        if not self._line_ready:
            return SensorReading(error=NO_CONNECTION)
        # Reading calls connect() internally, so guard against reopening here.
        if not self._client.is_socket_open():
            self.close()
            return SensorReading(error=NO_CONNECTION)

        try:
            response: object = self._client.read_holding_registers(
                address=1, count=2, device_id=address
            )
            if isinstance(response, (ConnectionException, ModbusIOException)):
                raise response
        except (ModbusIOException, TimeoutError):
            if not self._client.is_socket_open():
                self.close()
            return SensorReading(error=NO_CONNECTION)
        except (ConnectionException, OSError) as exc:
            # A write timeout is a serial transport failure, not a missing sensor reply.
            logger.warning("device_addr=%d serial transport error: %s", address, exc)
            self.close()
            return SensorReading(error=NO_CONNECTION)
        except struct.error:
            # An invalid register byte count can fail inside PyModbus's decoder.
            return SensorReading(error=INVALID_DATA)

        return _reading_from_response(address, response)

    def close(self) -> None:
        self._line_ready = False
        try:
            self._client.close()  # type: ignore[no-untyped-call]
        except OSError as exc:
            logger.warning("Cannot close Modbus serial port: %s", exc)
            self._client.socket = None
