import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


def _environment(path: Path) -> dict[str, str]:
    return dict(
        os.environ,
        CONFIG_PATH=str(path),
        APP_MODE="demo",
        MQTT_HOST="127.0.0.1",
        MQTT_PORT="1",
    )


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_module_entry_point(config_file: Path, tmp_path: Path, signum: signal.Signals) -> None:
    config = json.loads(config_file.read_text(encoding="utf-8"))
    config["poll_interval"] = 120_000
    config_file.write_text(json.dumps(config), encoding="utf-8")
    log_path = tmp_path / "app.log"
    with (
        log_path.open("w", encoding="utf-8") as log,
        subprocess.Popen(
            [sys.executable, "-m", "airwet"],
            env=_environment(config_file),
            stdout=log,
            stderr=log,
            text=True,
        ) as process,
    ):
        try:
            deadline = time.monotonic() + 10
            while process.poll() is None and time.monotonic() < deadline:
                if "MQTT broker unavailable at startup" in log_path.read_text(encoding="utf-8"):
                    break
                time.sleep(0.02)
            assert process.poll() is None
            assert "MQTT broker unavailable at startup" in log_path.read_text(encoding="utf-8")
            process.send_signal(signum)
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)

    log_text = log_path.read_text(encoding="utf-8")
    assert "poll_interval=120s" in log_text
    assert "Airwet stopped" in log_text


@pytest.mark.parametrize("missing_mode", [True, False])
def test_module_config_error(config_file: Path, missing_mode: bool) -> None:
    env = _environment(config_file)
    if missing_mode:
        env.pop("APP_MODE")
    else:
        config_file.write_text('{"zones": {}}', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "airwet"],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Configuration validation failed" in result.stderr
    assert ("APP_MODE" if missing_mode else "zones") in result.stderr
    assert "Airwet starting" not in result.stderr
    assert "MQTT connected" not in result.stderr
    assert "Traceback" not in result.stderr
