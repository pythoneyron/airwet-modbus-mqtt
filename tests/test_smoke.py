import subprocess
import sys

import airwet


def test_package_import() -> None:
    assert airwet.__name__ == "airwet"


def test_module_entry_point() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "airwet"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.stdout.strip() == "Airwet ready"
