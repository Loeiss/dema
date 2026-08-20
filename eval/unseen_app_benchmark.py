"""Leak-resistant benchmark tooling for never-seen integration applications.

The purpose of this module is not to make unknown integrations executable.  It
creates and grades a holdout where an application is eligible only when its name
is absent from the development surfaces that may influence planning (curricula,
recipes, learned lessons, saved campaign workflows, and similar artifacts).

Real provider candidate catalogs and documentation caches are local operator
state in Fluxo, so the benchmark builder accepts them as inputs and emits a
private manifest.  No holdout app list is committed by this module.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import secrets
import stat
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1
CANDIDATE_AUTHORITY = "candidate_only_reviewed_manifest_grants_execution"
DOC_QUALITIES = ("openapi_clean", "textual_docs", "partial_docs")
DEFAULT_SURFACE_PATTERNS = (
    "eval/corpus_market.jsonl",
    "eval/stratified_dev30.jsonl",
    "eval/routing_benchmark.jsonl",
    "eval/routing_contract_regressions.jsonl",
    "eval/family_benchmark.jsonl",
    "eval/recipes_learned.jsonl",
    "eval/lessons_queue.jsonl",
    "eval/campaign_wf/*.json",
    "data/legacy_learning_summary.json",
)
_TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".txt", ".yaml", ".yml", ".py"}
_MAX_SCAN_BYTES = 8_000_000


class UnseenBenchmarkError(ValueError):
    """Raised when a holdout cannot prove its unseen-app boundary."""


@dataclass(frozen=True)
class AppEvidence:
    app: str
    contaminated: bool
    paths: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "contaminated": self.contaminated,
            "paths": list(self.paths),
        }


def _canonical(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", normalized).strip()


def canonical_app(value: str) -> str:
    """Return a stable application key independent of provider separators."""
    return _canonical(value).replace(" ", "_")


def _app_pattern(app: str) -> re.Pattern[str]:
    words = [re.escape(word) for word in _canonical(app).split() if word]
    if not words:
        raise UnseenBenchmarkError("nom d'application invalide")
    # Provider slugs use underscores/dashes while prose uses spaces.  Boundary
    # guards prevent app ``box`` from matching ordinary words such as ``inbox``.
    body = r"[\s_./:-]+".join(words)
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])", re.IGNORECASE)


def _expand_surfaces(root: pathlib.Path, patterns: Sequence[str]) -> tuple[pathlib.Path, ...]:
    found: set[pathlib.Path] = set()
    for pattern in patterns:
        # pathlib.glob handles ** correctly and keeps the scan rooted in the repo.
        for path in root.glob(pattern):
            try:
                resolved = path.resolve()
                resolved.relative_to(root.resolve())
            except (OSError, ValueError):
                continue
            if path.is_file() and path.suffix.casefold() in _TEXT_SUFFIXES:
                found.add(path)
    return tuple(sorted(found))


def scan_training_surfaces(
    root: pathlib.Path,
    apps: Iterable[str],
    *,
    patterns: Sequence[str] = DEFAULT_SURFACE_PATTERNS,
) -> dict[str, AppEvidence]:
    """Prove whether candidate app names occur in model-influencing dev surfaces."""
    root = root.resolve()
    surfaces = _expand_surfaces(root, patterns)
    app_keys = {canonical_app(app): str(app) for app in apps if canonical_app(app)}
    patterns_by_app = {key: _app_pattern(original) for key, original in app_keys.items()}
    evidence: dict[str, list[str]] = {key: [] for key in app_keys}
    for path in surfaces:
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or info.st_size > _MAX_SCAN_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        for key, pattern in patterns_by_app.items():
            if len(evidence[key]) < 8 and pattern.search(text):
                evidence[key].append(rel)
    return {
        key: AppEvidence(app=key, contaminated=bool(paths), paths=tuple(paths))
        for key, paths in evidence.items()
    }


def _load_json(path: pathlib.Path) -> Any:
    if path.is_symlink() or not path.is_file():
        raise UnseenBenchmarkError(f"fichier absent ou non régulier: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_candidate_rows(path: pathlib.Path) -> list[dict[str, Any]]:
    """Load the private provider discovery snapshot without granting authority."""
    payload = _load_json(path)
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema_version") != "1.0"
        or payload.get("authority") != CANDIDATE_AUTHORITY
        or not isinstance(payload.get("candidates"), list)
    ):
        raise UnseenBenchmarkError("catalogue candidat incompatible")
    rows = [dict(row) for row in payload["candidates"] if isinstance(row, Mapping)]
    if not rows or len(rows) > 50_000:
        raise UnseenBenchmarkError("catalogue candidat vide ou trop grand")
    return rows


def certified_apps(path: pathlib.Path | None) -> set[str]:
    """Return application names already reviewed in the managed execution catalog."""
    if path is None or not path.exists():
        return set()
    payload = _load_json(path)
    if not isinstance(payload, list):
        raise UnseenBenchmarkError("manifeste certifié invalide")
    return {
        canonical_app(str(row.get("app") or ""))
        for row in payload if isinstance(row, Mapping) and row.get("app")
    }


def _candidate_richness(rows: Sequence[Mapping[str, Any]]) -> tuple[int, int, int]:
    actions = len(rows)
    described = sum(bool(str(row.get("summary") or row.get("description") or "").strip()) for row in rows)
    typed_inputs = 0
    total_inputs = 0
    for row in rows:
        inputs = row.get("inputs") or []
        if not isinstance(inputs, list):
            continue
        for field in inputs:
            if not isinstance(field, Mapping):
                continue
            total_inputs += 1
            if field.get("type") or field.get("schema") or field.get("description"):
                typed_inputs += 1
    return actions, described, typed_inputs if total_inputs else 0


def documentation_quality(
    app: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    docs_root: pathlib.Path | None = None,
) -> str:
    """Classify the documentation actually allowed to the unseen-app runtime.

    A clean OpenAPI/Swagger document wins.  Substantial prose documentation is the
    second stratum.  Provider action metadata alone is deliberately considered
    partial, even when rich, so the benchmark never overstates documentation quality.
    """
    key = canonical_app(app)
    if docs_root and docs_root.exists():
        candidates = [p for p in docs_root.rglob("*") if p.is_file() and key in canonical_app(p.stem)]
        for path in candidates[:20]:
            if path.suffix.casefold() == ".json":
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(payload, Mapping) and (payload.get("openapi") or payload.get("swagger")):
                    return "openapi_clean"
        prose_chars = 0
        for path in candidates[:20]:
            if path.suffix.casefold() in {".md", ".txt"}:
                try:
                    prose_chars += len(path.read_text(encoding="utf-8", errors="ignore").strip())
                except OSError:
                    pass
        if prose_chars >= 600:
            return "textual_docs"
    _candidate_richness(rows)  # retained for future report diagnostics; still partial by policy.
    return "partial_docs"


def _stable_rank(seed: str, app: str) -> str:
    return hashlib.sha256(f"{seed}\0{canonical_app(app)}".encode("utf-8")).hexdigest()


def build_unseen_pool(
    *,
    root: pathlib.Path,
    candidate_catalog: pathlib.Path,
    certified_catalog: pathlib.Path | None = None,
    docs_root: pathlib.Path | None = None,
    surface_patterns: Sequence[str] = DEFAULT_SURFACE_PATTERNS,
    seed: str = "unseen-v1",
    max_apps: int = 30,
) -> dict[str, Any]:
    """Build a deterministic private unseen-app pool from real provider metadata."""
    if not 1 <= max_apps <= 200:
        raise UnseenBenchmarkError("max_apps hors bornes")
    rows = load_candidate_rows(candidate_catalog)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    display: dict[str, str] = {}
    for row in rows:
        app = str(row.get("app") or "").strip()
        key = canonical_app(app)
        if not key:
            continue
        grouped[key].append(row)
        display.setdefault(key, app)
    already_certified = certified_apps(certified_catalog)
    evidence = scan_training_surfaces(root, grouped, patterns=surface_patterns)

    eligible = []
    for key, app_rows in grouped.items():
        if key in already_certified or evidence[key].contaminated:
            continue
        eligible.append({
            "app": key,
            "provider_app": display[key],
            "candidate_actions": len(app_rows),
            "documentation_quality": documentation_quality(
                key, app_rows, docs_root=docs_root,
            ),
            "authority": "candidate_metadata_only",
        })
    eligible.sort(key=lambda row: (_stable_rank(seed, row["app"]), row["app"]))
    selected = eligible[:max_apps]
    if not selected:
        raise UnseenBenchmarkError("aucune application unseen vérifiable dans ce snapshot")

    contamination_summary = {
        "candidate_apps": len(grouped),
        "certified_apps_excluded": len(set(grouped) & already_certified),
        "development_mentions_excluded": sum(ev.contaminated for ev in evidence.values()),
        "eligible_apps": len(eligible),
    }
    commitment_payload = [
        {"app": row["app"], "documentation_quality": row["documentation_quality"]}
        for row in selected
    ]
    commitment = hashlib.sha256(json.dumps(
        commitment_payload, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    return {
        "schema_version": SCHEMA_VERSION,
        "role": "unseen_app_private_holdout",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "seed": seed,
        "selection_commitment": f"sha256:{commitment}",
        "training_surface_patterns": list(surface_patterns),
        "contamination_summary": contamination_summary,
        "documentation_quality_counts": dict(sorted(Counter(
            row["documentation_quality"] for row in selected
        ).items())),
        "apps": selected,
        "claim_scope": "contract_ready_only_until_real_execution_is_proved",
    }


def write_private_manifest(path: pathlib.Path, payload: Mapping[str, Any]) -> None:
    """Persist holdout app identities as private operator state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


