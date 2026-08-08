"""Closed data-flow subclasses: detector, deterministic repair and abstention."""
from __future__ import annotations

import copy
import pathlib
import sys


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from dataflow_fix import (fix_canonical_field_refs, fix_post_action_context_refs,
                          fix_unmerged_code_inputs)  # noqa: E402
from dataflow_lint import canonical_field_defects, unmerged_input_defects  # noqa: E402
from prod_lint import lint  # noqa: E402


def _code(name: str, source: str, position=None) -> dict:
    return {
        "name": name,
        "type": "n8n-nodes-base.code",
        "typeVersion": 2,
        "position": position or [0, 0],
        "parameters": {"jsCode": source},
    }


def test_canonical_field_detector_corrector_and_idempotence():
    wf = {
        "nodes": [
            _code("Produire", "return [{json:{order_id:'A-1', total:12}}];"),
            _code("Consommer", (
                "const local = $json.orderId;\n"
                "const named = $('Produire').item.json.orderId;\n"
                "return [{json:{local,named}}];"
            )),
        ],
        "connections": {"Produire": {"main": [[{
            "node": "Consommer", "type": "main", "index": 0,
        }]]}},
    }

    defects = canonical_field_defects(wf)

    assert len(defects) == 2
    assert {defect["subclass"] for defect in defects} == {"canonical_field"}
    assert fix_canonical_field_refs(wf) == 1
    code = wf["nodes"][1]["parameters"]["jsCode"]
    assert "$json.order_id" in code
    assert "$('Produire').item.json.order_id" in code
    assert canonical_field_defects(wf) == []
    assert fix_canonical_field_refs(wf) == 0


def test_canonical_field_repair_abstains_when_contract_is_ambiguous_or_opaque():
    ambiguous = {
        "nodes": [
            _code("Produire", "return [{json:{order_id:'A', orderid:'B'}}];"),
            _code("Consommer", "return [{json:{id:$json.orderId}}];"),
        ],
        "connections": {"Produire": {"main": [[{
            "node": "Consommer", "type": "main", "index": 0,
        }]]}},
    }
    opaque = {
        "nodes": [
            {"name": "API", "type": "n8n-nodes-base.httpRequest",
             "parameters": {"url": "https://example.com"}},
            _code("Consommer", "return [{json:{id:$json.orderId}}];"),
        ],
        "connections": {"API": {"main": [[{
            "node": "Consommer", "type": "main", "index": 0,
        }]]}},
    }
    comment_only = {
        "nodes": [
            _code("Produire", "return [{json:{order_id:'A'}}];"),
            _code("Consommer", "// ancien champ: $json.orderId\nreturn $input.all();"),
        ],
        "connections": {"Produire": {"main": [[{
            "node": "Consommer", "type": "main", "index": 0,
        }]]}},
    }

    for workflow in (ambiguous, opaque, comment_only):
        before = copy.deepcopy(workflow)
        assert canonical_field_defects(workflow) == []
        assert fix_canonical_field_refs(workflow) == 0
        assert workflow == before


def test_multi_input_aggregator_gets_explicit_append_merge():
    wf = {
        "nodes": [
            _code("Source A", "return [{json:{a:1}}];", [0, -100]),
            _code("Source B", "return [{json:{b:2}}];", [0, 100]),
            _code("Agrégat", (
                "const items=$input.all().map(i => i.json); "
                "return [{json:{count:items.length, items}}];"
            ), [440, 0]),
            _code("Audit", "return $input.all();", [220, 200]),
        ],
        "connections": {
            "Source A": {"main": [[
                {"node": "Agrégat", "type": "main", "index": 0},
                {"node": "Audit", "type": "main", "index": 0},
            ]]},
            "Source B": {"main": [[
                {"node": "Agrégat", "type": "main", "index": 0},
            ]]},
        },
    }

    assert len(unmerged_input_defects(wf)) == 1
    assert fix_unmerged_code_inputs(wf) == 1
    merge = next(node for node in wf["nodes"]
                 if node["name"].startswith("Fusion données pour Agrégat"))
    assert merge["parameters"] == {"mode": "append", "numberInputs": 2}
    assert merge["typeVersion"] == 3.2
    assert wf["connections"][merge["name"]]["main"][0][0]["node"] == "Agrégat"
    links_a = wf["connections"]["Source A"]["main"][0]
    assert any(link["node"] == "Audit" for link in links_a)
    assert {(source, link["index"])
            for source in ("Source A", "Source B")
            for output in wf["connections"][source]["main"]
            for link in output if link["node"] == merge["name"]} == {
                ("Source A", 0), ("Source B", 1),
            }
    assert unmerged_input_defects(wf) == []
    assert fix_unmerged_code_inputs(wf) == 0


