from itertools import cycle

from airwet.processing import NO_CONNECTION, SensorReading

_STABLE_READING = SensorReading(registers=(40, 230))
_UNAVAILABLE = SensorReading(error=NO_CONNECTION)

_SCENARIO = (
    {6: SensorReading(registers=(30, 220)), 5: SensorReading(registers=(32, 240))},
    {6: SensorReading(registers=(35, 220)), 5: SensorReading(registers=(32, 240))},
    {6: SensorReading(registers=(32, 220)), 5: SensorReading(registers=(28, 240))},
    {6: SensorReading(registers=(30, 220)), 5: SensorReading(registers=(28, 240))},
    {6: SensorReading(registers=(34, 220)), 5: SensorReading(registers=(28, 240))},
    {6: _UNAVAILABLE, 5: SensorReading(registers=(28, 240))},
    {6: _UNAVAILABLE, 5: _UNAVAILABLE},
    {6: SensorReading(registers=(32, 220)), 5: SensorReading(registers=(28, 240))},
    {6: SensorReading(registers=(100, 220)), 5: SensorReading(registers=(28, 240))},
    {6: SensorReading(registers=(32, 220)), 5: SensorReading(registers=(28, 240))},
    {6: SensorReading(registers=(32, 900)), 5: SensorReading(registers=(28, 240))},
    {6: SensorReading(registers=(32, 220)), 5: SensorReading(registers=(28, 240))},
)


class DemoReader:
    """Provide repeatable sensor readings for a twelve-cycle scenario."""

    def __init__(self) -> None:
        self._cycles = cycle(_SCENARIO)
        self._readings = _SCENARIO[0]

    def begin_cycle(self) -> None:
        self._readings = next(self._cycles)

    def read_sensor(self, address: int) -> SensorReading:
        return self._readings.get(address, _STABLE_READING)

    def close(self) -> None:
        """The demonstration reader has no external resources."""
