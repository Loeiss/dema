import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import family_benchmark as fb
import campaign
import validator_client


def _node(name, typ, **parameters):
    return {"name": name, "type": typ, "parameters": parameters}


def _document_workflow(with_approval=False):
    nodes = [
        _node("Facture Gmail", "n8n-nodes-base.gmailTrigger"),
        _node("Extraire facture IA", "@n8n/n8n-nodes-langchain.openAi"),
        _node("Contrôle cohérence", "n8n-nodes-base.code"),
        _node("Rapprocher QuickBooks", "n8n-nodes-base.quickbooks"),
        _node("Journal audit", "n8n-nodes-base.googleSheets"),
    ]
    if with_approval:
        nodes += [
            _node("Revue humaine approbation", "n8n-nodes-base.slack"),
            _node(
                "Décision approbation",
                "n8n-nodes-base.if",
                conditions={"conditions": [{"leftValue": "={{ $json.approuve }}"}]},
            ),
        ]
    connections = {}
    if with_approval:
        connections["Revue humaine approbation"] = {
            "main": [[
                {"node": "Décision approbation", "type": "main", "index": 0}
            ]]
        }
    return {"name": "Factures", "nodes": nodes, "connections": connections}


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
    assert {c["safety_mode"] for c in cases} == {
        "autonomous",
        "guarded_autonomy",
    }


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


def test_campaign_selects_only_explicit_validated_cases():
    corpus = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert campaign.select_cases(corpus, {"b", "c"}) == [
        {"id": "b"}, {"id": "c"}
    ]
    with pytest.raises(ValueError, match="absent"):
        campaign.select_cases(corpus, {"missing"})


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


def test_campaign_default_answers_have_no_hidden_intake_call(monkeypatch):
    def unexpected_post(*_args, **_kwargs):
        raise AssertionError("/api/questions ne doit pas être appelé")

    monkeypatch.setattr(campaign, "post", unexpected_post)
    answer = campaign._answers_for("Automatise mes factures")
    assert "ressources de test" in answer.lower()


def test_campaign_answers_use_provisioned_slack_channel(monkeypatch):
    """The synthetic client must not claim a channel absent from the test tenant."""
    monkeypatch.setattr(campaign, "_test_resources", lambda: {
        "slackChannelName": "nouveau-canal", "testEmail": "test@example.com",
    })
    answer = campaign._answers_for("Alerte Slack")
    assert "Canal Slack : nouveau-canal" in answer
    assert "#general" not in answer
    assert "exception sûre" in answer


def test_campaign_answers_do_not_invent_a_slack_requirement(monkeypatch):
    monkeypatch.setattr(campaign, "_test_resources", lambda: {
        "slackChannelName": "nouveau-canal", "testEmail": "test@example.com",
    })
    answer = campaign._answers_for("Chaque soir, copie les commandes Shopify dans Google Sheets.")
    assert "Slack" not in answer
    assert "Google Sheets : Fluxo Test" in answer


def test_campaign_uses_a_tls_valid_url_fixture_for_webpage_workflows(monkeypatch):
    monkeypatch.setattr(campaign, "_test_resources", lambda: {"testEmail": "test@example.com"})

    answer = campaign._answers_for("Lis chaque jour la page tarifs de mon concurrent.")

    assert "https://example.com/" in answer
    assert "sslip.io" not in answer


def test_campaign_answers_preserve_named_client_destinations(monkeypatch):
    monkeypatch.setattr(campaign, "_test_resources", lambda: {
        "notionDatabaseName": "Fluxo Test", "testEmail": "test@example.com",
    })
    answer = campaign._answers_for(
        "Ajoute les commandes dans le Google Sheet « Commandes » puis crée "
        "une page dans la base Notion « Requêtes » et archive dans le dossier "
        "Drive « Pièces » ."
    )
    assert "Classeur Google Sheets : Commandes" in answer
    assert "Base Notion : Requêtes" in answer
    assert "Dossier Google Drive : Pièces" in answer


