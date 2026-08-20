"""Verifiable identity for the source code loaded by a benchmark server."""
from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess
from typing import Any

BENCHMARK_TELEMETRY_SCHEMA_VERSION = 2
BENCHMARK_TELEMETRY_FIELDS = (
    "planning_attempts",
    "repair_count",
    "managed_plan_fallback",
    "managed_plan_path",
    "benchmark_sandbox_complete",
)


def _source_files(root: pathlib.Path) -> tuple[pathlib.Path, ...]:
    root = root.resolve()
    files = {
        path.resolve()
        for directory in (root / "eval", root / "site")
        if directory.is_dir()
        for path in directory.rglob("*.py")
        if path.is_file() and "__pycache__" not in path.parts
    }
    return tuple(sorted(files, key=lambda path: path.relative_to(root).as_posix()))


def source_bundle_sha256(root: pathlib.Path) -> tuple[str, int]:
    """Hash every Python source that can influence planning or execution."""
    root = root.resolve()
    digest = hashlib.sha256()
    files = _source_files(root)
    for path in files:
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        payload = path.read_bytes()
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return "sha256:" + digest.hexdigest(), len(files)


def git_commit(root: pathlib.Path) -> str | None:
    configured = str(os.environ.get("FLUXO_BUILD_COMMIT") or "").strip()
    if configured:
        return configured[:80]
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        ).strip()
    except Exception:  # noqa: BLE001 - the source hash remains authoritative locally
        return None


def runtime_source_identity(root: pathlib.Path) -> dict[str, Any]:
    bundle, file_count = source_bundle_sha256(root)
    return {
        "commit": git_commit(root),
        "source_bundle_sha256": bundle,
        "source_file_count": file_count,
        "benchmark_telemetry_schema_version": BENCHMARK_TELEMETRY_SCHEMA_VERSION,
        "benchmark_telemetry_fields": list(BENCHMARK_TELEMETRY_FIELDS),
    }
