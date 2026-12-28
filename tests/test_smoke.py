import os
import subprocess
import sys
from pathlib import Path


def _run_app(path: Path) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    for key in ("MQTT_HOST", "MQTT_PORT", "APP_MODE"):
        environment.pop(key, None)
    environment["CONFIG_PATH"] = str(path)
    return subprocess.run(
        [sys.executable, "-m", "airwet"],
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_module_entry_point(config_file: Path) -> None:
    result = _run_app(config_file)
    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout.strip() == (
        "Airwet configuration loaded (mode=demo, zones=2, sensors=3, poll_interval=1s)"
    )


def test_module_config_error(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text('{"zones": {}}', encoding="utf-8")
    result = _run_app(path)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() == "modbus must be a JSON object with string keys"
