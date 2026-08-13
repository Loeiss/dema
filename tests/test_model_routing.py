"""Difficulty-stratified model routing must stay measurable and opt-in."""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.request


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))
sys.path.insert(0, str(HERE / "site"))

from model_routing import assess_workflow_difficulty  # noqa: E402
import server  # noqa: E402


SIMPLE = (
    "Quand quelqu'un remplit le formulaire de mon site avec nom, email et message, "
    "ajoute une ligne dans Google Sheets et envoie un accusé de réception Gmail."
)
MEDIUM = (
    "Tous les matins, lis les emails Gmail non lus, fais classer chaque email par IA "
    "(urgent, normal ou pub), poste les urgents sur Slack, archive les pubs et envoie "
    "un récapitulatif."
)
HARD = (
    "Récupère les contacts HubSpot et les paiements Stripe, croise-les par email, "
    "score par IA, alerte les VIP sur Slack, journalise dans Google Sheets et envoie "
    "un récap Gmail. Ne crée jamais de doublon."
)


def test_difficulty_uses_structural_signals_not_prompt_length_only():
    assert assess_workflow_difficulty(SIMPLE)["tier"] == "simple"
    assert assess_workflow_difficulty(MEDIUM)["tier"] == "medium"
    hard = assess_workflow_difficulty(HARD)
    assert hard["tier"] == "hard"
    assert hard["features"]["joins"] is True
    assert hard["features"]["stateful"] is True

    long_but_linear = "Envoie la météo de Paris par Gmail. " + (
        "Le texte doit rester clair et poli. " * 40
    )
    assert len(long_but_linear) > 900
    assert assess_workflow_difficulty(long_but_linear)["tier"] == "simple"

    generic_account_inventory = (
        "Canal Slack #general ; classeur Google Sheets ; dossier Google Drive ; "
        "compte Gmail ; base Notion."
    )
    assert assess_workflow_difficulty(
        SIMPLE, generic_account_inventory,
        {"services_nommes": ["Google Sheets", "Gmail"]},
    )["tier"] == "simple"


def test_short_bidirectional_stateful_sync_is_hard():
    result = assess_workflow_difficulty(
        "Synchronisation bidirectionnelle HubSpot Salesforce, sans doublon ni boucle "
        "infinie; si un contact manque, le créer puis journaliser chaque changement."
    )
    assert result["tier"] == "hard"
    assert result["score"] >= 7


def test_three_step_cross_service_transaction_is_medium():
    result = assess_workflow_difficulty(
        "Quand Stripe confirme un paiement : 1) chercher le client QuickBooks, "
        "2) créer le reçu de vente, 3) enregistrer séparément les frais Stripe."
    )
    assert result["tier"] == "medium"
    assert result["features"]["numbered_steps"] == 3


def test_agentic_guarded_autonomy_is_hard_even_when_prompt_is_short():
    result = assess_workflow_difficulty(
        "Un agent IA prépare une réponse Shopify et choisit entre information, "
        "geste commercial proposé ou ticket Zendesk. Aucune compensation ne doit "
        "être exécutée automatiquement. Journaliser la décision."
    )
    assert result["features"]["agentic"] is True
    assert result["features"]["safety"] is True
    assert result["tier"] == "hard"


def test_invalid_long_json_gets_targeted_syntax_repair(monkeypatch):
    calls = []

    def fake_gen(prompt, model, **_kwargs):
        calls.append((prompt, model))
        return '{"name":"réparé","nodes":[{"name":"Départ","type":"n8n-nodes-base.manualTrigger","parameters":{}}],"connections":{}}'

    monkeypatch.setattr(server, "_gen_capped", fake_gen)
    logs = []
    repaired = server._repair_invalid_workflow_json(
        '{"name":"cassé","nodes":[}', logs.append
    )
    assert repaired["name"] == "réparé"
    assert calls[0][1] == server.FLASH
    assert "UNIQUEMENT la syntaxe JSON" in calls[0][0]
    assert any("graphe conservé" in line for line in logs)
    assert server._repair_invalid_workflow_json("aucun json", logs.append) is None


def test_obsolete_switch_rules_are_converted_and_idempotent():
    wf = {"nodes": [{
        "name": "Routeur VERT / ROUGE",
        "type": "n8n-nodes-base.switch",
        "typeVersion": 3,
        "parameters": {
            "rules": {"rules": [
                {"value1": "={{ $json.isCoherent }}", "operation": "equal", "value2": True},
                {"value1": "={{ $json.confiance }}", "operation": "largerEqual", "value2": 0.75},
            ], "combinator": "and"},
            "options": {"fallbackOutput": 2, "allMatchingOutputs": False},
        },
    }]}
    assert server._fix_switch_rules_schema(wf) == 1
    node = wf["nodes"][0]
    assert node["typeVersion"] == 3.2
    assert node["parameters"]["options"] == {"fallbackOutput": "extra"}
    values = node["parameters"]["rules"]["values"]
    assert len(values) == 1
    conditions = values[0]["conditions"]
    assert conditions["combinator"] == "and"
    assert conditions["conditions"][0]["operator"]["type"] == "boolean"
    assert conditions["conditions"][1]["operator"]["operation"] == "gte"
    assert server._fix_switch_rules_schema(wf) == 0


