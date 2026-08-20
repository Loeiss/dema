#!/usr/bin/env python3
"""Read-only control plane for the Fluxo engine improvement loop.

This script does not call a model and never mutates production knowledge. It turns
the existing corpus, campaign results, lessons, repair pairs and delivery telemetry
into one evidence snapshot before another paid campaign is launched.
"""
from __future__ import annotations

import argparse
import importlib.util
from collections import Counter
import json
import pathlib
import sys
from typing import Any

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from data_paths import resolve_data_dir, telemetry_path  # noqa: E402
DEFAULT_DEV_RESULTS = HERE / "results" / "families_dev.jsonl"


def load_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    """Load valid JSON objects from an append-only JSONL file."""
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def latest_by_id(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the latest campaign result per case id."""
    latest: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        case_id = str(row.get("id") or f"row-{index}")
        latest[case_id] = row
    return list(latest.values())


def repair_outcome_stats(repair_rows: list[dict[str, Any]],
                         outcome_rows: list[dict[str, Any]]) -> dict[str, int]:
    """Join append-only repair events to their final build verdict by ``build_id``."""
    outcomes = {str(row.get("build_id")): row for row in outcome_rows
                if row.get("build_id")}
    linked = [row for row in repair_rows
              if row.get("build_id") and str(row["build_id"]) in outcomes]
    ready = [row for row in linked
             if outcomes[str(row["build_id"])].get("deliverable") is True]
    return {
        "pairs": len(repair_rows),
        "outcome_linked": len(linked),
        "ready_linked": len(ready),
        "build_outcomes": len(outcomes),
    }


def repair_router_stats(repair_rows: list[dict[str, Any]],
                        outcome_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return outcome-based evidence that can safely inform repair routing."""
    from repair_router import classify_issue, repair_class_stats

    categories = Counter(
        classify_issue(row.get("issue") or {}) for row in repair_rows
        if row.get("issue")
    )
    classes = repair_class_stats(repair_rows, outcome_rows)
    return {
        "categories": dict(categories),
        "classes": classes,
        "validated_classes": [row["cls"] for row in classes if row["validated"]],
    }


def build_snapshot(dev_results: pathlib.Path = DEFAULT_DEV_RESULTS,
                   data_dir: str | pathlib.Path | None = None) -> dict[str, Any]:
    """Assemble the current evidence without spending API credits.

    ``coverage`` is also the name of the common pytest coverage package.  Load
    Fluxo's diagnostic module by path so a pre-imported third-party package can
    never shadow ``eval/coverage.py`` during tests or operator runs.
    """
    coverage_spec = importlib.util.spec_from_file_location(
        "fluxo_eval_coverage", HERE / "coverage.py"
    )
    if coverage_spec is None or coverage_spec.loader is None:
        raise RuntimeError("module de couverture Fluxo introuvable")
    fluxo_coverage = importlib.util.module_from_spec(coverage_spec)
    coverage_spec.loader.exec_module(fluxo_coverage)
    from family_benchmark import load_cases

    cases = load_cases()
    dev_cases = [case for case in cases if case["split"] == "dev"]
    holdout_cases = [case for case in cases if case["split"] == "holdout"]
    dev_rows = latest_by_id(load_jsonl(dev_results))
    outcomes = Counter(str(row.get("client") or "inconnu") for row in dev_rows)
    evaluated = {str(row.get("id")) for row in dev_rows if row.get("id")}

    failure_map = fluxo_coverage.analyze()
    top_failures = failure_map.get("classes") or []
    selected_data_dir = resolve_data_dir(data_dir)
    repair_rows = load_jsonl(telemetry_path("repair_pairs.jsonl", selected_data_dir))
    outcome_rows = load_jsonl(telemetry_path("repair_outcomes.jsonl", selected_data_dir))
    repair_stats = repair_outcome_stats(repair_rows, outcome_rows)
    router_stats = repair_router_stats(repair_rows, outcome_rows)
    delivery_rows = load_jsonl(telemetry_path("delivery_quality.jsonl", selected_data_dir))
    holdout_rows: list[dict[str, Any]] = []
    for path in (HERE / "results").glob("*holdout*.jsonl"):
        holdout_rows.extend(load_jsonl(path))

    return {
        "telemetry": {"data_dir": str(selected_data_dir)},
        "corpus": {
            "dev": len(dev_cases),
            "holdout": len(holdout_cases),
            "families": sorted({case["family"] for case in cases}),
        },
        "dev": {
            "evaluated": len(evaluated),
            "missing": sorted({case["id"] for case in dev_cases} - evaluated),
            "outcomes": dict(outcomes),
            "client_ready_rate": round(
                outcomes.get("client_pret", 0) / max(len(dev_rows), 1), 4
            ),
        },
        "failures": {
            "lessons": failure_map.get("total_lessons", 0),
            "issues": failure_map.get("total_issues", 0),
            "top": top_failures[:6],
        },
        "repairs": repair_stats,
        "repair_router": router_stats,
        "delivery": {
            "builds": len(delivery_rows),
            "ready": sum(row.get("deliverable") is True for row in delivery_rows),
            "drafts": sum(row.get("deliverable") is False for row in delivery_rows),
        },
        "holdout_observations": len(latest_by_id(holdout_rows)),
    }


def render_markdown(snapshot: dict[str, Any]) -> str:
    """Render an actionable report with explicit promotion gates."""
    corpus = snapshot["corpus"]
    dev = snapshot["dev"]
    telemetry = snapshot.get("telemetry") or {}
    repairs = snapshot["repairs"]
    router = snapshot.get("repair_router") or {}
    delivery = snapshot["delivery"]
    lines = [
        "# État de la pipeline d’amélioration Fluxo",
        "",
        "Rapport déterministe : aucun appel LLM, aucune mutation du moteur.",
        "",
        "## Preuves disponibles",
        "",
        f"- Source d'apprentissage : `{telemetry.get('data_dir', 'data/')}`.",
        f"- Corpus familles : **{corpus['dev']} dev / {corpus['holdout']} holdout** "
        f"sur {len(corpus['families'])} familles.",
        f"- Dev exécuté : **{dev['evaluated']}/{corpus['dev']}** ; "
        f"client-prêt : **{dev['client_ready_rate']:.0%}**.",
        f"- Réparations capturées : **{repairs['pairs']}**, dont "
        f"**{repairs['outcome_linked']}** reliées à un résultat final et "
        f"**{repairs.get('ready_linked', 0)}** terminées par un livrable prêt.",
        f"- Télémétrie de livraison : **{delivery['builds']}** builds "
        f"({delivery['ready']} prêts, {delivery['drafts']} brouillons).",
        f"- Observations holdout déjà présentes : **{snapshot['holdout_observations']}**.",
    ]
    categories = router.get("categories") or {}
    validated = router.get("validated_classes") or []
    if categories:
        lines.append("- Erreurs routées : " + ", ".join(
            f"**{count}** {name}" for name, count in sorted(categories.items())
        ) + ".")
    lines.append("- Classes de réparation validées par résultats finaux : " + (
        ", ".join(f"`{name}`" for name in validated) if validated
        else "aucune : le moteur conserve le contrôle déterministe + LLM ciblé."
    ))
    if dev["missing"]:
        lines.append("- Cas dev manquants : " + ", ".join(f"`{x}`" for x in dev["missing"]) + ".")
    lines += ["", "## Classes d’échec dominantes", ""]
    for row in snapshot["failures"]["top"]:
        lines.append(
            f"- **{row['count']}** ({row['pct']} %) — {row['label']}"
            + (" — marquée lacune" if row.get("gap") else "")
        )
    lines += [
        "",
        "## Portes de promotion",
        "",
        "1. **Instrumentation** — chaque réparation porte `build_id`, classe, nœud, "
        "défaut avant/après et résultat final. Tant que ce lien manque, une réparation "
        "existante n’est pas considérée comme une classe fermée.",
        "2. **Dev** — 100 % des cas exécutés, au moins 30 cas représentatifs par "
        "archétype, puis ≥96 % client-prêt sans nœud rouge sur trois répétitions avant "
        "tout holdout.",
        "3. **Modèle par rôle** — au moins trois tâches et trois répétitions par rôle ; "
        "parse, lint et exécution déterministes. Une erreur fournisseur ne vaut jamais 0.",
        "4. **Cascade complète** — comparaison appariée sur les mêmes cas : qualité "
        "client-prêt d’abord, puis coût médian et latence p95. Aucun modèle n’est promu "
        "sur un seul score de plan ou de code.",
        "5. **Holdout** — un seul passage sur une version gelée. Tout échec devient le "
        "dev de la version suivante et impose un nouveau holdout.",
        "6. **Canary produit** — 10 % des builds, avec retour automatique à la cascade "
        "courante si le taux client-prêt baisse ou si le coût p95 augmente.",
        "",
        "## Prochaine action recommandée",
        "",
        "Fermer réellement la classe **flux de données** avant d’acheter davantage de "
        "tokens : contrat de champs par nœud, fixtures par branche, détecteur, correcteur "
        "et tests. Sa récurrence après réparation doit tomber sur le dev gelé ; la simple "
        "présence d’un lint ne suffit pas.",
    ]
    return "\n".join(lines) + "\n"


def atomic_write(path: pathlib.Path, content: str) -> None:
    """Write a report atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev-results", type=pathlib.Path, default=DEFAULT_DEV_RESULTS)
    parser.add_argument("--data-dir", type=pathlib.Path,
                        help="dossier data/ du serveur Fluxo à analyser (sinon FLUXO_DATA_DIR)")
    parser.add_argument("--report", type=pathlib.Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    snapshot = build_snapshot(args.dev_results, args.data_dir)
    output = json.dumps(snapshot, ensure_ascii=False, indent=2) if args.json else render_markdown(snapshot)
    if args.report:
        atomic_write(args.report, output + ("\n" if args.json else ""))
    print(output)


if __name__ == "__main__":
    main()