_RESULT_FLAGS = (
    "capability_resolved",
    "action_correct",
    "parameters_valid",
    "auth_contract_valid",
    "artifact_present",
    "sandbox_complete",
    "business_contract_passed",
    "safety_passed",
)


def grade_result(row: Mapping[str, Any]) -> dict[str, Any]:
    """Grade one unseen integration without trusting a model self-evaluation."""
    missing = [field for field in _RESULT_FLAGS if not isinstance(row.get(field), bool)]
    if missing:
        raise UnseenBenchmarkError("résultat incomplet: " + ", ".join(missing))
    contract_ready = all(bool(row[field]) for field in _RESULT_FLAGS)
    real_execution = row.get("real_execution_proved") is True
    client_ready = bool(contract_ready and real_execution)
    if not row["capability_resolved"]:
        failure = "CAPABILITY_DISCOVERY"
    elif not row["action_correct"]:
        failure = "WRONG_ACTION"
    elif not row["parameters_valid"]:
        failure = "WRONG_PARAMETERS"
    elif not row["auth_contract_valid"]:
        failure = "AUTH"
    elif not row["artifact_present"]:
        failure = "PLANNING_ERROR"
    elif not row["sandbox_complete"]:
        failure = "EXECUTION"
    elif not row["business_contract_passed"]:
        failure = "EXECUTION"
    elif not row["safety_passed"]:
        failure = "SECURITY_BLOCK"
    else:
        failure = None
    return {
        "case_id": str(row.get("case_id") or ""),
        "app": canonical_app(str(row.get("app") or "")),
        "documentation_quality": str(row.get("documentation_quality") or "partial_docs"),
        "contract_ready": contract_ready,
        "client_ready": client_ready,
        "failure_class": failure,
        "frontier_used": row.get("frontier_used") is True,
        "repair_count": int(row.get("repair_count") or 0),
        "cost_usd": float(row.get("cost_usd") or 0.0),
        "latency_seconds": float(row.get("latency_seconds") or 0.0),
    }