def test_flat_switch_values_become_one_current_rule_per_legacy_output():
    """La forme v3 plate doit s'activer sans changer les trois branches métier."""
    wf = {"nodes": [{
        "name": "Routage score", "type": "n8n-nodes-base.switch", "typeVersion": 3.2,
        "parameters": {"mode": "rules", "rules": {"values": [
            {"value1": "={{ $json.score }}", "operation": "largerEqual", "value2": 80},
            {"value1": "={{ $json.score }}", "operation": "largerEqual", "value2": 50},
        ]}, "options": {"fallbackOutput": "extra", "allMatchingOutputs": False}},
    }]}
    assert server._fix_switch_rules_schema(wf) == 1
    values = wf["nodes"][0]["parameters"]["rules"]["values"]
    assert len(values) == 2
    assert values[0]["conditions"]["conditions"][0]["operator"]["operation"] == "gte"
    assert values[1]["conditions"]["conditions"][0]["rightValue"] == 50
    assert wf["nodes"][0]["parameters"]["options"] == {"fallbackOutput": "extra"}
    assert server._fix_switch_rules_schema(wf) == 0


def test_market_corpus_never_under_routes_known_hard_cases():
    rows = [
        json.loads(line)
        for line in (HERE / "eval" / "corpus_market.jsonl").read_text().splitlines()
        if line.strip()
    ]
    hard = [row for row in rows if row.get("complexity") == "complexe"]
    simple = [row for row in rows if row.get("complexity") == "simple"]

    def tier(row):
        return assess_workflow_difficulty(
            row.get("prompt", ""),
            checklist={"services_nommes": row.get("tools") or []},
        )["tier"]

    assert hard and all(tier(row) == "hard" for row in hard)
    assert all(tier(row) != "hard" for row in simple)


def test_adaptive_policy_routes_full_graph_by_difficulty():
    assert server._build_ladder(
        False, False, "adaptive_v1", "simple"
    ) == [server.GPT56_LUNA, server.FLASH, server.SONNET, server.OPUS]
    assert server._build_ladder(
        False, False, "adaptive_v1", "medium"
    ) == [server.GPT56_LUNA, server.GPT56_TERRA, server.SONNET, server.KIMI_K3]
    assert server._build_ladder(
        True, False, "adaptive_v1", "hard"
    ) == [server.GPT56_TERRA, server.SONNET, server.KIMI_K3]


def test_adaptive_v2_is_quality_stratified_without_anthropic():
    expected = {
        "simple": [server.GPT56_LUNA, server.MUSE, server.GPT56_TERRA],
        "medium": [server.GPT56_TERRA, server.GPT56_LUNA, server.FLASH],
        "hard": [server.GPT56_TERRA, server.MUSE, server.KIMI_K3],
    }
    for tier, ladder in expected.items():
        actual = server._build_ladder(tier == "hard", False, "adaptive_v2", tier)
        assert actual == ladder
        assert server.SONNET not in actual
        assert server.OPUS not in actual


def test_adaptive_policy_routes_micro_roles_by_measured_strength():
    for policy in ("adaptive_v1", "adaptive_v2"):
        assert server._role_model(
            policy, "code_repair", server.FLASH, "hard"
        ) == server.FLASH
        assert server._role_model(
            policy, "config_repair", server.FLASH, "hard"
        ) == server.GPT56_LUNA
        assert server._role_model(
            policy, "critic", server.FLASH, "hard"
        ) == server.DSPRO
        assert server._role_model(
            policy, "plan", server.FLASH, "simple"
        ) == server.GPT56_LUNA
        assert server._role_model(
            policy, "plan", server.FLASH, "hard"
        ) == server.DSPRO
        assert server._role_model(
            policy, "assembly", server.GPT56_TERRA, "hard"
        ) == server.FLASH


def test_adaptive_generation_caps_provider_variance_only():
    assert server._generation_model_cap(
        server.GPT56_LUNA, "adaptive_v1", None
    ) == 90.0
    assert server._generation_model_cap(
        server.GPT56_TERRA, "adaptive_v1", None
    ) == 180.0
    assert server._generation_model_cap(
        server.MUSE, "adaptive_v2", None
    ) == 120.0
    assert server._generation_model_cap(
        server.GPT56_LUNA, "current", None
    ) == 450


def test_gpt56_production_calls_are_pinned_to_medium_reasoning(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter([
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                b'data: [DONE]\n',
            ])

    def fake_urlopen(req, **_kwargs):
        captured["body"] = json.loads(req.data)
        return FakeResponse()

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert server._or_call("test", server.GPT56_LUNA) == "ok"
    assert captured["body"]["reasoning"] == {"effort": "medium"}


def test_difficulty_is_part_of_public_job_status():
    difficulty = assess_workflow_difficulty(MEDIUM)
    payload = server._job_status_payload({"done": False, "difficulty": difficulty})
    assert payload["difficulty"] == difficulty
