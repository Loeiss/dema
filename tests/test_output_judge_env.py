"""The campaign's final substance judge must receive ignored local n8n credentials."""
from __future__ import annotations

import pathlib
import sys


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import output_judge  # noqa: E402


def test_output_judge_loads_dotenv_without_overriding_shell(tmp_path, monkeypatch):
    dotenv = tmp_path / ".env"
    dotenv.write_text("N8N_API_KEY=local-key\nOTHER=value\n")
    monkeypatch.delenv("N8N_API_KEY", raising=False)
    monkeypatch.setenv("OTHER", "shell-value")

    output_judge._load_dotenv(dotenv)

    assert output_judge.os.environ["N8N_API_KEY"] == "local-key"
    assert output_judge.os.environ["OTHER"] == "shell-value"