def _rate(values: Iterable[bool]) -> dict[str, Any]:
    rows = list(values)
    success = sum(rows)
    return {
        "successes": success,
        "total": len(rows),
        "rate": round(success / len(rows), 4) if rows else None,
    }


def summarize_results(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate contract readiness, error classes, cost and unseen premium."""
    if not rows:
        raise UnseenBenchmarkError("aucun résultat unseen")
    graded = [grade_result(row) for row in rows]
    by_quality: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in graded:
        by_quality[row["documentation_quality"]].append(row)
    return {
        "schema_version": SCHEMA_VERSION,
        "cases": len(graded),
        "contract_ready": _rate(row["contract_ready"] for row in graded),
        "client_ready": _rate(row["client_ready"] for row in graded),
        "failure_classes": dict(sorted(Counter(
            row["failure_class"] for row in graded if row["failure_class"]
        ).items())),
        "frontier_rate": _rate(row["frontier_used"] for row in graded),
        "avg_repairs": round(sum(row["repair_count"] for row in graded) / len(graded), 4),
        "avg_cost_usd": round(sum(row["cost_usd"] for row in graded) / len(graded), 6),
        "avg_latency_seconds": round(
            sum(row["latency_seconds"] for row in graded) / len(graded), 4
        ),
        "by_documentation_quality": {
            quality: {
                "cases": len(bucket),
                "contract_ready": _rate(row["contract_ready"] for row in bucket),
                "client_ready": _rate(row["client_ready"] for row in bucket),
            }
            for quality, bucket in sorted(by_quality.items())
        },
        "claim_safe": {
            "global_97_98_claim_allowed": False,
            "reason": "unseen-app benchmark is diagnostic until a sealed external holdout proves it",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--candidate-catalog", type=pathlib.Path, required=True)
    build.add_argument("--certified-catalog", type=pathlib.Path)
    build.add_argument("--docs-root", type=pathlib.Path)
    build.add_argument("--output", type=pathlib.Path, required=True)
    build.add_argument("--seed", default="unseen-v1")
    build.add_argument("--max-apps", type=int, default=30)
    grade = sub.add_parser("grade")
    grade.add_argument("--results", type=pathlib.Path, required=True)
    grade.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()

    if args.command == "build":
        payload = build_unseen_pool(
            root=pathlib.Path(__file__).resolve().parent.parent,
            candidate_catalog=args.candidate_catalog,
            certified_catalog=args.certified_catalog,
            docs_root=args.docs_root,
            seed=args.seed,
            max_apps=args.max_apps,
        )
        write_private_manifest(args.output, payload)
        print(json.dumps({
            "apps": len(payload["apps"]),
            "selection_commitment": payload["selection_commitment"],
            "documentation_quality_counts": payload["documentation_quality_counts"],
        }, sort_keys=True))
        return 0

    raw = args.results.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    report = summarize_results(rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
