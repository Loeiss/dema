"""Scan benchmark outputs for likely secrets without echoing matched values."""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable

SCHEMA_VERSION = 1
SECRET_PATTERNS = {
    "openrouter_key": re.compile(r"\bsk-or-v1-[A-Za-z0-9_-]{12,}\b"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    "github_token": re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]{20,}\b"),
    "bearer_token": re.compile(r"\bBearer\s+[A-Za-z0-9._~-]{16,}\b", re.IGNORECASE),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "generic_api_assignment": re.compile(
        r"\b(?:api[_-]?key|access[_-]?token|client[_-]?secret)\b\s*[:=]\s*"
        r"[\"']?[A-Za-z0-9._~-]{20,}", re.IGNORECASE,
    ),
}


def _sha256(path: pathlib.Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def scan_files(paths: Iterable[pathlib.Path]) -> dict[str, Any]:
    """Return counts and commitments only; matched secret material is never returned."""
    files: list[dict[str, Any]] = []
    aggregate: Counter[str] = Counter()
    for path in paths:
        counts: Counter[str] = Counter()
        lines_with_findings = 0
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                found_on_line = False
                for name, pattern in SECRET_PATTERNS.items():
                    matches = pattern.findall(line)
                    if matches:
                        counts[name] += len(matches)
                        aggregate[name] += len(matches)
                        found_on_line = True
                lines_with_findings += int(found_on_line)
        files.append({
            "path": str(path),
            "sha256": _sha256(path),
            "clean": not counts,
            "lines_with_findings": lines_with_findings,
            "finding_counts": dict(sorted(counts.items())),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "clean": not aggregate,
        "files_scanned": len(files),
        "finding_counts": dict(sorted(aggregate.items())),
        "files": files,
        "disclosure_policy": "counts and hashes only; matched values are never emitted",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=pathlib.Path, action="append", required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    report = scan_files(args.results)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "clean": report["clean"], "files_scanned": report["files_scanned"],
        "finding_counts": report["finding_counts"],
    }, sort_keys=True))
    return 0 if report["clean"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
