"""Closed classes for intake questions and the zero-red delivery gate."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from types import SimpleNamespace

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import intake  # noqa: E402
import pair_log  # noqa: E402
import prod_lint  # noqa: E402
from automation_ir import AutomationIR, AutomationStep, Effect, StepKind  # noqa: E402


def _server():
    spec = importlib.util.spec_from_file_location(
        "srv_quality", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_client_values_are_open_and_real_choices_survive():
    questions = [
        {"q": "Quelles sont les adresses des 3 sites ?",
         "opts": ["Je vais indiquer le premier lien", "Le deuxième lien",
                  "Le troisième lien"], "multi": True},
        {"q": "Quel mot-clé faut-il surveiller ?",
         "opts": ["Je préciserai plus tard", "À définir"], "multi": False},
        {"q": "À quelle fréquence faut-il lancer le suivi ?",
         "opts": ["Toutes les heures", "Chaque jour", "Chaque semaine"],
         "multi": False},
        {"q": "Dans quel tableau faut-il enregistrer les résultats ?",
         "opts": ["Créer un nouveau tableau", "Utiliser un tableau existant"],
         "multi": False},
    ]

    result = intake.normalize_question_options(questions)

    assert result[0]["opts"] == [] and result[0]["multi"] is False
    assert result[1]["opts"] == []
    assert result[2]["opts"] == questions[2]["opts"]
    assert result[3]["opts"] == questions[3]["opts"]
    assert "Je préciserai plus tard" in intake.MODIFY_Q_PROMPT
    assert "INTERDIT d'écrire l'option" in intake.MODIFY_Q_PROMPT
    assert '"opts": []' in intake.Q_JSON_PROMPT


def test_managed_graph_public_definition_rehydrates_without_secrets(monkeypatch):
    srv = _server()
    automation = AutomationIR(
        build_id="build-1",
        steps=(AutomationStep(
            step_id="read_contacts", kind=StepKind.INTEGRATION_ACTION,
            effect=Effect.READ, provider="composio", inputs={"limit": 5},
            component_key="hubspot-list", component_version="1.0.0",
            account_ref="account-secret-ref",
        ),),
    )

    class Store:
        def graph_automation(self, workspace_id, graph_id):
            assert (workspace_id, graph_id) == ("workspace-1", "graph-1")
            return automation

        def list_graphs(self, workspace_id):
            assert workspace_id == "workspace-1"
            return [{
                "id": "graph-1", "name": "Résumé contacts", "state": "draft",
                "trigger_kind": "schedule", "interval_seconds": 1800,
            }]

    class Catalog:
        def require(self, provider, component_key, component_version):
            assert (provider, component_key, component_version) == (
                "composio", "hubspot-list", "1.0.0",
            )
            return SimpleNamespace(operation="hubspot.list_contacts", app="hubspot")

    monkeypatch.setattr(srv, "_automation_store", lambda: Store())
    monkeypatch.setattr(srv, "_managed_action_catalog", lambda: Catalog())

    public = srv._managed_graph_public_definition("workspace-1", "graph-1")

    assert public["steps"] == [{
        "step_id": "read_contacts", "operation": "hubspot.list_contacts",
        "app": "hubspot", "kind": "integration_action", "effect": "read",
        "depends_on": [],
    }]
    encoded = str(public)
    assert "account-secret-ref" not in encoded
    assert "hubspot-list" not in encoded
    assert "limit" not in encoded


def test_profile_exposes_safe_action_certification_progress():
    profile = (ROOT / "site" / "profil.html").read_text(encoding="utf-8")
    assert "Capacités en préparation" in profile
    assert "action-certification/list" in profile
    assert "candidate_id" not in profile
    assert "provider_action" not in profile


def test_hard_red_blocks_delivery_but_oauth_and_antibot_are_confirmations():
    srv = _server()
    local = [{"node": "Départ", "status": "ok", "msg": "déclencheur"}]
    live = {"ran": True, "nodes": [
        {"node": "Gmail", "status": "needs_account", "msg": "OAuth à connecter"},
        {"node": "Source", "status": "error", "msg": "captcha anti-bot"},
    ]}
    allowed = srv._assess_delivery(local, live)
    assert allowed["deliverable"] is True
    assert len(allowed["confirmations"]) == 2
    assert allowed["hard_errors"] == []

    live["nodes"].append(
        {"node": "Transformer", "status": "error", "msg": "TypeError: x is undefined"}
    )
    blocked = srv._assess_delivery(local, live)
    assert blocked["deliverable"] is False
    assert [x["node"] for x in blocked["hard_errors"]] == ["Transformer"]


def test_native_delivery_contracts_run_before_the_live_import():
    """Regression p06/p13/p67: deterministic native fixes cannot run too late."""
    srv = _server()
    wf = {"nodes": [
        {"name": "Créer dans Notion", "type": "n8n-nodes-base.notion",
         "typeVersion": 2.2, "position": [0, 0], "parameters": {
             "resource": "databasePage", "operation": "create",
             "databaseId": {"__rl": True, "mode": "id", "value": "Requêtes"},
             "propertiesUi": {"propertyValues": []},
         }},
        {"name": "Alerter l'exception", "type": "n8n-nodes-base.gmail",
         "parameters": {"sendTo": "", "subject": "Alerte erreur",
                        "message": "Exception sans écriture"}},
        {"name": "Router", "type": "n8n-nodes-base.switch", "parameters": {
            "mode": "rules", "rules": {"values": [
                {"value1": "={{ $json.score }}", "operation": "largerEqual", "value2": 80}
            ]}, "options": {}}},
    ], "connections": {}}

    changed = srv._enforce_native_delivery_contracts(
        wf, "Crée une page dans ma base Notion « Requêtes »", ""
    )

    assert changed == 3
    notion = wf["nodes"][0]["parameters"]["databaseId"]["value"]
    assert "Id Notion « Requêtes »" in notion
    assert wf["nodes"][1]["type"] == "n8n-nodes-base.noOp"
    rules = wf["nodes"][2]["parameters"]["rules"]["values"]
    assert "conditions" in rules[0]
    assert srv._enforce_native_delivery_contracts(
        wf, "Crée une page dans ma base Notion « Requêtes »", ""
    ) == 0


def test_named_notion_database_always_requests_business_column_mapping():
    questions = intake.ensure_resource_questions(
        "À chaque formulaire, crée une ligne dans ma base Notion « Requêtes ».", []
    )
    mapping = [q for q in questions if "colonnes" in q["q"].lower()]
    assert len(mapping) == 1
    assert mapping[0]["opts"] == []


def test_safe_stop_is_green_before_live_test_when_it_proves_no_sensitive_write():
    srv = _server()
    wf = {"nodes": [{
        "name": "Stop - données incomplètes", "type": "n8n-nodes-base.stopAndError",
        "parameters": {"errorMessage": "Donnée incomplète : aucun brouillon créé, sans écriture."},
    }], "connections": {}}

    assert srv._enforce_native_delivery_contracts(wf) == 1
    assert wf["nodes"][0]["type"] == "n8n-nodes-base.noOp"


def test_missing_or_failed_bench_is_an_incident_not_a_soft_gate(monkeypatch):
    srv = _server()
    monkeypatch.delenv("N8N_API_KEY", raising=False)
    logs = []

    live = srv._live_gate({"nodes": [], "connections": {}}, logs.append)
    decision = srv._assess_delivery([], live)

    assert live["bench_incident"] is True
    assert decision["deliverable"] is False
    assert "N8N_API_KEY" in decision["bench_incident"]
    assert any("INCIDENT QUALITÉ" in line for line in logs)


def test_static_failure_and_unavailable_node_block_final_gate():
    srv = _server()
    clean_live = {"ran": True, "nodes": [{"node": "HTTP", "status": "ok"}]}
    static = [{"node": "Fusion", "status": "error", "msg": "auto-boucle"}]

    assert srv._assess_delivery([], clean_live, static)["deliverable"] is False
    unavailable = srv._assess_delivery([], clean_live, node_unavailable="nœud absent")
    assert unavailable["deliverable"] is False


def test_repeated_failure_forces_a_different_approach():
    srv = _server()
    counts = {}
    issue = [{"node": "Résumer", "status": "error", "msg": "crash logique"}]

    assert srv._escalation_directive(issue, counts) == ""
    directive = srv._escalation_directive(issue, counts)

    assert "CHANGEMENT D'APPROCHE OBLIGATOIRE" in directive
    assert "autre type de nœud" in directive


def test_front_uses_progress_watchdog_not_six_minute_total_cutoff():
    """A progressing build may exceed six minutes; credits keep their own gate."""
    source = (ROOT / "site" / "app.html").read_text(encoding="utf-8")

    assert "limit=window._isModify?240:360" not in source
    assert "stalledFor>600" in source
    assert "progressSig!==window._lastServerProgressSig" in source
    assert "cutForNoCredits(job)" in source
    assert "cutForNoCredits(d.job)" not in source


def test_failed_build_exposes_and_renders_its_downloadable_draft():
    """A quarantined final candidate must leave construction and be downloadable."""
    srv = _server()
    workflow = {"name": "Brouillon", "nodes": [{"name": "Départ"}],
                "connections": {}}

    payload = srv._job_status_payload({
        "done": True,
        "error": "Brouillon disponible : 1 erreur dure reste.",
        "workflow": workflow,
        "draft_available": True,
        "quality_status": "draft",
        "quarantined": True,
    })

    assert payload["workflow"] == workflow
    assert payload["draft_available"] is True
    assert payload["quality_status"] == "draft"
    assert payload["quarantined"] is True

    source = (ROOT / "site" / "app.html").read_text(encoding="utf-8")
    assert "const draftCandidate=" in source
    assert "showResult(d,{draft:true})" in source
    assert "Télécharger le brouillon JSON" in source


def test_server_credit_ledger_is_authoritative_in_the_frontend():
    """Browser storage may cache display state but must never authorize spending."""
    app = (ROOT / "site" / "app.html").read_text(encoding="utf-8")
    credits = (ROOT / "site" / "credits.html").read_text(encoding="utf-8")
    layout = (ROOT / "site" / "layout.js").read_text(encoding="utf-8")

    assert "async function syncCreditsFromServer()" in app
    assert "if(!await requirePaidCredits(4)) return;" in app
    assert "if(!await requirePaidCredits(7))" in app
    assert "if(!await requirePaidCredits(6))" in app
    assert "if(r.status===402)" in app
    assert "if(d.billing_status) applyServerCredits(d.billing_status);" in app
    assert "if(e&&e.billing)" in app
    assert "Crédits insuffisants.</b> <a href=\"credits.html?return=app.html\"" in app
    assert "localStorage.credits" not in app
    assert "localStorage.credits" not in credits
    assert "localStorage.credits" not in layout
    browser_sources = "\n".join(
        path.read_text(encoding="utf-8") for path in (ROOT / "site").glob("*.html")
    )
    assert "localStorage.credits" not in browser_sources
    assert "credits.html?return=app.html" in app
    assert "saveWizard({step:step||4, done:false})" in app
    assert "Reprendre mon automatisation" in credits
    assert "Réinitialiser (démo)" not in credits
    assert "fetch('/api/credits'" in layout
    assert "Le cache sert uniquement" in layout


def test_managed_result_exposes_the_generated_dashboard_link():
    app = (ROOT / "site" / "app.html").read_text(encoding="utf-8")
    server = (ROOT / "site" / "server.py").read_text(encoding="utf-8")
    assert '"mini_software",' in server
    assert 'd.mini_software?\'<a href="tableau.html"' in app
    assert 'run.mini_software=d.mini_software' in app


def test_server_refuses_a_revoked_n8n_key_before_serving(monkeypatch):
    srv = _server()
    monkeypatch.setenv("N8N_API_KEY", "revoked-key")
    monkeypatch.setattr(srv, "n8n_api", lambda *args, **kwargs: (
        401, {"message": "unauthorized"}
    ))

    with pytest.raises(SystemExit, match="N8N_API_KEY refusée"):
        srv._require_live_n8n_key()


def test_server_accepts_a_working_n8n_key(monkeypatch):
    srv = _server()
    monkeypatch.setenv("N8N_API_KEY", "working-key")
    monkeypatch.setattr(srv, "n8n_api", lambda *args, **kwargs: (200, {"data": []}))

    assert srv._require_live_n8n_key() is None


def test_native_nodes_are_required_when_they_cover_the_api_operation():
    def http(name, method, url):
        return {"name": name, "type": "n8n-nodes-base.httpRequest",
                "parameters": {"method": method, "url": url}}

    wf = {"nodes": [
        http("Contacts", "GET", "https://api.hubapi.com/crm/v3/objects/contacts"),
        http("Recherche Notion", "POST", "https://api.notion.com/v1/search"),
        http("Créer base", "POST", "https://api.notion.com/v1/databases"),
        {"name": "HubSpot natif", "type": "n8n-nodes-base.hubspot",
         "parameters": {"resource": "contact", "operation": "getAll"}},
    ], "connections": {}}

    issues = prod_lint.lint(wf)
    native = {x["node"] for x in issues if x.get("cls") == "native_node"}

    assert native == {"Contacts", "Recherche Notion"}
    assert "Créer base" not in native  # opération absente du node Notion natif


def test_reconciliation_covers_predefined_http_and_aligns_native_auth(monkeypatch):
    srv = _server()
    monkeypatch.setattr(srv, "_client_cred_index", lambda *_: {
        "hubspotAppToken": [{"id": "hs1", "name": "HubSpot"}],
        "notionApi": [{"id": "no1", "name": "Notion"}],
    })
    wf = {"nodes": [
        {"name": "HTTP HubSpot", "type": "n8n-nodes-base.httpRequest",
         "parameters": {"url": "https://api.hubapi.com/crm/v3/objects/contacts",
                        "authentication": "predefinedCredentialType",
                        "nodeCredentialType": "hubspotOAuth2Api"}},
        {"name": "HTTP Notion exceptionnel", "type": "n8n-nodes-base.httpRequest",
         "parameters": {"method": "POST", "url": "https://api.notion.com/v1/databases",
                        "authentication": "predefinedCredentialType",
                        "nodeCredentialType": "notionApi", "sendHeaders": True,
                        "headerParameters": {"parameters": [
                            {"name": "Notion-Version", "value": "2022-06-28"}]}}},
        {"name": "HubSpot natif", "type": "n8n-nodes-base.hubspot",
         "parameters": {"authentication": "oAuth2", "resource": "contact"}},
        {"name": "Notion natif", "type": "n8n-nodes-base.notion",
         "parameters": {"authentication": "oAuth2", "resource": "page"}},
    ], "connections": {}}

    actions = srv.reconcile_credentials("https://n8n.test", "key", wf)

    assert len(actions) == 4
    assert wf["nodes"][0]["credentials"]["hubspotAppToken"]["id"] == "hs1"
    assert wf["nodes"][0]["parameters"]["nodeCredentialType"] == "hubspotAppToken"
    assert wf["nodes"][1]["credentials"]["notionApi"]["id"] == "no1"
    assert wf["nodes"][1]["parameters"]["headerParameters"]["parameters"]
    assert wf["nodes"][2]["parameters"]["authentication"] == "appToken"
    assert wf["nodes"][3]["parameters"]["authentication"] == "apiKey"


def test_failed_client_dry_run_blocks_an_otherwise_green_delivery():
    srv = _server()
    local = [{"node": "Code", "status": "ok", "msg": "1 item"}]
    live = {"ran": True, "nodes": [{"node": "Code", "status": "ok"}]}

    decision = srv._assess_delivery(
        local, live,
        client_dry_run={"ok": False, "statut": "inconnu", "error": "aucune exécution"},
    )

    assert decision["deliverable"] is False
    assert decision["hard_errors"][0]["node"] == "test à blanc client"


def test_provider_quota_is_environment_confirmation_not_a_red_workflow_node():
    """A provider-side 429 must not pollute the workflow-error metric."""
    srv = _server()
    local = [{"node": "Agent", "status": "ok", "msg": "configuration valide"}]
    live = {"ran": True, "nodes": [
        {"node": "Gemini", "status": "error", "msg": "Quota exceeded (rate limit)"},
    ]}
    dry = {"ok": False, "statut": "error", "environment_blocked": True,
           "error": "quota/rate-limit du fournisseur atteint"}

    decision = srv._assess_delivery(local, live, client_dry_run=dry)

    assert decision["deliverable"] is True
    assert decision["hard_errors"] == []
    assert {item["node"] for item in decision["confirmations"]} == {
        "Gemini", "test à blanc client",
    }


def test_client_dry_run_triggers_validated_https_webhook_without_redirect(monkeypatch):
    """The proof webhook uses the same validated, no-redirect n8n boundary."""
    import time

    srv = _server()
    seen = {"urls": [], "deleted": False}

    def api(_url, _key, method, path, payload=None):
        if method == "POST" and path == "/workflows":
            return 200, {"id": "wf-dry"}
        if method == "POST" and path.endswith("/activate"):
            return 200, {"active": True}
        if method == "GET" and path.startswith("/executions?"):
            return 200, {"data": [{"id": "exec-1", "status": "success"}]}
        if method == "GET" and path.startswith("/executions/exec-1"):
            return 200, {"status": "success", "data": {"resultData": {"runData": {}}}}
        if method == "DELETE":
            seen["deleted"] = True
        return 200, {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def urlopen(_request, **_kwargs):
        seen["urls"].append(str(_request))
        return Response()

    monkeypatch.setattr(srv, "n8n_api", api)
    monkeypatch.setattr(srv, "_client_cred_index", lambda *_: {})
    monkeypatch.setattr(srv, "reconcile_credentials", lambda *_: [])
    monkeypatch.setattr(srv, "_public_n8n_host", lambda *_args: None)
    monkeypatch.setattr(srv, "_open_n8n_no_redirect", urlopen)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    wf = {"nodes": [
        {"id": "t", "name": "Départ", "type": "n8n-nodes-base.manualTrigger",
         "parameters": {}, "position": [0, 0]},
        {"id": "s", "name": "Lire", "type": "n8n-nodes-base.set",
         "parameters": {}, "position": [200, 0]},
    ], "connections": {"Départ": {"main": [[
        {"node": "Lire", "type": "main", "index": 0}
    ]]}}, "settings": {}}

    result = srv._client_dry_run(
        wf, "https://n8n.test/home/workflows", "key"
    )

    assert result["ok"] is True and result["statut"] == "success"
    assert seen["urls"][0].startswith("https://n8n.test/webhook/fluxo-dry-")
    assert "/home/workflows/" not in seen["urls"][0]
    assert seen["deleted"] is True


def test_native_http_repair_changes_only_the_target_node(monkeypatch):
    srv = _server()
    wf = {"nodes": [
        {"id": "hs", "name": "Contacts", "type": "n8n-nodes-base.httpRequest",
         "typeVersion": 4.2, "position": [200, 0],
         "parameters": {"method": "GET",
                        "url": "https://api.hubapi.com/crm/v3/objects/contacts"},
         "credentials": {"httpHeaderAuth": {"id": "old", "name": "old"}}},
        {"id": "keep", "name": "Garder", "type": "n8n-nodes-base.set",
         "position": [400, 0], "parameters": {"value": 1}},
    ], "connections": {"Contacts": {"main": [[
        {"node": "Garder", "type": "main", "index": 0}
    ]]}}}
    untouched = dict(wf["nodes"][1])
    records = []
    generated = {
        "type": "n8n-nodes-base.hubspot", "typeVersion": 2.1,
        "parameters": {"authentication": "appToken", "resource": "contact",
                       "operation": "getAll", "returnAll": True,
                       "additionalFields": {}},
    }
    monkeypatch.setattr(srv, "_gen_capped",
                        lambda *_a, **_k: __import__("json").dumps(generated))
    monkeypatch.setattr(srv, "_node_schema_hint", lambda *_: "schema")
    monkeypatch.setattr(srv, "_node_bank_block", lambda *_a, **_k: "patron")
    monkeypatch.setattr(pair_log, "record",
                        lambda before, after, cls: records.append(cls))

    repaired = srv._repair_native_http_nodes(
        wf, [{"node": "Contacts", "cls": "native_node",
              "msg": "appel HTTP brut vers HubSpot"}],
        "Lire les contacts HubSpot", "", lambda *_: None,
    )

    assert repaired == ["Contacts"]
    assert wf["nodes"][0]["type"] == "n8n-nodes-base.hubspot"
    assert wf["nodes"][0]["id"] == "hs" and wf["nodes"][0]["position"] == [200, 0]
    assert "credentials" not in wf["nodes"][0]
    assert wf["nodes"][1] == untouched
    assert records == ["http_to_native_node"]


def test_draft_is_downloadable_but_not_auto_deployable():
    app = (ROOT / "site" / "app.html").read_text(encoding="utf-8")
    server = (ROOT / "site" / "server.py").read_text(encoding="utf-8")

    assert "Brouillon généré — non certifié" in app
    assert "Télécharger le brouillon JSON" in app
    assert "Certification requise avant activation" in app
    assert "draft_available" in server and '"quality_status"' in server


def test_projects_page_uses_generic_managed_runtime_and_shows_repair_health():
    projects = (ROOT / "site" / "projets.html").read_text(encoding="utf-8")

    assert "'/api/automations/'+family+'/'+path" in projects
    assert "managedApi('list')" in projects
    assert "repairs.resolved" in projects and "repairs.failed" in projects
    assert "Réparations :" in projects


def test_managed_result_activates_direct_runtime_instead_of_n8n():
    app = (ROOT / "site" / "app.html").read_text(encoding="utf-8")

    direct = app.index("runtime_kind==='managed') return deployDirectManaged()")
    legacy = app.index("managedN8n()).enabled){ return deployManaged()")
    assert direct < legacy
    assert "automations/managed/deploy-job" in app
    assert "Fluxo exécute, surveille et répare" in app
    assert "runtimeInfrastructure()" in app
    assert "!managed.enabled&&!infrastructure.direct_build_enabled" in app


def test_managed_job_activation_is_server_owned_and_idempotent(monkeypatch):
    srv = _server()
    automation = {
        "schema_version": "1.0",
        "build_id": "build-managed",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 300}},
        "steps": [{
            "step_id": "read", "kind": "integration_action", "effect": "read",
            "provider": "composio", "component_key": "gmail.profile",
            "component_version": "1.0.0", "account_ref": "account-owned",
            "inputs": {}, "depends_on": [],
        }],
    }
    srv.JOBS["job-a"] = {
        "workspace_id": "workspace-a", "runtime_kind": "managed",
        "deliverable": True, "managed_automation": automation,
    }
    calls = {"persist": 0, "activate": 0}

    class Store:
        def list_graphs(self, workspace):
            assert workspace == "workspace-a"
            return [{"id": "graph-a", "state": "active"}]

        def graph_automation(self, workspace, graph_id):
            assert (workspace, graph_id) == ("workspace-a", "graph-a")
            return srv.AutomationIR.from_dict(automation)

        def set_graph_state(self, workspace, graph_id, state):
            calls["activate"] += 1
            return {"id": graph_id, "state": state}

    store = Store()
    monkeypatch.setattr(srv, "_managed_runtime_ready", lambda: True)
    monkeypatch.setattr(srv, "_automation_store", lambda: store)
    monkeypatch.setattr(srv, "_validate_managed_graph", lambda *_args: None)

    def persist(workspace, name, parsed):
        calls["persist"] += 1
        assert workspace == "workspace-a" and parsed.build_id == "build-managed"
        return {"id": "graph-a", "name": name, "state": "draft"}

    monkeypatch.setattr(srv, "_persist_managed_graph", persist)
    first = srv._activate_managed_job("workspace-a", "job-a", "Suivi")
    second = srv._activate_managed_job("workspace-a", "job-a", "Suivi")

    assert first == second == {"id": "graph-a", "state": "active"}
    assert calls == {"persist": 1, "activate": 2}
    assert srv.JOBS["job-a"]["managed_graph_id"] == "graph-a"


def test_managed_job_reuses_graph_persisted_during_sandbox(monkeypatch):
    srv = _server()
    srv.JOBS["job-a"] = {
        "workspace_id": "workspace-a", "runtime_kind": "managed",
        "deliverable": True,
        "managed_automation": {"id": "graph-existing", "state": "draft"},
    }

    class Store:
        def list_graphs(self, workspace):
            return [{"id": "graph-existing", "state": "draft"}]

        def graph_automation(self, workspace, graph_id):
            return srv.AutomationIR.from_dict({
                "schema_version": "1.0", "build_id": "build-managed",
                "trigger": {"kind": "schedule", "config": {"interval_seconds": 300}},
                "steps": [{
                    "step_id": "read", "kind": "integration_action", "effect": "read",
                    "provider": "composio", "component_key": "gmail.profile",
                    "component_version": "1.0.0", "account_ref": "account-owned",
                    "inputs": {}, "depends_on": [],
                }],
            })

        def set_graph_state(self, workspace, graph_id, state):
            return {"id": graph_id, "state": state}

    monkeypatch.setattr(srv, "_managed_runtime_ready", lambda: True)
    monkeypatch.setattr(srv, "_automation_store", lambda: Store())
    monkeypatch.setattr(
        srv, "_persist_managed_graph",
        lambda *_args: (_ for _ in ()).throw(AssertionError("duplicate graph")),
    )

    assert srv._activate_managed_job("workspace-a", "job-a") == {
        "id": "graph-existing", "state": "active",
    }


def test_direct_build_readiness_does_not_depend_on_n8n(monkeypatch):
    srv = _server()

    monkeypatch.setattr(srv, "_managed_runtime_providers", lambda: {"composio": object()})
    monkeypatch.setattr(srv, "_managed_action_catalog", lambda: [object()])
    monkeypatch.setattr(srv, "_managed_runtime_ready", lambda: True)
    monkeypatch.setattr(srv, "_action_candidate_catalog_status", lambda: {
        "ready": True, "candidate_count": 47, "diagnostic_code": None,
    })
    monkeypatch.setattr(
        srv, "_action_certification_store",
        lambda: SimpleNamespace(global_proof_count=lambda: 56),
    )
    monkeypatch.setattr(srv, "managed_n8n_public_status", lambda _workspace: {"enabled": False})

    assert srv._runtime_public_status("workspace-a") == {
        "ok": True, "direct_build_enabled": True,
        "direct_activation_enabled": True,
        "candidate_catalog_ready": True, "candidate_actions_count": 47,
        "global_certification_proofs": 56,
        "diagnostic_code": None, "legacy_enabled": False,
        "runtime_commit": srv._RUNTIME_SOURCE_IDENTITY["commit"],
        "runtime_source_bundle_sha256": srv._RUNTIME_SOURCE_IDENTITY[
            "source_bundle_sha256"
        ],
        "runtime_source_file_count": srv._RUNTIME_SOURCE_IDENTITY[
            "source_file_count"
        ],
        "benchmark_telemetry_schema_version": srv._RUNTIME_SOURCE_IDENTITY[
            "benchmark_telemetry_schema_version"
        ],
        "benchmark_telemetry_fields": srv._RUNTIME_SOURCE_IDENTITY[
            "benchmark_telemetry_fields"
        ],
    }


def test_voice_has_keyless_native_recognition_and_server_fallback():
    source = (ROOT / "site" / "layout.js").read_text(encoding="utf-8")
    app = (ROOT / "site" / "app.html").read_text(encoding="utf-8")

    assert "window.SpeechRecognition || window.webkitSpeechRecognition" in source
    assert "if(NativeRecognition) startNative(); else startRec();" in source
    assert "fetch('/api/transcribe?lang=fr'" in source
    assert 'data-voice="ask"' in app and 'data-voice="buildMsg"' in app


def test_successful_runtime_code_repair_is_recorded(monkeypatch):
    srv = _server()
    wf = {"nodes": [{"name": "Transformer", "type": "n8n-nodes-base.code",
                     "parameters": {"jsCode": "return broken;"}}],
          "connections": {}}
    calls = {"execute": 0}
    records = []

    def execute(*_args, **_kwargs):
        calls["execute"] += 1
        if calls["execute"] == 1:
            return ([{"node": "Transformer", "status": "crash", "msg": "broken"}],
                    {"Transformer": [{"json": {"value": 1}}]}, {})
        return ([{"node": "Transformer", "status": "ok", "msg": "1 item"}],
                {"Transformer": [{"json": {"value": 1}}]},
                {"Transformer": [{"json": {"value": 1}}]})

    monkeypatch.setattr(srv, "_ce_execute", execute)
    monkeypatch.setattr(srv, "_ce_llm_fix", lambda *_a, **_k: "return items;")
    monkeypatch.setattr(srv, "_ce_run_js",
                        lambda *_a, **_k: '{"ok":true,"count":1,"undef":false}')
    monkeypatch.setattr(pair_log, "record",
                        lambda before, after, cls: records.append((before, after, cls)))

    report = srv._chain_verify_repair(wf)

    assert report[0]["status"] == "ok"
    assert wf["nodes"][0]["parameters"]["jsCode"] == "return items;"
    assert len(records) == 1
    assert records[0][2] == "runtime_code_repair"
    assert records[0][0] != records[0][1]
