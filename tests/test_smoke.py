import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from airwet.__main__ import main

EXAMPLE = Path(__file__).resolve().parents[1] / "input.example.json"


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_demo_process_can_stop_during_a_long_pause(tmp_path: Path, signum: signal.Signals) -> None:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["poll_interval"] = 120_000
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    env = dict(
        os.environ, CONFIG_PATH=str(path), APP_MODE="demo", MQTT_HOST="127.0.0.1", MQTT_PORT="1"
    )
    log = tmp_path / "app.log"
    with (
        log.open("w", encoding="utf-8") as output,
        subprocess.Popen([sys.executable, "-m", "airwet"], env=env, stderr=output) as app,
    ):
        try:
            deadline = time.monotonic() + 10
            while "MQTT broker unavailable" not in log.read_text(encoding="utf-8"):
                assert app.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.02)
            app.send_signal(signum)
            assert app.wait(timeout=10) == 0
        finally:
            if app.poll() is None:
                app.kill()
    assert "Airwet stopped" in log.read_text(encoding="utf-8")


def test_bad_config_exits_before_startup(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text('{"zones":', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "airwet"],
        env=dict(os.environ, CONFIG_PATH=str(path), APP_MODE="demo"),
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 1
    assert "invalid JSON" in result.stderr
    assert "Airwet starting" not in result.stderr
    assert "Traceback" not in result.stderr


def test_rtu_releases_both_clients_on_startup_failure() -> None:
    with (
        patch.dict(os.environ, {"APP_MODE": "rtu", "CONFIG_PATH": str(EXAMPLE)}, clear=True),
        patch("airwet.__main__.signal.signal"),
        patch("airwet.__main__.ModbusReader") as reader,
        patch("airwet.__main__.MqttPublisher") as publisher,
    ):
        publisher.return_value.start.side_effect = OSError("unavailable")
        assert main() == 1
        reader.return_value.close.assert_called_once()
        publisher.return_value.close.assert_called_once()
