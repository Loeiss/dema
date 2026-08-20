from __future__ import annotations

from eval.runtime_identity import (
    BENCHMARK_TELEMETRY_FIELDS, BENCHMARK_TELEMETRY_SCHEMA_VERSION,
    runtime_source_identity,
)


def test_runtime_identity_changes_when_loaded_python_source_changes(tmp_path) -> None:
    (tmp_path / "eval").mkdir()
    (tmp_path / "site").mkdir()
    source = tmp_path / "site" / "server.py"
    source.write_text("VALUE = 1\n")
    first = runtime_source_identity(tmp_path)
    source.write_text("VALUE = 2\n")
    second = runtime_source_identity(tmp_path)
    assert first["source_bundle_sha256"] != second["source_bundle_sha256"]
    assert first["source_file_count"] == 1
    assert first["benchmark_telemetry_schema_version"] == (
        BENCHMARK_TELEMETRY_SCHEMA_VERSION
    )
    assert first["benchmark_telemetry_fields"] == list(BENCHMARK_TELEMETRY_FIELDS)
