from __future__ import annotations

from collections import Counter
import json
import pathlib

import pytest

from eval.planner_candidate_benchmark import (
    WORKFLOWS,
    BenchmarkCase,
    _CaseUsage,
    load_market_workflows,
    run,
)
from eval.action_candidate_planner import CandidateActionCatalog, detects_pure_compute_request
from eval.managed_action_catalog import ManagedActionCatalog


def test_development_benchmark_is_stratified_and_unique() -> None:
    assert len(WORKFLOWS) == 30
    assert all(isinstance(case, BenchmarkCase) for case in WORKFLOWS)
    assert len({case.case_id for case in WORKFLOWS}) == 30
    assert Counter(case.stratum for case in WORKFLOWS) == {
        "certified_core": 10,
        "long_tail_candidate": 10,
        "composition": 10,
    }


def test_development_benchmark_never_contains_real_client_values() -> None:
    joined = "\n".join(
        f"{case.request}\n{case.answers}" for case in WORKFLOWS
    ).lower()
    assert "@gmail.com" not in joined
    assert "api_key" not in joined
    assert "bearer " not in joined
    assert all(case.family and case.request and case.answers for case in WORKFLOWS)


def test_each_stratum_is_an_independent_ten_case_slice() -> None:
    for stratum in ("certified_core", "long_tail_candidate", "composition"):
        selected = tuple(case for case in WORKFLOWS if case.stratum == stratum)
        assert len(selected) == 10
        assert all(case.stratum == stratum for case in selected)


def test_external_apps_prevent_false_pure_compute_routing() -> None:
    case = next(row for row in WORKFLOWS if row.case_id == "crm_deduplicate")
    catalog = CandidateActionCatalog.from_file(
        pathlib.Path("data/managed_action_candidates.json")
    )
    managed = ManagedActionCatalog.from_file("data/managed_actions.local.json")
    apps = catalog.requested_apps(
        case.request, case.answers,
        extra_apps=(contract.app for contract in managed.contracts("composio")),
    )

    assert "hubspot" in apps
    assert detects_pure_compute_request(case.request, case.answers) is True
    assert detects_pure_compute_request(
        case.request, case.answers, external_apps_present=bool(apps),
    ) is False


def test_planner_escalates_after_a_premature_missing_value(monkeypatch) -> None:
    replies = iter((
        json.dumps({
            "covered": True,
            "certified_operations": ["hubspot.list_contacts"],
            "candidate_actions": [],
            "internal_capabilities": ["compute.transform"],
            "missing_capabilities": [],
        }),
        json.dumps({
            "applicable": False,
            "candidate_actions": [],
            "missing_values": [{
                "key": "contact_source",
                "question": "Quelle source faut-il utiliser ?",
            }],
        }),
        json.dumps({
            "applicable": True,
            "name": "Doublons HubSpot",
            "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
            "steps": [
                {
                    "step_id": "contacts", "operation": "hubspot.list_contacts",
                    "inputs": {"limit": 100}, "depends_on": [],
                },
                {
                    "step_id": "normalize", "operation": "compute.transform",
                    "kind": "code", "runtime": "python",
                    "runtime_version": "1.0.0",
                    "source": "import json,sys; print(json.dumps({}))",
                    "inputs": {"rows": {"$ref": {"step": "contacts", "path": []}}},
                    "depends_on": ["contacts"],
                },
            ],
            "mini_software": None,
        }),
    ))
    monkeypatch.setattr(
        "eval.planner_candidate_benchmark._generate",
        lambda *_args, **_kwargs: (next(replies), 0.01),
    )
    case = next(row for row in WORKFLOWS if row.case_id == "crm_deduplicate")

    report = run(
        ("weak", "strong"), pathlib.Path("data/managed_action_candidates.json"),
        pathlib.Path("data/managed_actions.local.json"), workflows=(case,),
    )

    assert report["summary"]["plans_compiled"] == 1
    assert report["results"][0]["attempts"] == 2


def test_case_usage_prefers_complete_provider_cost() -> None:
    usage = _CaseUsage()
    on_usage, on_details = usage.callbacks("deepseek/deepseek-v4-flash-0731")
    on_usage("deepseek/deepseek-v4-flash-0731", 1_000, 500)
    on_details({"cost": 0.000123})

    assert usage.report() == {
        "llm_calls": 1,
        "input_tokens": 1_000,
        "output_tokens": 500,
        "provider_usd": 0.000123,
        "cost_source": "provider_usage",
    }


def test_case_usage_falls_back_if_one_call_has_no_provider_cost() -> None:
    usage = _CaseUsage()
    first_usage, first_details = usage.callbacks("deepseek/deepseek-v4-flash-0731")
    first_usage("deepseek/deepseek-v4-flash-0731", 1_000, 500)
    first_details({"cost": 0.000123})
    second_usage, second_details = usage.callbacks("deepseek/deepseek-v4-flash-0731")
    second_usage("deepseek/deepseek-v4-flash-0731", 500, 250)
    second_details({})

    assert usage.report()["provider_usd"] == 0.00027
    assert usage.report()["cost_source"] == "catalog_estimate"


def test_market_loader_is_bounded_and_drops_source_metadata(tmp_path) -> None:
    path = tmp_path / "market.jsonl"
    rows = [
        {"id": "a", "domain": "sales", "prompt": "Liste mes prospects",
         "source": "must-never-reach-report"},
        {"id": "b", "domain": "support", "prompt": "Résume les tickets",
         "source": "must-never-reach-report"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    cases = load_market_workflows(path, limit=1)

    assert cases == (BenchmarkCase(
        "market-a", "market_discovery", "sales", "Liste mes prospects",
        "Ne rien exécuter. Sélectionner seulement les capacités exactes et "
        "signaler toute valeur propre au client qui manque.",
    ),)
    assert "must-never-reach-report" not in repr(cases)


def test_market_loader_rejects_invalid_or_unbounded_input(tmp_path) -> None:
    path = tmp_path / "market.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="cas marché invalide"):
        load_market_workflows(path)
    with pytest.raises(ValueError, match="corpus marché invalide"):
        load_market_workflows(path, limit=201)
