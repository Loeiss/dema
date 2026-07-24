import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import family_benchmark as fb
import campaign


def _node(name, typ, **parameters):
    return {"name": name, "type": typ, "parameters": parameters}


def _document_workflow(with_approval=True):
    nodes = [
        _node("Facture Gmail", "n8n-nodes-base.gmailTrigger"),
        _node("Extraire facture IA", "@n8n/n8n-nodes-langchain.openAi"),
        _node("Contrôle cohérence", "n8n-nodes-base.code"),
        _node("Rapprocher QuickBooks", "n8n-nodes-base.quickbooks"),
        _node("Journal audit", "n8n-nodes-base.googleSheets"),
    ]
    if with_approval:
        nodes.append(_node("Revue humaine approbation", "n8n-nodes-base.slack"))
    return {"name": "Factures", "nodes": nodes, "connections": {}}


def test_family_corpus_is_balanced_and_frozen():
    cases = fb.load_cases()
    assert len(cases) == 12
    assert {c["family"] for c in cases} == {
        "document_ops",
        "revenue_ops",
        "ecommerce_ops",
    }
    for family in {c["family"] for c in cases}:
        assert sum(c["family"] == family and c["split"] == "dev" for c in cases) == 2
        assert (
            sum(c["family"] == family and c["split"] == "holdout" for c in cases) == 2
        )


def test_wilson_bound_blocks_small_sample_marketing_claims():
    assert fb.wilson_lower_bound(4, 4) < 0.60
    assert fb.wilson_lower_bound(97, 100) < 0.92
    assert fb.wilson_lower_bound(970, 1000) > 0.95


def test_campaign_filters_dev_without_touching_holdout(tmp_path):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        '{"id":"dev","prompt":"A","split":"dev"}\n'
        '{"id":"holdout","prompt":"B","split":"holdout"}\n'
    )
    assert [row["id"] for row in campaign.load_corpus(corpus, "dev")] == ["dev"]
    assert [row["id"] for row in campaign.load_corpus(corpus, "holdout")] == ["holdout"]


def test_campaign_creates_isolated_result_directories(tmp_path, monkeypatch):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text('{"id":"dev","prompt":"A","split":"dev"}\n')
    state = tmp_path / "nested" / "state.json"
    results = tmp_path / "nested" / "results.jsonl"
    monkeypatch.setattr(campaign, "load_corpus", lambda *_: [])
    campaign.run(0, False, corpus_path=corpus, state_path=state,
                 results_path=results, split="dev")
    assert state.parent.is_dir() and results.parent.is_dir()
    progress = state.with_name(state.stem + "_progress.json")
    assert json.loads(progress.read_text())["status"] == "completed"


def test_document_case_requires_business_roles_and_execution():
    case = {
        "id": "x",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 5,
        "required_capabilities": [
            "document_input",
            "ai_extraction",
            "validation",
            "reconciliation",
            "human_approval",
            "audit",
        ],
    }
    wf = _document_workflow()
    catalog = {n["type"] for n in wf["nodes"]}
    no_run = fb.grade_case(case, wf, catalog)
    assert no_run["technical_ok"] is True
    assert no_run["business_ok"] is True
    assert no_run["execution"] == "not_run"
    assert no_run["client_ready"] is False

    done = fb.grade_case(case, wf, catalog, {"verdict": "RUNS-CLEAN"})
    assert done["client_ready"] is True


def test_missing_approval_never_becomes_client_ready():
    case = {
        "id": "x",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 5,
        "required_capabilities": [
            "document_input",
            "ai_extraction",
            "validation",
            "reconciliation",
            "human_approval",
            "audit",
        ],
    }
    wf = _document_workflow(with_approval=False)
    result = fb.grade_case(
        case, wf, {n["type"] for n in wf["nodes"]}, {"verdict": "RUNS-CLEAN"}
    )
    assert "human_approval" in result["missing_capabilities"]
    assert result["safety_ok"] is False
    assert result["client_ready"] is False
