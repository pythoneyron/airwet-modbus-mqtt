import json
from pathlib import Path

import pytest


@pytest.fixture
def zone_settings() -> dict[str, object]:
    return {
        "name": "Детская и Спальня",
        "num": 2,
        "hum": {"custom-humidity": {"active": True, "set": 40}},
        "devs": {
            "sensor-a": {"addr": 6, "type": "s"},
            "valve": {"addr": "ignored", "type": "v"},
            "sensor-b": {"addr": 5, "type": "s"},
        },
        "temp": None,
    }


@pytest.fixture
def raw_config(zone_settings: dict[str, object]) -> dict[str, object]:
    return {
        "modbus": {
            "port": "/dev/ttyUSB0",
            "baudRate": 19200,
            "dataBits": 8,
            "parity": "none",
            "stopBits": 1,
            "timeout": 500,
        },
        "mqtt": {"host": "localhost", "port": 1883, "topic": "airwet/zones"},
        "poll_interval": 1000,
        "hysteresis": 5,
        "zones": {
            "north": {
                "settings": {
                    "name": "Зона 1",
                    "num": 1,
                    "hum": {"hum-north": {"active": False, "set": 35}},
                    "devs": {"sensor-north": {"addr": 2, "type": "s"}},
                }
            },
            "bedroom-2": {"settings": zone_settings},
        },
    }


@pytest.fixture
def config_file(tmp_path: Path, raw_config: dict[str, object]) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw_config, ensure_ascii=False), encoding="utf-8")
    return path
