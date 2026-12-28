import logging
import struct

from pymodbus.client import ModbusSerialClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from pymodbus.pdu import ExceptionResponse, ModbusPDU
from serial import SerialTimeoutException  # type: ignore[import-untyped]

from airwet.config import ModbusConfig
from airwet.processing import INVALID_DATA, NO_CONNECTION, SensorReading

logger = logging.getLogger(__name__)


class ModbusReader:
    """Read sensors sequentially through a single Modbus RTU client."""

    def __init__(self, config: ModbusConfig) -> None:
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
            self._line_ready = self._client.connect()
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
        except (ModbusIOException, TimeoutError, SerialTimeoutException):
            if not self._client.is_socket_open():
                self.close()
            return SensorReading(error=NO_CONNECTION)
        except (ConnectionException, OSError) as exc:
            logger.warning("device_addr=%d serial transport error: %s", address, exc)
            self.close()
            return SensorReading(error=NO_CONNECTION)
        except struct.error:
            # An invalid register byte count can fail inside PyModbus's decoder.
            return SensorReading(error=INVALID_DATA)

        if isinstance(response, ExceptionResponse):
            logger.warning(
                "device_addr=%d modbus_exception_code=0x%02x", address, response.exception_code
            )
            return SensorReading(error=INVALID_DATA)
        if response is None:
            return SensorReading(error=NO_CONNECTION)
        if isinstance(response, ModbusPDU) and response.function_code != 3:
            return SensorReading(error=INVALID_DATA)

        registers: object = getattr(response, "registers", None)
        if not isinstance(registers, (list, tuple)) or len(registers) != 2:
            return SensorReading(error=INVALID_DATA)
        humidity, temperature = registers
        if (
            type(humidity) is not int
            or type(temperature) is not int
            or not 0 <= humidity <= 65535
            or not 0 <= temperature <= 65535
        ):
            return SensorReading(error=INVALID_DATA)
        return SensorReading(registers=(humidity, temperature))

    def close(self) -> None:
        self._line_ready = False
        try:
            self._client.close()  # type: ignore[no-untyped-call]
        except OSError as exc:
            logger.warning("Cannot close Modbus serial port: %s", exc)
            self._client.socket = None