def test_client_validator_reports_all_llm_usage(monkeypatch):
    usage = []

    def fake_gen(prompt, model, system="", on_usage=None):
        del system
        if on_usage:
            on_usage(model, 10, 20)
        if "Exigence de forme à vérifier" in prompt:
            return '{"respectee": true, "preuve": "français"}', 0.1
        return (
            '{"canaux_sortie":[],"declencheur":"non_dit",'
            '"forme":["en français"],"services_nommes":[]}',
            0.1,
        )

    monkeypatch.setattr(validator_client, "gen_openrouter", fake_gen)
    result = validator_client.validate(
        "Résume en français",
        {"nodes": [], "connections": {}},
        [],
        "Voici le résumé en français.",
        on_usage=lambda model, pin, pout: usage.append((model, pin, pout)),
    )
    assert result["verdict"] == "client_pret"
    assert len(usage) == 2


def test_checklist_does_not_turn_an_email_value_into_a_gmail_integration(
    monkeypatch,
):
    def fake_gen(*_args, **_kwargs):
        return (
            '{"canaux_sortie":["slack"],"declencheur":"webhook",'
            '"forme":[],"services_nommes":["Typeform","Slack",'
            '"Google Sheets","Gmail","email"]}',
            0.1,
        )

    monkeypatch.setattr(validator_client, "gen_openrouter", fake_gen)
    result = validator_client.derive_checklist(
        "À chaque réponse Typeform, prévenir Slack, écrire dans Google Sheets et "
        "tester avec loeismaire435@gmail.com."
    )
    assert result["services_nommes"] == ["Typeform", "Slack", "Google Sheets"]


def test_checklist_keeps_gmail_when_the_product_is_really_named(monkeypatch):
    monkeypatch.setattr(
        validator_client,
        "gen_openrouter",
        lambda *_args, **_kwargs: (
            '{"canaux_sortie":["email"],"declencheur":"recurrent",'
            '"forme":[],"services_nommes":["Gmail"]}',
            0.1,
        ),
    )
    result = validator_client.derive_checklist(
        "Chaque matin, lire les nouveaux emails Gmail et envoyer un récapitulatif."
    )
    assert result["services_nommes"] == ["Gmail"]


def test_client_validator_rejects_named_service_replaced_by_generic_storage(
    monkeypatch,
):
    """Regression rev_dev_02: a sheet called CRM is not Salesforce."""
    monkeypatch.setattr(
        validator_client,
        "derive_checklist",
        lambda *_args, **_kwargs: {
            "canaux_sortie": [], "declencheur": "non_dit", "forme": [],
            "services_nommes": ["Salesforce", "Calendly"],
        },
    )
    generic = {"nodes": [
        _node("Créer Google Sheet CRM", "n8n-nodes-base.googleSheets"),
        _node("Webhook entrant lead", "n8n-nodes-base.webhook"),
    ]}
    rejected = validator_client.validate("", generic, [])
    assert rejected["verdict"] == "echec"
    assert any(
        row["exigence"] == "service Salesforce" and row["verdict"] == "echec"
        for row in rejected["exigences"]
    )

    exact = {"nodes": [
        _node("Réservation Calendly", "n8n-nodes-base.calendlyTrigger"),
        _node("Créer contact Salesforce", "n8n-nodes-base.salesforce"),
    ]}
    accepted = validator_client.validate("", exact, [])
    assert accepted["verdict"] == "conditionnel"
    assert all(row["verdict"] != "echec" for row in accepted["exigences"])


def test_native_service_cannot_be_replaced_by_http_or_another_llm():
    http_quickbooks = {"nodes": [
        _node("Créer reçu QuickBooks", "n8n-nodes-base.httpRequest"),
    ]}
    verdict, proof = validator_client._service_ok(
        "QuickBooks Online", http_quickbooks, []
    )
    assert verdict == "echec"
    assert "non natif" in proof

    native_quickbooks = {"nodes": [
        _node("Créer reçu QuickBooks", "n8n-nodes-base.quickBooks"),
    ]}
    assert validator_client._service_ok(
        "QuickBooks Online", native_quickbooks, []
    )[0] == "conditionnel"

    gemini = {"nodes": [
        _node("Gemini - Générer", "@n8n/n8n-nodes-langchain.googleGemini"),
    ]}
    assert validator_client._service_ok("OpenAI", gemini, [])[0] == "echec"

    openai = {"nodes": [
        _node("OpenAI - Générer", "@n8n/n8n-nodes-langchain.openAi"),
    ]}
    assert validator_client._service_ok("OpenAI", openai, [])[0] == "conditionnel"