def test_multi_input_repair_does_not_guess_without_all_items_intent():
    wf = {
        "nodes": [
            _code("A", "return [{json:{a:1}}];"),
            _code("B", "return [{json:{b:1}}];"),
            _code("C", "return [{json:{a:$json.a}}];"),
        ],
        "connections": {
            "A": {"main": [[{"node": "C", "type": "main", "index": 0}]]},
            "B": {"main": [[{"node": "C", "type": "main", "index": 0}]]},
        },
    }

    before = copy.deepcopy(wf)
    assert unmerged_input_defects(wf) == []
    assert fix_unmerged_code_inputs(wf) == 0
    assert wf == before


def test_post_action_context_detector_corrector_and_idempotence():
    wf = {
        "nodes": [
            _code("Préparer métier", (
                "return [{json:{customer:'Ada', territory:'EU'}}];"
            )),
            {
                "name": "Envoyer Gmail",
                "type": "n8n-nodes-base.gmail",
                "parameters": {"operation": "send", "sendTo": "test@example.com"},
            },
            _code("Journaliser", (
                "const customer = $json.customer;\n"
                "return [{json:{...$json, customer, territory:$json?.territory}}];"
            )),
        ],
        "connections": {
            "Préparer métier": {"main": [[{
                "node": "Envoyer Gmail", "type": "main", "index": 0,
            }]]},
            "Envoyer Gmail": {"main": [[{
                "node": "Journaliser", "type": "main", "index": 0,
            }]]},
        },
    }

    assert any("lit $json après l'envoi" in issue["msg"] for issue in lint(wf))
    assert fix_post_action_context_refs(wf) == 1
    code = wf["nodes"][2]["parameters"]["jsCode"]
    assert "$('Préparer métier').item.json.customer" in code
    assert "$('Préparer métier').item.json.territory" in code
    assert "...$('Préparer métier').item.json" in code
    assert not any("lit $json après l'envoi" in issue["msg"] for issue in lint(wf))
    assert fix_post_action_context_refs(wf) == 0


def test_post_action_context_repair_abstains_on_ambiguous_action_input():
    wf = {
        "nodes": [
            _code("A", "return [{json:{customer:'A'}}];"),
            _code("B", "return [{json:{customer:'B'}}];"),
            {"name": "Slack", "type": "n8n-nodes-base.slack",
             "parameters": {"select": "channel", "text": "ok"}},
            _code("Après", "return [{json:{customer:$json.customer}}];"),
        ],
        "connections": {
            "A": {"main": [[{"node": "Slack", "type": "main", "index": 0}]]},
            "B": {"main": [[{"node": "Slack", "type": "main", "index": 1}]]},
            "Slack": {"main": [[{"node": "Après", "type": "main", "index": 0}]]},
        },
    }

    before = copy.deepcopy(wf)
    assert fix_post_action_context_refs(wf) == 0
    assert wf == before


def test_new_dataflow_repairs_have_zero_false_positive_on_certified_skeletons():
    store = ROOT / "data" / "skeletons.jsonl"
    if not store.exists():
        return
    import json

    touched = 0
    for line in store.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        workflow = copy.deepcopy(json.loads(line).get("workflow") or {})
        touched += fix_canonical_field_refs(workflow)
        touched += fix_unmerged_code_inputs(workflow)
        touched += fix_post_action_context_refs(workflow)
    assert touched == 0, f"{touched} retouche(s) sur squelettes certifiés"
