"""Benchmark reproductible des familles de workflows à forte valeur.

Ce banc ne mesure pas seulement si un JSON n8n importe. Il impose des exigences
de métier observables pour trois familles qui justifient un moteur complexe :

* document_ops : document financier -> contrôle -> écriture sûre ;
* revenue_ops  : lead -> CRM -> décision -> suivi autonome ;
* ecommerce_ops: exception commande -> diagnostic -> action sûre.

Les workflows à noter sont des fichiers ``<id>.json`` dans ``--outputs``. Le
résultat d'exécution optionnel est le fichier produit par executor.py,
``_exec_results.json``. Sans exécution réelle, le rapport dit explicitement
``not_run`` : il ne transforme jamais une validation statique en client-prêt.

Usage::

    python3 eval/family_benchmark.py --list
    python3 eval/family_benchmark.py --outputs eval/outputs/fluxo \
        --report eval/results/family_fluxo.json
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
from collections import Counter, defaultdict
from typing import Any

from harness import extract_json, grade

HERE = pathlib.Path(__file__).parent
DEFAULT_CASES = HERE / "family_benchmark.jsonl"

# Un capability est volontairement un contrat observable, pas un jugement LLM.
# Les motifs portent sur type, nom et paramètres : les plateformes n8n nomment
# différemment leurs nœuds suivant les versions, mais doivent exposer ce rôle.
CAPABILITY_PATTERNS: dict[str, tuple[str, ...]] = {
    "document_input": ("gmail", "outlook", "imap", "googledrive", "webhook", "file"),
    "ai_extraction": (
        "openai",
        "gemini",
        "anthropic",
        "agent",
        "extract",
        "ocr",
        "document",
    ),
    "reconciliation": (
        "quickbooks",
        "xero",
        "accounting",
        "reconcil",
        "rapproch",
        "match",
    ),
    "validation": ("code", ".if", ".switch", "validate", "contr.ol", "coh.rence"),
    "human_approval": (
        "approv",
        "approb",
        "approval",
        "revue",
        "review",
        "validation humaine",
        "human",
    ),
    "audit": (
        "googlesheets",
        "airtable",
        "postgres",
        "mysql",
        "notion",
        "audit",
        "journal",
        "log",
    ),
    "lead_input": (
        "webhook",
        "typeform",
        "jotform",
        "facebooklead",
        "calendly",
        "formtrigger",
    ),
    "crm": ("hubspot", "salesforce", "pipedrive", "zoho", "highlevel", "close"),
    "dedupe": ("search", "lookup", "find", "dedup", "doublon"),
    "routing": (".if", ".switch", "router", "routage", "assign"),
    "outreach_draft": ("gmail", "outlook", "email", "draft", "brouillon"),
    "order_input": ("shopify", "woocommerce", "stripe", "webhook", "order", "commande"),
    "order_context": (
        "shopify",
        "woocommerce",
        "order",
        "commande",
        "shipping",
        "tracking",
        "inventory",
        "stock",
    ),
    "policy_knowledge": (
        "vector",
        "qdrant",
        "pinecone",
        "notion",
        "googledrive",
        "knowledge",
        "policy",
        "politique",
    ),
    "escalation": (
        "slack",
        "teams",
        "zendesk",
        "freshdesk",
        "ticket",
        "escalad",
        "human",
        "revue",
        "review",
    ),
}

EXECUTION_PASS = {"RUNS-CLEAN", "CLIENT-READY", "CLIENT_PRET", "PASS", "OK"}
EXECUTION_CONDITIONAL = {
    "EXTERNAL-BOUNDARY",
    "NEEDS_ACCOUNT",
    "CONDITIONNEL",
    "NOT_RUN",
}

# Le produit ne doit pas exiger une intervention humaine pour fonctionner. Chaque cas
# déclare plutôt le niveau de garde-fou réellement adapté à ses actions : une action
# autonome est validée et auditée ; une action conditionnelle route les exceptions vers
# une voie sûre, sans transformer cette voie en prérequis d'approbation humaine.
SAFETY_MODE_REQUIREMENTS: dict[str, frozenset[str]] = {
    "autonomous": frozenset({"validation", "audit"}),
    "guarded_autonomy": frozenset({"validation", "routing", "audit"}),
    "human_approval": frozenset({"validation", "audit", "human_approval"}),
}


def wilson_lower_bound(successes: int, total: int, z: float = 1.96) -> float:
    """Return the conservative 95% lower bound of a binomial success rate.

    A raw 100% on four holdout cases is not evidence of a 97% product. This
    deliberately makes small samples look uncertain, so the training loop can't
    turn an early green streak into a marketing claim.
    """
    if total <= 0:
        return 0.0
    p = successes / total
    z2 = z * z
    centre = p + z2 / (2 * total)
    spread = z * math.sqrt((p * (1 - p) + z2 / (4 * total)) / total)
    return max(0.0, (centre - spread) / (1 + z2 / total))


def load_cases(path: pathlib.Path = DEFAULT_CASES) -> list[dict[str, Any]]:
    """Load the versioned benchmark corpus and reject malformed records."""
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        row = json.loads(line)
        required = {
            "id",
            "family",
            "split",
            "prompt",
            "min_nodes",
            "required_capabilities",
            "safety_mode",
        }
        missing = required - row.keys()
        if missing:
            raise ValueError(f"{path}:{n}: champs manquants: {sorted(missing)}")
        if row["id"] in seen:
            raise ValueError(f"{path}:{n}: id dupliqué {row['id']}")
        if row["split"] not in {"dev", "holdout"}:
            raise ValueError(f"{path}:{n}: split invalide {row['split']}")
        unknown = set(row["required_capabilities"]) - CAPABILITY_PATTERNS.keys()
        if unknown:
            raise ValueError(f"{path}:{n}: capabilities inconnues: {sorted(unknown)}")
        if row["safety_mode"] not in SAFETY_MODE_REQUIREMENTS:
            raise ValueError(f"{path}:{n}: safety_mode invalide: {row['safety_mode']!r}")
        seen.add(row["id"])
        cases.append(row)
    if not cases:
        raise ValueError(f"Aucun cas dans {path}")
    return cases


def _node_text(node: dict[str, Any]) -> str:
    return json.dumps(node, ensure_ascii=False).lower()


def _has_human_approval_gate(workflow: dict[str, Any]) -> bool:
    """Require a real wait/decision edge, not an approval word in a notification."""
    nodes = workflow.get("nodes") or []
    by_name = {node.get("name"): node for node in nodes}
    approval_terms = ("approv", "approb", "revue", "review", "human")
    strong_terms = (
        "sendandwait",
        "waitforresponse",
        "approvalstatus",
        "approved",
        "rejected",
        "approuvé",
        "approuve",
        "refusé",
        "refuse",
    )
    approval_nodes = {
        node.get("name")
        for node in nodes
        if any(term in _node_text(node) for term in approval_terms)
    }
    if not approval_nodes:
        return False
    # Un mot tel que « approuver » dans le corps d'un email n'est PAS une réponse
    # humaine. Seule une opération qui attend explicitement la réponse le prouve.
    for node in nodes:
        operation = str((node.get("parameters") or {}).get("operation") or "").lower()
        if any(term in operation for term in strong_terms):
            return True

    neighbours: dict[str, set[str]] = defaultdict(set)
    for source, outputs in (workflow.get("connections") or {}).items():
        for branch in (outputs.get("main") or []):
            for link in branch or []:
                target = link.get("node")
                if target:
                    neighbours[source].add(target)
                    neighbours[target].add(source)
    for approval_name in approval_nodes:
        for neighbour_name in neighbours.get(approval_name, set()):
            neighbour = by_name.get(neighbour_name) or {}
            typ = (neighbour.get("type") or "").lower()
            text = _node_text(neighbour)
            is_control = typ.endswith((".wait", ".formtrigger", ".if", ".switch"))
            if is_control and (
                typ.endswith((".wait", ".formtrigger"))
                or any(term in text for term in approval_terms + strong_terms)
            ):
                return True
    return False


def capabilities(workflow: dict[str, Any]) -> set[str]:
    """Return deterministic capabilities evidenced by workflow nodes."""
    blob = "\n".join(_node_text(n) for n in workflow.get("nodes") or [])
    found = {
        name
        for name, patterns in CAPABILITY_PATTERNS.items()
        if name != "human_approval"
        if any(pattern in blob for pattern in patterns)
    }
    if _has_human_approval_gate(workflow):
        found.add("human_approval")
    return found


def load_workflow(path: pathlib.Path) -> dict[str, Any] | None:
    """Load a raw or wrapped workflow result without executing any provider call."""
    if not path.exists():
        return None
    raw = path.read_text()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return extract_json(raw)
    if isinstance(obj, dict) and isinstance(obj.get("workflow"), dict):
        return obj["workflow"]
    return obj if isinstance(obj, dict) else None


def load_execution_results(outputs: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Read executor.py's portable _exec_results.json, if it is available."""
    path = outputs / "_exec_results.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, list):
        raise TypeError(f"{path} doit contenir une liste")
    return {
        str(row.get("id")): row
        for row in data
        if isinstance(row, dict) and row.get("id")
    }