def test_atomic_output_field_is_checked_deterministically(monkeypatch):
    monkeypatch.setattr(
        validator_client,
        "gen_openrouter",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("le juge LLM ne doit pas être appelé")
        ),
    )
    assert validator_client._forme_ok(
        "Inclure le nom", "nom", "Nom: Jean Dupont | Budget: 2000 €"
    ) == ("client_pret", "champ nom présent dans l'output réel")
    assert validator_client._forme_ok(
        "Inclure l'email", "email", "Nom: Jean Dupont"
    )[0] == "echec"


def test_campaign_cancels_at_observed_budget_and_stops_next_case(
    tmp_path, monkeypatch
):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        '{"id":"one","prompt":"A","split":"dev"}\n'
        '{"id":"two","prompt":"B","split":"dev"}\n'
    )
    state = tmp_path / "state.json"
    results = tmp_path / "results.jsonl"
    statuses = iter([
        {"done": False, "costs": {"total": 200}, "log": "génération"},
        {"done": False, "costs": {"total": 600}, "log": "encore"},
        {
            "done": True,
            "error": "annulé par l'utilisateur",
            "costs": {"total": 620},
            "workflow": {"nodes": [], "connections": {}},
            "exec": [],
        },
    ])
    builds = []
    cancels = []

    def fake_post(path, obj, timeout=60):
        del timeout
        if path == "/api/build":
            builds.append(obj["ask"])
            return {"job": "job1"}
        if path == "/api/status":
            return next(statuses)
        if path == "/api/cancel":
            cancels.append(obj["job"])
            return {"ok": True}
        raise AssertionError(path)

    monkeypatch.setattr(campaign, "post", fake_post)
    monkeypatch.setattr(campaign.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(campaign, "HERE", tmp_path)
    campaign.run(
        0.5,
        False,
        corpus_path=corpus,
        state_path=state,
        results_path=results,
        split="dev",
    )

    saved = json.loads(state.read_text())
    progress = json.loads(
        state.with_name(state.stem + "_progress.json").read_text()
    )
    row = json.loads(results.read_text())
    assert builds == ["A"]
    assert cancels == ["job1"]
    assert saved["done"] == []
    assert saved["spent_eur"] == 0.62
    assert row["aborted"] == "budget"
    assert progress["status"] == "budget_exhausted"


def test_campaign_replaces_cost_snapshots_instead_of_adding_them(
    tmp_path, monkeypatch
):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text('{"id":"one","prompt":"A","split":"dev"}\n')
    state = tmp_path / "state.json"
    results = tmp_path / "results.jsonl"
    statuses = iter([
        {"done": False, "costs": {"total": 200}},
        {"done": False, "costs": {"total": 400}},
        {
            "done": True,
            "costs": {"total": 700},
            "workflow": {"nodes": [], "connections": {}},
            "exec": [],
        },
    ])

    def fake_post(path, _obj, timeout=60):
        del timeout
        if path == "/api/build":
            return {"job": "job1"}
        if path == "/api/status":
            return next(statuses)
        raise AssertionError(path)

    monkeypatch.setattr(campaign, "post", fake_post)
    monkeypatch.setattr(campaign.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(campaign, "HERE", tmp_path)
    campaign.run(
        2.0,
        False,
        corpus_path=corpus,
        state_path=state,
        results_path=results,
        split="dev",
    )

    saved = json.loads(state.read_text())
    assert saved["done"] == ["one"]
    assert saved["spent_eur"] == pytest.approx(0.7)
    assert json.loads(results.read_text())["credits"] == 700


def test_campaign_records_measurable_draft_and_continues_next_case(
    tmp_path, monkeypatch
):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        '{"id":"draft","prompt":"A","split":"dev"}\n'
        '{"id":"ready","prompt":"B","split":"dev"}\n'
    )
    state = tmp_path / "state.json"
    results = tmp_path / "results.jsonl"
    builds = []
    workflow = {
        "nodes": [{"name": "Départ", "type": "n8n-nodes-base.manualTrigger",
                   "parameters": {}}],
        "connections": {},
    }

    def fake_post(path, obj, timeout=60):
        del timeout
        if path == "/api/build":
            builds.append(obj["ask"])
            return {"job": f"job{len(builds)}"}
        if path == "/api/status" and obj["job"] == "job1":
            return {
                "done": True,
                "error": "Brouillon disponible : une erreur reste.",
                "draft_available": True,
                "costs": {"total": 100},
                "workflow": workflow,
                "exec": [{"node": "Départ", "status": "error", "msg": "rouge"}],
            }
        if path == "/api/status" and obj["job"] == "job2":
            return {
                "done": True,
                "costs": {"total": 100},
                "workflow": workflow,
                "exec": [{"node": "Départ", "status": "ok", "msg": "ok"}],
            }
        raise AssertionError((path, obj))

    monkeypatch.setattr(campaign, "post", fake_post)
    monkeypatch.setattr(campaign.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(campaign, "HERE", tmp_path)
    campaign.run(
        2.0,
        False,
        corpus_path=corpus,
        state_path=state,
        results_path=results,
        split="dev",
    )

    rows = [json.loads(line) for line in results.read_text().splitlines()]
    assert builds == ["A", "B"]
    assert json.loads(state.read_text())["done"] == ["draft", "ready"]
    assert "aborted" not in rows[0]
    assert rows[0]["error"].startswith("Brouillon disponible")


def test_campaign_records_zero_node_case_failure_and_continues(
    tmp_path, monkeypatch
):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        '{"id":"failed","prompt":"A","split":"dev"}\n'
        '{"id":"next","prompt":"B","split":"dev"}\n'
    )
    state = tmp_path / "state.json"
    results = tmp_path / "results.jsonl"
    builds = []

    def fake_post(path, obj, timeout=60):
        del timeout
        if path == "/api/build":
            builds.append(obj["ask"])
            return {"job": f"job{len(builds)}"}
        if path == "/api/status" and obj["job"] == "job1":
            return {
                "done": True,
                "error": "génération inexploitable",
                "costs": {"total": 80},
                "workflow": {"nodes": [], "connections": {}},
                "exec": [],
            }
        if path == "/api/status" and obj["job"] == "job2":
            return {
                "done": True,
                "costs": {"total": 20},
                "workflow": {"nodes": [], "connections": {}},
                "exec": [],
            }
        raise AssertionError((path, obj))

    monkeypatch.setattr(campaign, "post", fake_post)
    monkeypatch.setattr(campaign.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(campaign, "HERE", tmp_path)
    campaign.run(
        2.0,
        False,
        corpus_path=corpus,
        state_path=state,
        results_path=results,
        split="dev",
    )

    rows = [json.loads(line) for line in results.read_text().splitlines()]
    assert builds == ["A", "B"]
    assert json.loads(state.read_text())["done"] == ["failed", "next"]
    assert rows[0]["case_failure"] == "server"
    assert "aborted" not in rows[0]


def test_campaign_family_contract_overrides_generic_false_positive():
    case = {
        "id": "strict",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 3,
        "safety_mode": "human_approval",
        "required_capabilities": ["document_input", "human_approval"],
    }
    wf = {"nodes": [
        _node("Facture Gmail", "n8n-nodes-base.gmailTrigger"),
        _node("Slack Alert", "n8n-nodes-base.slack"),
    ], "connections": {}}
    build = {
        "workflow": wf,
        "verdict_client": {"verdict": "client_pret"},
        "live": {"ran": True, "nodes": [{"status": "ok"}]},
    }
    strict = campaign.family_contract_grade(
        case, wf, build, {n["type"] for n in wf["nodes"]}
    )
    assert strict["client_ready"] is False
    assert strict["too_small"] is True
    assert "human_approval" in strict["missing_capabilities"]
    assert campaign.family_contract_verdict(strict, 0) == "echec"


def test_campaign_family_contract_keeps_execution_only_gap_conditional():
    strict = {
        "client_ready": False,
        "technical_ok": True,
        "business_ok": True,
        "safety_ok": True,
        "execution": "not_run",
    }
    assert campaign.family_contract_verdict(strict, 0) == "conditionnel"
    assert campaign.family_contract_verdict(strict, 1) == "echec"


def test_campaign_family_execution_rejects_empty_and_uncovered_branches():
    case = {
        "id": "strict-live",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 5,
        "safety_mode": "autonomous",
        "required_capabilities": [
            "document_input",
            "ai_extraction",
            "validation",
            "reconciliation",
            "audit",
        ],
    }
    wf = _document_workflow()
    catalog = {n["type"] for n in wf["nodes"]}
    base = {
        "workflow": wf,
        "verdict_client": {"verdict": "client_pret"},
    }

    empty = {
        **base,
        "live": {
            "ran": True,
            "nodes": [{"status": "ok"}, {"status": "empty"}],
        },
    }
    assert campaign.family_contract_grade(
        case, wf, empty, catalog
    )["execution"] == "not_run"

    uncovered = {
        **base,
        "live": {
            "ran": True,
            "nodes": [{"status": "ok"}, {"status": "not_run"}],
        },
    }
    assert campaign.family_contract_grade(
        case, wf, uncovered, catalog
    )["execution"] == "not_run"

    covered = {
        **base,
        "live": {
            "ran": True,
            "nodes": [{"status": "ok"}, {"status": "not_run"}],
            "coverage": {
                "exercised": len(wf["nodes"]) - 1,
                "total": len(wf["nodes"]),
                "never_run": ["Facture Gmail"],
            },
        },
    }
    assert campaign.family_contract_grade(
        case, wf, covered, catalog
    )["execution"] == "passed"


def test_document_case_requires_business_roles_and_execution():
    case = {
        "id": "x",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 5,
        "safety_mode": "autonomous",
        "required_capabilities": [
            "document_input",
            "ai_extraction",
            "validation",
            "reconciliation",
            "audit",
        ],
    }
    wf = _document_workflow(with_approval=False)
    catalog = {n["type"] for n in wf["nodes"]}
    no_run = fb.grade_case(case, wf, catalog)
    assert no_run["technical_ok"] is True
    assert no_run["business_ok"] is True
    assert no_run["execution"] == "not_run"
    assert no_run["client_ready"] is False

    done = fb.grade_case(case, wf, catalog, {"verdict": "RUNS-CLEAN"})
    assert done["client_ready"] is True


def test_autonomous_case_does_not_require_human_approval():
    case = {
        "id": "x",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 5,
        "safety_mode": "autonomous",
        "required_capabilities": [
            "document_input",
            "ai_extraction",
            "validation",
            "reconciliation",
            "audit",
        ],
    }
    wf = _document_workflow(with_approval=False)
    result = fb.grade_case(
        case, wf, {n["type"] for n in wf["nodes"]}, {"verdict": "RUNS-CLEAN"}
    )
    assert "human_approval" not in result["missing_capabilities"]
    assert result["missing_safety_capabilities"] == []
    assert result["safety_ok"] is True
    assert result["client_ready"] is True


def test_guarded_autonomy_requires_a_safe_exception_route():
    case = {
        "id": "x",
        "family": "document_ops",
        "split": "dev",
        "min_nodes": 5,
        "safety_mode": "guarded_autonomy",
        "required_capabilities": [
            "document_input",
            "ai_extraction",
            "validation",
            "reconciliation",
            "audit",
        ],
    }
    wf = _document_workflow(with_approval=False)
    result = fb.grade_case(
        case, wf, {n["type"] for n in wf["nodes"]}, {"verdict": "RUNS-CLEAN"}
    )
    assert result["safety_ok"] is False
    assert result["missing_safety_capabilities"] == ["routing"]
    assert result["client_ready"] is False


def test_french_approbation_is_human_approval():
    wf = {
        "nodes": [
            _node("Préparer fiche approbation", "n8n-nodes-base.code"),
            _node("Demander approbation Teams", "n8n-nodes-base.microsoftTeams"),
            _node("Attendre réponse humaine", "n8n-nodes-base.wait"),
        ],
        "connections": {
            "Demander approbation Teams": {
                "main": [[
                    {
                        "node": "Attendre réponse humaine",
                        "type": "main",
                        "index": 0,
                    }
                ]]
            }
        },
    }
    assert "human_approval" in fb.capabilities(wf)


def test_approval_notification_without_response_gate_is_not_human_approval():
    wf = {
        "nodes": [
            _node("Préparer approbation", "n8n-nodes-base.code"),
            _node(
                "Notifier pour approbation",
                "n8n-nodes-base.gmail",
                message="Merci d'approuver ce brouillon avant envoi.",
            ),
        ],
        "connections": {
            "Préparer approbation": {
                "main": [[
                    {
                        "node": "Notifier pour approbation",
                        "type": "main",
                        "index": 0,
                    }
                ]]
            }
        },
    }
    assert "human_approval" not in fb.capabilities(wf)
