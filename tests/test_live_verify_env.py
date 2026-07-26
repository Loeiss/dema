"""Ensure the standalone live gate receives local, ignored test credentials."""
from __future__ import annotations

import pathlib
import sys


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import live_verify  # noqa: E402


def test_live_verify_loads_dotenv_without_overriding_shell(tmp_path, monkeypatch):
    dotenv = tmp_path / ".env"
    dotenv.write_text("N8N_API_KEY=local-key\nOTHER=value\n")
    monkeypatch.delenv("N8N_API_KEY", raising=False)
    monkeypatch.setenv("OTHER", "shell-value")

    live_verify._load_dotenv(dotenv)

    assert live_verify.os.environ["N8N_API_KEY"] == "local-key"
    assert live_verify.os.environ["OTHER"] == "shell-value"
