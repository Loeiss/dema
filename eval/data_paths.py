"""Shared, explicit locations for Fluxo's append-only learning telemetry.

The product server and a local benchmark are often launched from different
checkouts.  They must be able to point at the same telemetry directory without
hard-coding a developer's machine path in source control.  ``FLUXO_DATA_DIR``
is therefore the one opt-in override; absent that variable each checkout keeps
its existing ``data/`` directory behaviour.
"""
from __future__ import annotations

import os
import pathlib


ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA_DIR_ENV = "FLUXO_DATA_DIR"


def resolve_data_dir(value: str | pathlib.Path | None = None) -> pathlib.Path:
    """Return the telemetry directory selected by an argument, env or default.

    This is deliberately a pure resolver: readers do not create folders and a
    bad/missing optional directory simply behaves as an empty history.
    """
    selected = value if value is not None else os.environ.get(DATA_DIR_ENV)
    if selected:
        return pathlib.Path(selected).expanduser().resolve()
    return ROOT / "data"


def telemetry_path(filename: str, data_dir: str | pathlib.Path | None = None) -> pathlib.Path:
    """Return one named append-only telemetry file under the selected directory."""
    return resolve_data_dir(data_dir) / filename