def execution_status(result: dict[str, Any] | None) -> str:
    """Normalize executor verdicts without treating a boundary as a pass."""
    if not result:
        return "not_run"
    verdict = str(result.get("verdict") or result.get("status") or "").upper()
    if verdict in EXECUTION_PASS:
        return "passed"
    if verdict in EXECUTION_CONDITIONAL:
        return "conditional"
    return "failed"


def grade_case(
    case: dict[str, Any],
    workflow: dict[str, Any] | None,
    catalog: set[str],
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Grade one case on syntax, required business roles, safety and execution."""
    static = grade(workflow, catalog)
    found = capabilities(workflow or {})
    required = set(case["required_capabilities"])
    missing = sorted(required - found)
    n_nodes = len((workflow or {}).get("nodes") or [])
    too_small = n_nodes < int(case["min_nodes"])
    run = execution_status(execution)
    technical_ok = bool(
        static["l1_structure"] and static["l2_nodes_exist"] and not too_small
    )
    business_ok = not missing
    safety_required = SAFETY_MODE_REQUIREMENTS[case["safety_mode"]]
    safety_missing = sorted(safety_required - found)
    safety_ok = not safety_missing
    client_ready = technical_ok and business_ok and safety_ok and run == "passed"
    return {
        "id": case["id"],
        "family": case["family"],
        "split": case["split"],
        "n_nodes": n_nodes,
        "min_nodes": case["min_nodes"],
        "l1_structure": static["l1_structure"],
        "l2_nodes_exist": static["l2_nodes_exist"],
        "unknown_nodes": static["unknown_nodes"],
        "found_capabilities": sorted(found),
        "missing_capabilities": missing,
        "safety_mode": case["safety_mode"],
        "missing_safety_capabilities": safety_missing,
        "too_small": too_small,
        "technical_ok": technical_ok,
        "business_ok": business_ok,
        "safety_ok": safety_ok,
        "execution": run,
        "client_ready": client_ready,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per family/split while preserving the raw per-case evidence."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(row["family"], row["split"])].append(row)

    def rates(items: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(items)
        ready = sum(r["client_ready"] for r in items)
        return {
            "n": n,
            "technical_ok": sum(r["technical_ok"] for r in items),
            "business_ok": sum(r["business_ok"] for r in items),
            "execution_passed": sum(r["execution"] == "passed" for r in items),
            "client_ready": ready,
            "client_ready_rate": round(ready / n, 4) if n else 0,
            "client_ready_lower_95": round(wilson_lower_bound(ready, n), 4),
        }

    return {
        "families": {
            f"{family}:{split}": rates(items)
            for (family, split), items in sorted(groups.items())
        },
        "overall": rates(rows),
        "failure_capabilities": Counter(
            cap for row in rows for cap in row["missing_capabilities"]
        ).most_common(),
    }


def markdown_report(
    summary: dict[str, Any], rows: list[dict[str, Any]], label: str
) -> str:
    """Render a report suitable for a benchmark commit or investor appendix."""
    lines = [
        f"# Family benchmark — {label}",
        "",
        (
            "`client_ready` exige structure, nodes réels, contrat métier, "
            "politique de sûreté adaptée et exécution réelle verte."
        ),
        "",
        "| Famille / split | N | Technique | Métier | Exécutés | Client-prêt | Borne 95 % |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for key, result in summary["families"].items():
        n = result["n"]
        lines.append(
            "| " + key + f" | {n} | {result['technical_ok']}/{n} | "
            f"{result['business_ok']}/{n} | {result['execution_passed']}/{n} | "
            f"{result['client_ready']}/{n} ({result['client_ready_rate']:.0%}) | "
            f"{result['client_ready_lower_95']:.0%} |"
        )
    failures = summary["failure_capabilities"]
    if failures:
        lines += ["", "## Contrats métier manquants", ""]
        lines += [f"- `{cap}` : {count}" for cap, count in failures]
    not_ready = [r for r in rows if not r["client_ready"]]
    if not_ready:
        lines += ["", "## Cas non client-prêts", ""]
        for row in not_ready:
            reasons = []
            if row["missing_capabilities"]:
                reasons.append("manque " + ", ".join(row["missing_capabilities"]))
            if row["missing_safety_capabilities"]:
                reasons.append("sûreté manque " + ", ".join(
                    row["missing_safety_capabilities"]
                ))
            if row["too_small"]:
                reasons.append(f"{row['n_nodes']} nœuds < {row['min_nodes']}")
            if row["execution"] != "passed":
                reasons.append("exécution " + row["execution"])
            lines.append(f"- `{row['id']}` — {'; '.join(reasons)}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=pathlib.Path, default=DEFAULT_CASES)
    parser.add_argument(
        "--outputs",
        type=pathlib.Path,
        help="dossier de <id>.json et éventuellement _exec_results.json",
    )
    parser.add_argument(
        "--report",
        type=pathlib.Path,
        help="écrit le rapport JSON; un .md voisin est aussi créé",
    )
    parser.add_argument("--label", default="Fluxo")
    parser.add_argument(
        "--list", action="store_true", help="affiche le corpus sans le noter"
    )
    args = parser.parse_args()
    cases = load_cases(args.cases)
    if args.list:
        for family in sorted({c["family"] for c in cases}):
            fam = [c for c in cases if c["family"] == family]
            print(f"{family}: {len(fam)} cas — " + ", ".join(c["id"] for c in fam))
        return
    if not args.outputs:
        raise SystemExit("--outputs est requis sauf avec --list")

    catalog = set(json.loads((HERE / "nodes_catalog.json").read_text()))
    executions = load_execution_results(args.outputs)
    rows = [
        grade_case(
            case,
            load_workflow(args.outputs / f"{case['id']}.json"),
            catalog,
            executions.get(case["id"]),
        )
        for case in cases
    ]
    summary = summarize(rows)
    report = {
        "benchmark_version": "families-v2",
        "label": args.label,
        "summary": summary,
        "cases": rows,
    }
    text = markdown_report(summary, rows, args.label)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        args.report.with_suffix(".md").write_text(text)
        print(f"JSON -> {args.report}")
        print(f"Markdown -> {args.report.with_suffix('.md')}")
    print(text)


if __name__ == "__main__":
    main()
