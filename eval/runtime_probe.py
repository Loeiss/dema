"""Validate the authored development probe used only to exercise routing.

This corpus is neither randomized nor statistically independent.  Its comparison
against dev and holdout corpora prevents accidental prompt reuse; it does not make
the probe a holdout, and results from it must never be reported as holdout results.
"""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import json
import pathlib
import re
from typing import Any, Iterable, Mapping


HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PROBE_PATH = HERE / "runtime_probe12.jsonl"
REFERENCE_PATHS = (
    HERE / "stratified_dev30.jsonl",
    HERE / "stratified_holdout30.jsonl",
)
EXPECTED_COUNTS = {
    "code_strong": 4,
    "browser_conditional": 2,
    "delegated_scraper": 3,
    "integration_control": 3,
}
EXPECTED_RUNTIME = {
    "code_strong": "sandboxed_code",
    "browser_conditional": "browser",
    "delegated_scraper": "n8n_or_pipedream",
    "integration_control": "n8n_or_pipedream",
}
BROWSER_GATES = frozenset({
    "official_api_unavailable",
    "static_http_insufficient",
    "automation_authorized",
    "no_captcha_or_access_control_bypass",
})
_ID_RE = re.compile(r"^rp_(?:code|browser|scraper|control)_[0-9]{2}$")
_MAX_REFERENCE_SIMILARITY = 0.82
EVALUATION_ROLE = "development_probe"


class RuntimeProbeValidationError(ValueError):
    """Raised when the probe ceases to be isolated or structurally complete."""


def _normalized_prompt(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _load_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeProbeValidationError("probe_unreadable") from exc
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeProbeValidationError(f"invalid_json_line:{index}") from exc
        if not isinstance(row, dict):
            raise RuntimeProbeValidationError(f"row_not_object:{index}")
        rows.append(row)
    return rows


def load_probe(path: pathlib.Path = DEFAULT_PROBE_PATH) -> list[dict[str, Any]]:
    """Load the authored probe without consulting a model or external API."""
    return _load_jsonl(path)


def _reference_rows(paths: Iterable[pathlib.Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        rows.extend(_load_jsonl(path))
    return rows


def validate_probe(
    rows: Iterable[Mapping[str, Any]],
    *,
    reference_paths: Iterable[pathlib.Path] = REFERENCE_PATHS,
) -> dict[str, Any]:
    """Validate a development-only routing probe, never a statistical holdout."""
    materialized = [dict(row) for row in rows]
    if len(materialized) != 12:
        raise RuntimeProbeValidationError("expected_exactly_12_rows")

    identifiers: set[str] = set()
    prompts: set[str] = set()
    counts: Counter[str] = Counter()
    for row in materialized:
        identifier = str(row.get("id") or "")
        gold_class = str(row.get("gold_class") or "")
        prompt = _normalized_prompt(row.get("prompt"))
        preconditions = row.get("route_preconditions")
        services = row.get("services")
        if row.get("schema_version") != "1.0" or row.get("split") != "runtime_probe":
            raise RuntimeProbeValidationError(f"invalid_probe_identity:{identifier}")
        if row.get("evaluation_role") != EVALUATION_ROLE:
            raise RuntimeProbeValidationError(f"invalid_evaluation_role:{identifier}")
        if "source_id" in row or "source" in row:
            raise RuntimeProbeValidationError(f"reference_lineage_forbidden:{identifier}")
        if not _ID_RE.fullmatch(identifier) or identifier in identifiers:
            raise RuntimeProbeValidationError(f"invalid_or_duplicate_id:{identifier}")
        if gold_class not in EXPECTED_COUNTS:
            raise RuntimeProbeValidationError(f"unknown_gold_class:{identifier}")
        if row.get("gold_runtime") != EXPECTED_RUNTIME[gold_class]:
            raise RuntimeProbeValidationError(f"gold_runtime_mismatch:{identifier}")
        if len(prompt) < 120 or prompt in prompts:
            raise RuntimeProbeValidationError(f"invalid_or_duplicate_prompt:{identifier}")
        if not isinstance(services, list) or not services \
                or any(not isinstance(item, str) or not item.strip() for item in services):
            raise RuntimeProbeValidationError(f"invalid_services:{identifier}")
        if not isinstance(preconditions, list) or not preconditions \
                or len(preconditions) != len(set(preconditions)):
            raise RuntimeProbeValidationError(f"invalid_preconditions:{identifier}")
        if not str(row.get("rationale") or "").strip():
            raise RuntimeProbeValidationError(f"missing_rationale:{identifier}")
        if gold_class == "browser_conditional" \
                and not BROWSER_GATES <= set(preconditions):
            raise RuntimeProbeValidationError(f"browser_gates_missing:{identifier}")
        if gold_class == "delegated_scraper" \
                and not str(row.get("delegated_service") or "").strip():
            raise RuntimeProbeValidationError(f"delegated_service_missing:{identifier}")
        identifiers.add(identifier)
        prompts.add(prompt)
        counts[gold_class] += 1

    if dict(counts) != EXPECTED_COUNTS:
        raise RuntimeProbeValidationError("gold_class_balance_changed")

    references = _reference_rows(reference_paths)
    reference_ids = {str(row.get("id") or "") for row in references}
    reference_ids |= {str(row.get("source_id") or "") for row in references}
    if identifiers & reference_ids:
        raise RuntimeProbeValidationError("reference_id_collision")
    reference_prompts = [
        _normalized_prompt(row.get("prompt")) for row in references
        if _normalized_prompt(row.get("prompt"))
    ]
    for prompt in prompts:
        if prompt in reference_prompts:
            raise RuntimeProbeValidationError("reference_prompt_copy")
        if any(SequenceMatcher(None, prompt, reference).ratio()
               >= _MAX_REFERENCE_SIMILARITY for reference in reference_prompts):
            raise RuntimeProbeValidationError("reference_prompt_too_similar")

    return {
        "valid": True,
        "evaluation_role": EVALUATION_ROLE,
        "eligible_as_holdout": False,
        "rows": len(materialized),
        "counts": dict(counts),
        "reference_rows_checked": len(references),
    }


def validate_default_probe() -> dict[str, Any]:
    """Validate the repository probe against both protected corpora."""
    return validate_probe(load_probe())
