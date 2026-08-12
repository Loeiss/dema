"""Regression tests for the documented Fluxo server entrypoint."""
from __future__ import annotations

import pathlib
import subprocess
import sys


ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_server_script_imports_from_outside_repository(tmp_path: pathlib.Path) -> None:
    """New package-style integrations must still work with ``python site/server.py``."""
    probe = (
        "import runpy; "
        f"runpy.run_path({str(ROOT / 'site' / 'server.py')!r}, run_name='fluxo_probe')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr

