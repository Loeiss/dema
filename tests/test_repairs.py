"""Règle du triplet : chaque classe fermée a son test cassé->réparé.
Garantit qu'un CHANGEMENT DE MODÈLE ne peut pas rouvrir une classe en silence."""
import copy
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import idem_fix  # noqa: E402
from dataflow_lint import dead_prompt_refs  # noqa: E402


def _n(name, typ, params, **extra):
    return {"name": name, "type": typ, "parameters": params, **extra}


def test_drive_queryless_search():
    wf = {"nodes": [
        _n("Créer", "n8n-nodes-base.googleSheets",
           {"resource": "spreadsheet", "title": "Suivi"}),
        _n("Chercher", "n8n-nodes-base.googleDrive",
           {"resource": "fileFolder", "returnAll": True})]}
    assert idem_fix.fix_drive_queryless_search(wf) == 1
    p = wf["nodes"][1]["parameters"]
    assert "Suivi" in p["queryString"] and p["limit"] == 1
    assert idem_fix.fix_drive_queryless_search(wf) == 0   # idempotent


def test_hubspot_v3_props():
    wf = {"nodes": [
        _n("HS", "n8n-nodes-base.hubspot", {}),
        _n("C", "n8n-nodes-base.code",
           {"jsCode": "const e = c.properties.email.value; return [{json:{e}}];"})]}
    assert idem_fix.fix_hubspot_v3_props(wf) == 1
    assert ".email.value" not in wf["nodes"][1]["parameters"]["jsCode"]
    assert "properties.email" in wf["nodes"][1]["parameters"]["jsCode"]
    assert idem_fix.fix_hubspot_v3_props(wf) == 0
    # sans nœud HubSpot : on ne touche à rien
    wf2 = {"nodes": [_n("C", "n8n-nodes-base.code",
           {"jsCode": "x.properties.a.value"})]}
    assert idem_fix.fix_hubspot_v3_props(wf2) == 0


def test_sheet_named_tab():
    wf = {"nodes": [
        _n("Créer", "n8n-nodes-base.googleSheets",
           {"resource": "spreadsheet", "title": "T"}),
        _n("Lire", "n8n-nodes-base.googleSheets",
           {"operation": "read",
            "sheetName": {"__rl": True, "mode": "name", "value": "historique"}})]}
    assert idem_fix.fix_sheet_named_tab(wf) == 1
    assert wf["nodes"][1]["parameters"]["sheetName"]["value"] == "gid=0"
    assert idem_fix.fix_sheet_named_tab(wf) == 0


def test_dead_prompt_refs():
    wf = {"nodes": [
        _n("Prep", "n8n-nodes-base.code",
           {"jsCode": "return [{json:{email:'a', nom:'b'}}];"}),
        _n("IA", "@n8n/n8n-nodes-langchain.googleGemini",
           {"messages": {"values": [{"content": "=Analyse {{ $json.contact }}"}]}})],
        "connections": {"Prep": {"main": [[{"node": "IA", "type": "main", "index": 0}]]}}}
    d = dead_prompt_refs(wf)
    assert any("contact" in x["msg"] for x in d)
    # champ RÉELLEMENT produit -> aucun défaut
    wf["nodes"][1]["parameters"]["messages"]["values"][0]["content"] = "=Analyse {{ $json.email }}"
    assert dead_prompt_refs(wf) == []


def test_model_agnostic_zero_fp_on_skeletons():
    """Aucun réparateur ne doit toucher un squelette certifié (0 faux positif)."""
    store = HERE / "data" / "skeletons.jsonl"
    if not store.exists():
        return
    touched = 0
    for line in open(store):
        if not line.strip():
            continue
        wf = json.loads(line).get("workflow") or {}
        for fx in (idem_fix.fix_drive_queryless_search,
                   idem_fix.fix_hubspot_v3_props, idem_fix.fix_sheet_named_tab):
            touched += fx(copy.deepcopy(wf))
    assert touched == 0, f"{touched} retouche(s) sur squelettes certifiés"


def test_drive_search_method():
    wf = {"nodes": [_n("D", "n8n-nodes-base.googleDrive",
        {"resource": "fileFolder", "operation": "search", "searchMethod": "name",
         "queryString": "=name = 'Pilotage' and mimeType = 'x' and trashed = false"})]}
    assert idem_fix.fix_drive_search_method(wf) == 1
    p = wf["nodes"][0]["parameters"]
    assert p["searchMethod"] == "query"   # le '=' de tête est toléré (prouvé vert)
    assert idem_fix.fix_drive_search_method(wf) == 0
    # un VRAI simple nom en mode name : pas touché
    wf2 = {"nodes": [_n("D", "n8n-nodes-base.googleDrive",
        {"searchMethod": "name", "queryString": "Rapport mensuel"})]}
    assert idem_fix.fix_drive_search_method(wf2) == 0


def test_schedule_interval():
    wf = {"nodes": [_n("S", "n8n-nodes-base.scheduleTrigger",
        {"rule": {"interval": [{"field": "hours", "hoursInterval": 24,
                                "triggerAtMinute": 45}]}})]}
    assert idem_fix.fix_schedule_interval(wf) == 1
    iv = wf["nodes"][0]["parameters"]["rule"]["interval"][0]
    assert iv["field"] == "days" and iv["daysInterval"] == 1 \
        and iv["triggerAtMinute"] == 45
    assert idem_fix.fix_schedule_interval(wf) == 0
    # toutes-les-6-heures légitime : pas touché
    wf2 = {"nodes": [_n("S", "n8n-nodes-base.scheduleTrigger",
        {"rule": {"interval": [{"field": "hours", "hoursInterval": 6}]}})]}
    assert idem_fix.fix_schedule_interval(wf2) == 0


def test_httprequest_empty_url_blocking():
    from prod_lint import lint
    wf = {"nodes": [_n("H", "n8n-nodes-base.httpRequest", {"url": ""})],
          "connections": {}}
    assert any(x["cls"] == "config" and "URL" in x["msg"]
               for x in lint(wf) if x["sev"] == "haut")
    wf2 = {"nodes": [_n("H", "n8n-nodes-base.httpRequest",
                        {"url": "https://api.x.com/v1"})], "connections": {}}
    assert not any("Invalid URL" in x["msg"] or "URL du nœud" in x["msg"]
                   for x in lint(wf2))


def test_trigger_intent():
    wf = {"nodes": [_n("Start", "n8n-nodes-base.manualTrigger", {}),
                    _n("S", "n8n-nodes-base.set", {})], "connections": {}}
    assert idem_fix.fix_trigger_intent(wf, "Chaque matin à 8h, envoie le rapport") == 1
    assert wf["nodes"][0]["type"].endswith("scheduleTrigger")
    assert idem_fix.fix_trigger_intent(wf, "Chaque matin à 8h") == 0   # idempotent
    # demande ponctuelle : pas touché
    wf2 = {"nodes": [_n("Start", "n8n-nodes-base.manualTrigger", {})], "connections": {}}
    assert idem_fix.fix_trigger_intent(wf2, "convertis ce fichier en PDF") == 0
    # déclencheur réel déjà là : pas touché
    wf3 = {"nodes": [_n("W", "n8n-nodes-base.webhook", {}),
                     _n("M", "n8n-nodes-base.manualTrigger", {})], "connections": {}}
    assert idem_fix.fix_trigger_intent(wf3, "chaque lundi matin") == 0


def test_sheet_by_title():
    ask = "Chaque jour à 8h, lis mon Google Sheet « Ventes » et envoie le total"
    wf = {"nodes": [
        _n("T", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Lire", "n8n-nodes-base.googleSheets",
           {"operation": "read", "documentId": {"__rl": True, "mode": "list", "value": ""}})],
        "connections": {"T": {"main": [[{"node": "Lire", "type": "main", "index": 0}]]}}}
    assert idem_fix.fix_sheet_by_title(wf, ask) == 1
    assert any("Trouver « Ventes »" == n["name"] for n in wf["nodes"])
    v = wf["nodes"][1]["parameters"]["documentId"]["value"]
    assert "spreadsheetId" in v
    # le trigger pointe vers la recherche désormais
    assert wf["connections"]["T"]["main"][0][0]["node"] == "Trouver « Ventes »"
    # idempotent
    assert idem_fix.fix_sheet_by_title(wf, ask) == 0
    # sans titre cité : ne touche à rien
    wf2 = {"nodes": [_n("L", "n8n-nodes-base.googleSheets",
                        {"documentId": ""})], "connections": {}}
    assert idem_fix.fix_sheet_by_title(wf2, "lis ma feuille de ventes") == 0


def test_notion_by_title():
    # base Notion citée -> databaseId vide résolu par database:search
    ask = "Chaque matin, crée une tâche dans ma base Notion « Tâches »"
    wf = {"nodes": [
        _n("T", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Créer", "n8n-nodes-base.notion",
           {"resource": "databasePage", "operation": "create",
            "databaseId": {"__rl": True, "mode": "list", "value": ""}})],
        "connections": {"T": {"main": [[{"node": "Créer", "type": "main", "index": 0}]]}}}
    assert idem_fix.fix_notion_by_title(wf, ask) == 1
    srch = next(n for n in wf["nodes"] if n["name"] == "Trouver Notion « Tâches »")
    assert srch["parameters"]["resource"] == "database"       # databaseId -> database:search
    assert srch["parameters"]["operation"] == "search"
    assert srch["parameters"]["text"] == "Tâches"
    v = wf["nodes"][1]["parameters"]["databaseId"]["value"]
    assert "notionId" in v
    assert wf["connections"]["T"]["main"][0][0]["node"] == "Trouver Notion « Tâches »"
    assert idem_fix.fix_notion_by_title(wf, ask) == 0          # idempotent

    # page Notion citée -> pageId vide résolu par page:search
    ask2 = "Ajoute un bloc sous ma page « Journal »"
    wf2 = {"nodes": [_n("B", "n8n-nodes-base.notion",
        {"resource": "block", "operation": "append",
         "pageId": {"__rl": True, "mode": "url", "value": ""}})], "connections": {}}
    assert idem_fix.fix_notion_by_title(wf2, ask2) == 1
    srch2 = next(n for n in wf2["nodes"] if n["name"] == "Trouver Notion « Journal »")
    assert srch2["parameters"]["resource"] == "page"          # pageId -> page:search

    # sans titre cité : ne touche à rien
    wf3 = {"nodes": [_n("C", "n8n-nodes-base.notion",
        {"resource": "databasePage", "operation": "create",
         "databaseId": {"__rl": True, "mode": "list", "value": ""}})], "connections": {}}
    assert idem_fix.fix_notion_by_title(wf3, "crée une page dans mon espace Notion") == 0

    # id déjà rempli : jamais retouché (0 faux positif)
    wf4 = {"nodes": [_n("D", "n8n-nodes-base.notion",
        {"resource": "databasePage", "operation": "create",
         "databaseId": {"__rl": True, "mode": "id", "value": "abc123"}})], "connections": {}}
    assert idem_fix.fix_notion_by_title(wf4, ask) == 0

    # Le titre humain parfois généré dans un sélecteur ``id`` doit être résolu,
    # comme le cas réel p06 « Requêtes », sans confondre avec un vrai identifiant.
    ask5 = ("À chaque soumission de mon Typeform « Demande interne », crée une page "
            "dans ma base Notion « Requêtes »")
    wf5 = {"nodes": [_n("Créer page", "n8n-nodes-base.notion",
        {"resource": "databasePage", "operation": "create",
         "databaseId": {"__rl": True, "mode": "id", "value": "Requêtes"}})],
        "connections": {}}
    assert idem_fix.fix_notion_by_title(wf5, ask5) == 1
    assert any(n["name"] == "Trouver Notion « Requêtes »" for n in wf5["nodes"])
    assert not any(n["name"] == "Trouver Notion « Demande interne »" for n in wf5["nodes"])
    assert "notionId" in wf5["nodes"][0]["parameters"]["databaseId"]["value"]

    # 0-FP sur squelettes certifiés, MÊME avec un titre cité qui pourrait aimanter
    store = HERE / "data" / "skeletons.jsonl"
    if store.exists():
        touched = 0
        for line in open(store):
            if not line.strip():
                continue
            skel = json.loads(line).get("workflow") or {}
            touched += idem_fix.fix_notion_by_title(copy.deepcopy(skel),
                                                    "écris dans « Tâches »")
        assert touched == 0, f"{touched} retouche(s) notion sur squelettes certifiés"


def test_apify_call_declassified():
    import live_verify as lv  # import paresseux (module OK sans réseau ; seul _api en a)

    # httpRequest vers un acteur Apify -> détecté (scraper payant du client)
    apy = _n("Récupérer Avis Google Maps", "n8n-nodes-base.httpRequest",
             {"url": "https://api.apify.com/v2/acts/apify~google-maps-reviews-scraper/"
                     "run-sync-get-dataset-items", "method": "GET"})
    assert lv._is_apify_call(apy) is True
    # URL construite dynamiquement (blob de params) -> détecté quand même
    apy2 = _n("LinkedIn", "n8n-nodes-base.httpRequest",
              {"url": "=https://api.apify.com/v2/acts/{{$json.actor}}/runs"})
    assert lv._is_apify_call(apy2) is True
    # httpRequest vers un AUTRE hôte -> jamais touché (0 FP)
    other = _n("API publique", "n8n-nodes-base.httpRequest",
               {"url": "https://api.github.com/repos/x/y"})
    assert lv._is_apify_call(other) is False
    # nœud non-httpRequest -> jamais touché
    notn = _n("Slack", "n8n-nodes-base.slack", {"text": "voir apify.com pour info"})
    assert lv._is_apify_call(notn) is False

    # contrat du réparateur (prep) : un acteur Apify est désactivé + « à connecter »
    na = set()
    if lv._is_apify_call(apy):          # exactement la logique de _attach_golden
        apy["disabled"] = True
        na.add(apy["name"])
    assert apy["disabled"] is True and "Récupérer Avis Google Maps" in na


def test_live_seed_never_injects_the_runtime_placeholder_marker():
    """Harness-only fields must not manufacture a false client-facing defect."""
    import live_verify as lv

    wf = {"nodes": [_n("Transformer", "n8n-nodes-base.set", {
        "assignments": {"assignments": [{
            "name": "={{ $json.intention }}", "value": "={{ $json.inconnu }}",
        }]},
    })]}
    seed = lv._seed_payload(wf)
    assert seed["intention"] == "Donnée de test"
    assert seed["inconnu"] == "Donnée de test"
    assert "Valeur exemple" not in seed.values()


def test_live_webhookify_retargets_removed_trigger_references():
    """The harness seed replaces trigger data without breaking explicit refs."""
    import live_verify as lv

    wf = {"nodes": [
        _n("Stripe Trigger", "n8n-nodes-base.stripeTrigger", {}),
        _n("Normaliser", "n8n-nodes-base.set", {
            "assignments": {"assignments": [
                {"name": "id", "value":
                 "={{ $('Stripe Trigger').item.json.data.object.id }}"},
                {"name": "email", "value":
                 '={{ $node["Stripe Trigger"].json.customer_email }}'},
            ]},
        }),
    ], "connections": {
        "Stripe Trigger": {"main": [[{
            "node": "Normaliser", "type": "main", "index": 0,
        }]]},
    }}
    lv._webhookify(wf, {"data": {"object": {"id": "in_1"}}})
    names = {node["name"] for node in wf["nodes"]}
    assert "Stripe Trigger" not in names
    assert "Fluxo Seed" in names
    blob = json.dumps(wf, ensure_ascii=False)
    assert "$('Stripe Trigger')" not in blob
    assert '$node["Stripe Trigger"]' not in blob
    assert "$('Fluxo Seed')" in blob
    normaliser = next(node for node in wf["nodes"] if node["name"] == "Normaliser")
    values = [
        row["value"]
        for row in normaliser["parameters"]["assignments"]["assignments"]
    ]
    assert any('$node["Fluxo Seed"]' in value for value in values)


def test_live_webhookify_supplies_neutral_pdf_to_document_workflow():
    """Le webhook de banc remplace Gmail/Drive sans perdre le binaire PDF attendu."""
    import live_verify as lv

    wf = {"nodes": [_n("Extraire PDF", "n8n-nodes-base.extractFromFile", {
        "operation": "pdf", "binaryPropertyName": "data"})], "connections": {}}
    lv._webhookify(wf, {"facture": "test"})
    seed = next(n for n in wf["nodes"] if n["name"] == "Fluxo Seed")
    code = seed["parameters"]["jsCode"]
    assert '"mimeType": "application/pdf"' in code
    assert '"fileName": "fluxo-banc.pdf"' in code

    # 0-FP sur corpus : détecté SSI httpRequest ET params mentionnant apify.com
    import glob
    flagged = mism = 0
    for path in glob.glob(str(HERE / "eval" / "corpus_*.jsonl")) + \
            [str(HERE / "data" / "catalogue_templates.jsonl")]:
        try:
            fh = open(path)
        except FileNotFoundError:
            continue
        for line in fh:
            if not line.strip():
                continue
            try:
                wf = json.loads(line).get("workflow") or {}
            except Exception:
                continue
            for n in wf.get("nodes") or []:
                det = lv._is_apify_call(n)
                truth = (str(n.get("type", "")).lower().endswith(".httprequest")
                         and "apify.com" in json.dumps(n.get("parameters") or {}).lower())
                flagged += int(det)
                mism += int(det != truth)
    assert mism == 0, f"{mism} incohérence(s) détecteur Apify sur corpus"


def test_transcribe_endpoint_helpers():
    """/api/transcribe (dictée Whisper) : mapping Content-Type -> extension, multipart
    bien formé (fichier + model + language), et erreur propre si OPENAI_API_KEY absente."""
    import importlib.util
    import os as _os
    spec = importlib.util.spec_from_file_location("srv_tr", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    # Content-Type -> (ext, mime) : webm par défaut, mp4 pour Safari
    assert srv._audio_ext_mime("audio/webm;codecs=opus") == ("webm", "audio/webm")
    assert srv._audio_ext_mime("audio/mp4") == ("mp4", "audio/mp4")
    assert srv._audio_ext_mime("") == ("webm", "audio/webm")

    # multipart : contient le fichier nommé, le modèle et la langue ; frontière cohérente
    body, ct = srv._multipart_audio(b"\x00\x01BINARY", "audio/mp4", "fr")
    assert ct.startswith("multipart/form-data; boundary=----fluxo")
    b = ct.split("boundary=", 1)[1]
    assert b.encode() in body and b'filename="audio.mp4"' in body
    assert b'name="model"' in body and b"whisper-1" in body
    assert b'name="language"' in body and b"fr\r\n" in body
    assert b"\x00\x01BINARY" in body                      # octets bruts préservés
    assert b.encode() not in b"\x00\x01BINARY"            # pas de collision de frontière

    # sans AUCUNE clé -> erreur explicite (jamais de crash, jamais d'appel)
    _po = _os.environ.pop("OPENAI_API_KEY", None)
    _pg = _os.environ.pop("GROQ_API_KEY", None)
    try:
        text, err = srv._transcribe(b"abc", "audio/webm", "fr")
        assert text is None and err and ("OPENAI_API_KEY" in err or "GROQ_API_KEY" in err)
    finally:
        if _po is not None:
            _os.environ["OPENAI_API_KEY"] = _po
        if _pg is not None:
            _os.environ["GROQ_API_KEY"] = _pg


def test_openrouter_auth_failure_is_actionable():
    """Une clé OpenRouter invalide ne doit jamais apparaître comme une réponse vide."""
    import importlib.util

    class _ProviderError(Exception):
        code = 401

    spec = importlib.util.spec_from_file_location("srv_or_auth", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    hint = srv._openrouter_failure_hint(_ProviderError())
    assert "HTTP 401" in hint
    assert "OPENROUTER_API_KEY" in hint


def test_live_candidate_requires_a_real_n8n_execution():
    """Une barrière n8n indisponible ne vaut jamais une exécution sans erreur."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("srv_live_pick", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    wf = {"name": "candidate", "nodes": [], "connections": {}}
    assert srv._best_live_candidate(None, wf, [], 0, None, []) is None
    picked = srv._best_live_candidate(None, wf, [], 0, {"ran": True}, [])
    assert picked and picked[0] == wf and picked[4] == 0


def test_local_candidate_score_prefers_requested_service_coverage():
    """Un workflow hors périmètre ne gagne pas juste parce qu'il a moins d'erreurs."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("srv_local_score", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    ask = "Envoie vers Google Sheets, Slack et Notion"
    lead = {"nodes": [{"type": "n8n-nodes-base.gmail"}], "connections": {}}
    covered = {"nodes": [
        {"type": "n8n-nodes-base.googleSheets"},
        {"type": "n8n-nodes-base.slack"},
        {"type": "n8n-nodes-base.notion"},
    ], "connections": {}}
    assert srv._local_candidate_score(ask, "", covered, [{"status": "error"}]) \
        < srv._local_candidate_score(ask, "", lead, [])


def test_efficiency_policy_is_explicit_and_leaves_current_unchanged():
    import importlib.util

    spec = importlib.util.spec_from_file_location("srv_policy", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    assert srv._build_ladder(False, False) == srv.BUILD_LADDER
    assert srv._build_ladder(True, True, "efficient_v1") == [
        srv.GPT_OSS_120B, srv.MINIMAX_M3, srv.KIMI_K3,
    ]
    assert srv._build_ladder(True, True, "efficient_v2") == [
        srv.GPT_OSS_120B, srv.GPT_OSS_120B, srv.KIMI_K3,
    ]
    assert srv._build_ladder(True, False, "efficient_v3") == [
        srv.LAGUNA_S, srv.GLM, srv.SONNET, srv.KIMI_K3,
    ]
    assert srv._OR_MAX_OUT[srv.LAGUNA_S] == 8000
    assert srv.NEMOTRON_NANO == "nvidia/nemotron-3-nano-30b-a3b"
    assert srv._cheap_first_allowed({"services_nommes": []})
    assert not srv._cheap_first_allowed({"services_nommes": ["Shopify", "Zendesk"]})
    with pytest.raises(ValueError, match="politique modèle inconnue"):
        srv._build_ladder(False, False, "unknown")


def test_named_integrations_are_required_before_first_generation():
    """Salesforce/Zendesk must not be discovered only after a costly live run."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("srv_contract", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    generic_crm = {"nodes": [
        {"name": "Créer CRM", "type": "n8n-nodes-base.googleSheets"},
    ], "connections": {}}
    ask = "Synchronise Salesforce, Zendesk, Pipedrive et Xero"
    assert srv._uncovered_services(ask, generic_crm) == [
        "salesforce", "pipedrive", "zendesk", "xero",
    ]
    assert srv._uncovered_services(
        "Envoie le bilan à client@gmail.com", generic_crm
    ) == []
    assert srv._uncovered_services(
        "Lis Gmail puis envoie le bilan à client@gmail.com", generic_crm
    ) == ["gmail"]
    generic_http = {"nodes": [
        {"name": "QuickBooks Online", "type": "n8n-nodes-base.httpRequest"},
        {"name": "Gemini à la place d'OpenAI",
         "type": "@n8n/n8n-nodes-langchain.googleGemini"},
    ], "connections": {}}
    assert srv._uncovered_services(
        "Créer le reçu dans QuickBooks Online puis rédiger avec OpenAI", generic_http
    ) == ["quickbooks", "openai"]

    native = {"nodes": [
        {"name": "QuickBooks", "type": "n8n-nodes-base.quickBooks"},
        {"name": "OpenAI", "type": "@n8n/n8n-nodes-langchain.openAi"},
    ], "connections": {}}
    assert srv._uncovered_services(
        "Créer le reçu dans QuickBooks Online puis rédiger avec OpenAI", native
    ) == []

    requirements = srv._generation_requirement_lines({
        "canaux_sortie": ["email"],
        "declencheur": "recurrent",
        "services_nommes": ["Salesforce", "Zendesk", "Salesforce"],
        "forme": ["en français"],
    })
    assert requirements == [
        "Canaux de sortie EXIGÉS : email",
        "Déclencheur exigé : recurrent",
        "Intégrations explicitement demandées : Salesforce, Zendesk. Elles doivent "
        "avoir des nœuds réels, câblés et utiles ; un outil générique ne les remplace pas.",
        "Forme du contenu : en français",
    ]


def test_incomplete_fragment_assembly_is_rejected_before_live_gate():
    """A certified generic chain must not hide a named-integration omission."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("srv_assembly_contract", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    logs: list[str] = []
    incomplete = {"nodes": [
        {"name": "Notification", "type": "n8n-nodes-base.slack"},
    ], "connections": {}}
    ask = "À chaque commande Shopify, crée un ticket Zendesk et préviens Slack"

    assert srv._accept_preassembled_coverage(ask, incomplete, logs.append) is None
    assert "shopify" in logs[0]
    assert "zendesk" in logs[0]

    covered = {"nodes": [
        {"name": "Commande", "type": "n8n-nodes-base.shopify"},
        {"name": "Ticket", "type": "n8n-nodes-base.zendesk"},
        {"name": "Notification", "type": "n8n-nodes-base.slack"},
    ], "connections": {}}
    assert srv._accept_preassembled_coverage(ask, covered, logs.append) is covered


def test_run_bounded_node_timeout():
    """Garde-fou par nœud (bug modify figé 22/07 sur un flux lent) : _run_bounded abandonne
    une fonction qui pend, sans bloquer le job, propage résultats et exceptions ; le statut
    'timeout' n'est jamais compté comme défaut bloquant."""
    import time as _t
    import importlib.util
    spec = importlib.util.spec_from_file_location("srv_tb", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    assert srv._run_bounded(lambda: 42, 1.0) == (42, False)      # résultat rapide -> renvoyé

    t0 = _t.time()                                               # fonction qui pend
    res, timed = srv._run_bounded(lambda: _t.sleep(5) or "x", 0.2)
    assert res is None and timed is True
    assert _t.time() - t0 < 2          # a rendu la main tout de suite, pas au bout de 5 s

    def _boom():                                                # exception propagée telle quelle
        raise ValueError("boum")
    try:
        srv._run_bounded(_boom, 1.0)
        assert False, "aurait dû lever"
    except ValueError:
        pass

    assert "timeout" not in srv._BAD   # un nœud abandonné n'est jamais bloquant


def test_gate_off_reason():
    """Filet « exécuté et prouvé » (Léo 21/07 pt 1) : exec vide ou 100 % comptes -> raison
    nommée pour gate_off ; dès qu'un nœud a VRAIMENT produit -> None (pas de faux drapeau)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("srv_go", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)
    gor = srv._gate_off_reason

    # exec vide (banc local HS) -> raison explicite
    assert gor([]) is not None and "banc local" in gor([])
    # tout skip/auth (workflow 100 % comptes) -> raison « à prouver après connexion »
    r = gor([{"node": "T", "status": "ok", "msg": "déclencheur"},
             {"node": "Gmail", "status": "auth", "msg": "compte requis"},
             {"node": "Sheets", "status": "skip", "msg": "non exécuté"}])
    assert r is not None and "comptes" in r
    # le déclencheur seul ne compte JAMAIS comme preuve
    assert gor([{"node": "T", "status": "ok", "msg": "déclencheur"}]) is not None
    # un nœud a réellement produit -> None (aucun faux drapeau)
    assert gor([{"node": "T", "status": "ok", "msg": "déclencheur"},
                {"node": "HTTP", "status": "ok", "msg": "3 item(s) reçus"},
                {"node": "Gmail", "status": "auth", "msg": "compte requis"}]) is None
    # même avec des échecs à côté, une vraie exécution existe -> None (les échecs sont
    # déjà signalés par le rapport, gate_off n'est pas leur canal)
    assert gor([{"node": "HTTP", "status": "ok", "msg": "2 item(s)"},
                {"node": "Code", "status": "crash", "msg": "boom"}]) is None


def test_enforce_client_resources():
    """Ressources client réinjectées au build (Léo 21/07) : chat_id Telegram fourni dans
    answers -> imposé dans le nœud (comme l'email). Expression / absence -> jamais touché."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("srv_cr", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    wf = {"nodes": [{"name": "Notif", "type": "n8n-nodes-base.telegram",
                     "parameters": {"chatId": ""}}]}
    srv._enforce_user_values(wf, "envoie-moi une alerte Telegram",
                             "chat ID Telegram à utiliser: 5208904816")
    assert wf["nodes"][0]["parameters"]["chatId"] == "5208904816"

    # expression dynamique -> intouchée
    wf2 = {"nodes": [{"name": "N", "type": "n8n-nodes-base.telegram",
                      "parameters": {"chatId": "={{ $json.chat }}"}}]}
    srv._enforce_user_values(wf2, "", "chat ID Telegram à utiliser: 999")
    assert wf2["nodes"][0]["parameters"]["chatId"] == "={{ $json.chat }}"

    # valeur non fournie -> rien n'est inventé
    wf3 = {"nodes": [{"name": "N", "type": "n8n-nodes-base.telegram",
                      "parameters": {"chatId": ""}}]}
    srv._enforce_user_values(wf3, "envoie un message Telegram", "")
    assert wf3["nodes"][0]["parameters"]["chatId"] == ""

    # WhatsApp phoneNumberId généralisé
    wf4 = {"nodes": [{"name": "W", "type": "n8n-nodes-base.whatsApp",
                      "parameters": {"phoneNumberId": ""}}]}
    srv._enforce_user_values(wf4, "envoie sur WhatsApp", "phoneNumberId: 123456789012345")
    assert wf4["nodes"][0]["parameters"]["phoneNumberId"] == "123456789012345"


def test_antirobot_host_rss():
    """RSS anti-robot (Léo 21/07) : les hôtes qui bloquent notre UA de test sont reconnus
    -> le sandbox les sortira « blocked » (à confirmer), pas « error » rouge."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("srv_rss", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)
    for u in ("https://www.reddit.com/r/python/.rss", "https://feeds.ign.com/ign/all",
              "https://x.com/i/rss", "https://www.linkedin.com/feed",
              "https://www.nytimes.com/section/world/rss.xml"):
        assert srv._antirobot_host(u) is True, u
    for u in ("https://news.ycombinator.com/rss", "https://geo.api.gouv.fr/communes",
              "https://blog.example.com/feed", "https://api.frankfurter.app/latest", ""):
        assert srv._antirobot_host(u) is False, u


def test_agg_empty_auth_cascade():
    from dataflow_lint import _auth_ancestor

    # structure ag011 : HubSpot(auth) -> Calculer(code) -> Merge(flux) -> Agréger(code)
    by = {
        "HubSpot": {"type": "n8n-nodes-base.httpRequest"},
        "Calculer": {"type": "n8n-nodes-base.code"},
        "Merge": {"type": "n8n-nodes-base.merge"},
        "Agréger": {"type": "n8n-nodes-base.code"},
    }
    parents = {"HubSpot": [], "Calculer": ["HubSpot"],
               "Merge": ["Calculer"], "Agréger": ["Merge"]}

    # source HubSpot à connecter -> l'agrégat vide DÉCOULE d'elle : déclassé (au-delà du Merge)
    pstat = {"HubSpot": "auth", "Calculer": "auth", "Merge": "ok", "Agréger": "empty_field"}
    assert _auth_ancestor("Agréger", parents, by, pstat) in ("HubSpot", "Calculer")

    # aucune source à compte en amont -> reste rouge (vrai défaut, pas déclassé)
    pstat2 = {"HubSpot": "ok", "Calculer": "ok", "Merge": "ok", "Agréger": "empty_field"}
    assert _auth_ancestor("Agréger", parents, by, pstat2) is None

    # parent DIRECT à compte -> trouvé
    assert _auth_ancestor("Calculer", parents, by, {"HubSpot": "auth"}) == "HubSpot"

    # un nœud de FLUX 'skip' n'est jamais un bloqueur ; un nœud de SERVICE 'skip' l'est
    by_svc = {"Shopify": {"type": "n8n-nodes-base.shopify"}, "M": {"type": "n8n-nodes-base.merge"},
              "A": {"type": "n8n-nodes-base.code"}}
    par_svc = {"Shopify": [], "M": ["Shopify"], "A": ["M"]}
    assert _auth_ancestor("A", par_svc, by_svc, {"Shopify": "skip", "M": "skip"}) == "Shopify"
    assert _auth_ancestor("A", {"A": ["M"], "M": []},
                          {"M": {"type": "n8n-nodes-base.merge"}, "A": {}},
                          {"M": "skip"}) is None   # merge 'skip' seul -> pas de bloqueur

    # pas de boucle infinie sur un cycle
    assert _auth_ancestor("A", {"A": ["B"], "B": ["A"]}, {"A": {}, "B": {}}, {}) is None


def test_splitout_source():
    wf = {"nodes": [
        _n("Trig", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Normaliser", "n8n-nodes-base.code",
           {"jsCode": "return [{json:{allNews: [1,2], count: 2}}];"}),
        _n("Séparer", "n8n-nodes-base.splitOut", {"fieldToSplitOut": "allNews"})],
        "connections": {
            "Trig": {"main": [[{"node": "Normaliser", "type": "main", "index": 0},
                                {"node": "Séparer", "type": "main", "index": 0}]]}}}
    assert idem_fix.fix_splitout_source(wf) == 1
    # le splitOut est rebranché sur le producteur
    assert any(l["node"] == "Séparer"
               for l in wf["connections"]["Normaliser"]["main"][0])
    assert not any(l["node"] == "Séparer"
                   for l in wf["connections"]["Trig"]["main"][0])
    assert idem_fix.fix_splitout_source(wf) == 0   # idempotent


def test_v4_accented_refs():
    from validator import validate
    wf = {"nodes": [
        _n("Créer résumé", "n8n-nodes-base.code",
           {"jsCode": "return [{json:{a:1}}];"}),
        _n("Envoi", "n8n-nodes-base.set",
           {"assignments": {"assignments": [
               {"id": "1", "name": "x",
                "value": "={{ $('Créer résumé').first().json.a }}", "type": "string"}]}})],
        "connections": {"Créer résumé": {"main": [[{"node": "Envoi", "type": "main", "index": 0}]]}}}
    fant = [i for i in validate(wf, {"n8n-nodes-base.code", "n8n-nodes-base.set"})
            if "n'existe pas" in str(i.get("detail", ""))]
    assert fant == [], f"faux positifs accents: {fant}"


def test_folder_find_or_create():
    wf = {"nodes": [
        _n("T", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Créer dossier", "n8n-nodes-base.googleDrive",
           {"resource": "folder", "name": "Rapports"}),
        _n("Suite", "n8n-nodes-base.code",
           {"jsCode": "const d = $('Créer dossier').first().json.id; return [{json:{d}}];"})],
        "connections": {
            "T": {"main": [[{"node": "Créer dossier", "type": "main", "index": 0}]]},
            "Créer dossier": {"main": [[{"node": "Suite", "type": "main", "index": 0}]]}}}
    assert idem_fix.fix_folder_find_or_create(wf) == 1
    noms = {n["name"] for n in wf["nodes"]}
    assert {"Trouver dossier 1", "Dossier (id) 1"} <= noms
    # la référence aval est retargetée vers le nœud d'id fusionné
    code = next(n for n in wf["nodes"] if n["name"] == "Suite")["parameters"]["jsCode"]
    assert "Dossier (id) 1" in code and "Créer dossier" not in code
    assert idem_fix.fix_folder_find_or_create(wf) == 0


def test_notion_golden_fill():
    """S2.2 : un nœud Notion à databaseId/pageId VIDE reçoit la base dorée au banc
    (comme Sheets/Slack) — l'exécution devient jugeable au lieu de « à connecter ».
    Une valeur déjà posée n'est JAMAIS écrasée ; clé absente -> rien d'ajouté."""
    import live_verify as lv
    lv._api = lambda *a, **k: ({}, 0)   # offline : pas d'inventaire vivant en test

    res = (lv.GOLDEN.get("resources") or {})
    assert res.get("notionDatabaseId"), "notionDatabaseId manquant dans golden_creds"

    wf = {"nodes": [
        _n("Sortie notion (exigée)", "n8n-nodes-base.notion",
           {"resource": "databasePage", "operation": "create",
            "databaseId": {"__rl": True, "mode": "list", "value": ""}}),
        _n("Déjà réglé", "n8n-nodes-base.notion",
           {"resource": "databasePage", "operation": "create",
            "databaseId": {"__rl": True, "mode": "id", "value": "abc123"}}),
        _n("Sans clé", "n8n-nodes-base.notion",
           {"resource": "database", "operation": "search", "text": "x"})],
        "connections": {}}
    lv._attach_golden(wf, set())
    p0 = wf["nodes"][0]["parameters"]
    assert p0["databaseId"]["value"] == res["notionDatabaseId"]      # rempli
    assert wf["nodes"][1]["parameters"]["databaseId"]["value"] == "abc123"  # intact
    assert "databaseId" not in wf["nodes"][2]["parameters"]          # pas inventé

    named = {"nodes": [_n("Créer dans la base client", "n8n-nodes-base.notion", {
        "resource": "databasePage", "operation": "create",
        "databaseId": {"__rl": True, "mode": "id",
                       "value": "={{ $('Id Notion « Requêtes »').first().json.notionId }}"},
    })], "connections": {}}
    named_needs = set()
    lv._attach_golden(named, named_needs)
    assert named["nodes"][0]["disabled"] is True
    assert "Créer dans la base client" in named_needs


def test_live_verify_reconciles_generic_hubspot_auth(monkeypatch):
    """A real HubSpot App Token must cover generic HubSpot HTTP nodes in the live gate."""
    import live_verify as lv

    monkeypatch.setattr(lv, "_api", lambda *_a, **_kw: ({
        "data": [{"id": "hs-test", "name": "HubSpot test", "type": "hubspotAppToken"}],
    }, 200))
    wf = {"nodes": [_n("Chercher deal", "n8n-nodes-base.httpRequest", {
        "authentication": "genericCredentialType",
        "genericAuthType": "httpHeaderAuth",
        "sendHeaders": True,
        "url": "https://api.hubapi.com/crm/v3/objects/deals/search",
    })], "connections": {}}
    assert lv._attach_golden(wf, set()) == 1
    node = wf["nodes"][0]
    assert node["credentials"] == {
        "hubspotAppToken": {"id": "hs-test", "name": "HubSpot test"},
    }
    assert node["parameters"]["authentication"] == "predefinedCredentialType"
    assert node["parameters"]["nodeCredentialType"] == "hubspotAppToken"
    assert "genericAuthType" not in node["parameters"]


def test_live_verify_reconciles_predefined_service_http_auth(monkeypatch):
    """A predefined HTTP credential selector must receive the live service account."""
    import live_verify as lv

    monkeypatch.setattr(lv, "_api", lambda *_a, **_kw: ({"data": [
        {"id": "hs-test", "name": "HubSpot test", "type": "hubspotAppToken"},
        {"id": "notion-test", "name": "Notion test", "type": "notionApi"},
    ]}, 200))
    wf = {"nodes": [
        _n("Contacts", "n8n-nodes-base.httpRequest", {
            "authentication": "genericCredentialType",
            "genericAuthType": "httpHeaderAuth",
            "nodeCredentialType": "hubspotOAuth2Api",
            "url": "https://api.hubapi.com/crm/v3/objects/contacts",
            "headerParameters": {"parameters": [
                {"name": "Authorization", "value": "Bearer stale"},
                {"name": "Content-Type", "value": "application/json"}]},
        }),
        _n("Créer base", "n8n-nodes-base.httpRequest", {
            "method": "POST", "authentication": "predefinedCredentialType",
            "nodeCredentialType": "notionApi",
            "url": "https://api.notion.com/v1/databases",
            "headerParameters": {"parameters": [
                {"name": "Notion-Version", "value": "2022-06-28"}]},
        }),
    ], "connections": {}}

    assert lv._attach_golden(wf, set()) == 2
    assert wf["nodes"][0]["credentials"]["hubspotAppToken"]["id"] == "hs-test"
    assert wf["nodes"][0]["parameters"]["headerParameters"]["parameters"] == [
        {"name": "Content-Type", "value": "application/json"}]
    assert wf["nodes"][1]["credentials"]["notionApi"]["id"] == "notion-test"
    assert wf["nodes"][1]["parameters"]["headerParameters"]["parameters"]


def test_modify_delta_rules():
    """Règle du delta (Léo 22/07) : une modif ne re-questionne ni ne perd les valeurs
    non concernées. Cas canon : « ajoute une copie sur un Google Doc » sur un workflow
    qui envoie déjà par email -> 0 question email, email intact."""
    import intake

    # 1) placed_values : valeurs configurées extraites, expressions ignorées
    wf = {"nodes": [
        _n("Envoyer rapport", "n8n-nodes-base.gmail",
           {"sendTo": "client@acme.fr", "message": "={{ $json.corps }}"}),
        _n("Notif", "n8n-nodes-base.telegram", {"chatId": "5208904816"}),
        _n("Lire", "n8n-nodes-base.googleSheets",
           {"documentId": {"__rl": True, "mode": "id",
                           "value": "={{ $('Id').first().json.sid }}"}})]}
    placed = intake.placed_values(wf)
    assert "client@acme.fr" in placed and "5208904816" in placed
    assert "$(" not in placed                     # jamais d'expression

    # 2) filtre déterministe : la question email tombe (email connu, instruction hors sujet)
    qs = [{"q": "À quelle adresse email envoyer le rapport ?", "opts": ["a", "b"]},
          {"q": "Quel titre pour le Google Doc ?", "opts": ["x", "y"]}]
    out = intake.filter_known_questions(
        qs, {"email": "client@acme.fr"}, "ajoute une copie sur un Google Doc")
    assert [q["q"] for q in out] == ["Quel titre pour le Google Doc ?"]
    # ...mais reste si l'instruction PARLE de l'email (changement voulu)
    out2 = intake.filter_known_questions(
        qs, {"email": "client@acme.fr"}, "change l'adresse email de destination")
    assert len(out2) == 2

    # 3) préservation : la régénération a perdu/réinventé l'email -> restauré
    import importlib.util
    spec = importlib.util.spec_from_file_location("srv_md", HERE / "site" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)
    base = {"nodes": [_n("Envoyer rapport", "n8n-nodes-base.gmail",
                         {"sendTo": "client@acme.fr"})]}
    new = {"nodes": [_n("Envoyer rapport", "n8n-nodes-base.gmail",
                        {"sendTo": ""}),
                     _n("Créer Doc", "n8n-nodes-base.googleDocs", {})]}
    assert srv._preserve_untouched_values(
        base, new, "ajoute une copie sur un Google Doc", "") == 1
    assert new["nodes"][0]["parameters"]["sendTo"] == "client@acme.fr"
    # valeur réinventée (non citée) -> restaurée aussi
    new2 = {"nodes": [_n("Envoyer rapport", "n8n-nodes-base.gmail",
                         {"sendTo": "invente@example.com"})]}
    assert srv._preserve_untouched_values(base, new2, "ajoute une copie", "") == 1
    assert new2["nodes"][0]["parameters"]["sendTo"] == "client@acme.fr"
    # nouvelle valeur CITÉE par l'instruction -> gardée (changement voulu)
    new3 = {"nodes": [_n("Envoyer rapport", "n8n-nodes-base.gmail",
                         {"sendTo": "autre@zed.fr"})]}
    assert srv._preserve_untouched_values(
        base, new3, "envoie plutôt à autre@zed.fr", "") == 0
    assert new3["nodes"][0]["parameters"]["sendTo"] == "autre@zed.fr"


def test_intake_requires_unnamed_sheets_and_notion_destinations():
    """Les destinations métier inconnues sont demandées avant de construire."""
    import intake

    ask = ("Quand une facture arrive, vérifie les doublons dans Google Sheets puis "
           "crée une dépense validée dans Notion.")
    qs = intake.ensure_resource_questions(ask, [])
    assert len(qs) == 2
    assert any("tableau" in q["q"].lower() for q in qs)
    assert any("notion" in q["q"].lower() for q in qs)
    assert all("api" not in q["q"].lower() for q in qs)
    assert all(q["opts"] == [] for q in qs)

    # Une destination nommée n'est pas redemandée, mais ses colonnes sont
    # indispensables : le moteur ne les invente plus.
    named = "Écris dans le Google Sheet « Factures » et la base Notion « Dépenses »."
    named_qs = intake.ensure_resource_questions(named, [])
    assert len(named_qs) == 2
    assert all("colonnes" in q["q"].lower() and q["opts"] == [] for q in named_qs)
    existing = [{"q": "Quel tableau existant veux-tu utiliser ?", "opts": []}]
    assert len(intake.ensure_resource_questions(ask, existing)) == 2

    airtable = intake.ensure_resource_questions(
        "Enregistre le score et la décision dans Airtable.", []
    )
    assert len(airtable) == 1
    assert "base" in airtable[0]["q"].lower() and "table" in airtable[0]["q"].lower()
    assert airtable[0]["opts"] == []

    named_airtable = intake.ensure_resource_questions(
        "Ajoute chaque prospect dans ma table Airtable « Prospects ».", []
    )
    assert len(named_airtable) == 1
    assert "colonnes" in named_airtable[0]["q"].lower()
    assert named_airtable[0]["opts"] == []


def test_live_gate_disables_unresolved_airtable_destination(monkeypatch):
    """A golden table must not receive writes using arbitrary client field names."""
    import live_verify as lv

    monkeypatch.setattr(lv, "_api", lambda *_a, **_kw: ({}, 0))
    needs = set()
    wf = {"nodes": [_n("Créer Airtable", "n8n-nodes-base.airtable", {
        "resource": "record", "operation": "create",
        "base": {"__rl": True, "mode": "list", "value": ""},
        "table": {"__rl": True, "mode": "list", "value": ""},
        "columns": {"mappingMode": "defineBelow", "value": {"score": 10}},
    }, typeVersion=2.1)], "connections": {}}
    lv._attach_golden(wf, needs)
    assert wf["nodes"][0]["disabled"] is True
    assert "Créer Airtable" in needs

    # Les noms de base/table du client ne sont pas des identifiants Airtable. Ils
    # doivent recevoir les ressources dorées avant d'être neutralisés au banc, afin
    # que l'import/activation ne casse pas le reste du workflow.
    named = {"nodes": [_n("Journal Airtable", "n8n-nodes-base.airtable", {
        "resource": "record", "operation": "create",
        "base": {"__rl": True, "mode": "list", "value": "Sales CRM"},
        "table": {"__rl": True, "mode": "list", "value": "Opportunities"},
        "columns": {"mappingMode": "defineBelow", "value": {"score": 10}},
    }, typeVersion=2.1)], "connections": {}}
    lv._attach_golden(named, needs)
    params = named["nodes"][0]["parameters"]
    assert params["base"]["value"] == lv.GOLDEN["resources"]["airtableBaseId"]
    assert params["table"]["value"] == lv.GOLDEN["resources"]["airtableTableId"]
    assert named["nodes"][0]["disabled"] is True
    assert "Journal Airtable" in needs

    dynamic = {"nodes": [_n("Journal Airtable dynamique", "n8n-nodes-base.airtable", {
        "resource": "record", "operation": "create",
        "base": {"__rl": True, "mode": "id", "value": "={{ $json.airtableBaseId }}"},
        "table": {"__rl": True, "mode": "id", "value": "={{ $json.airtableTableId }}"},
        "columns": {"mappingMode": "autoMapInputData"},
    }, typeVersion=2.1)], "connections": {}}
    lv._attach_golden(dynamic, needs)
    assert dynamic["nodes"][0]["disabled"] is True
    assert "Journal Airtable dynamique" in needs

    sheet = {"nodes": [_n("Journal Sheet dynamique", "n8n-nodes-base.googleSheets", {
        "resource": "sheet", "operation": "append",
        "documentId": {"__rl": True, "mode": "id", "value": "={{ $json.spreadsheetId }}"},
        "sheetName": {"__rl": True, "mode": "id", "value": "gid=0"},
        "columns": {"mappingMode": "autoMapInputData"},
    })], "connections": {}}
    lv._attach_golden(sheet, needs)
    assert sheet["nodes"][0]["disabled"] is True
    assert "Journal Sheet dynamique" in needs


def test_unconfigured_exception_alert_becomes_noop_only_when_optional():
    """Une alerte d'exception sans canal ne doit pas bloquer la livraison entière."""
    wf = {"nodes": [
        _n("Alerter l'exception sûre", "n8n-nodes-base.gmail", {
            "resource": "message", "sendTo": "",
            "subject": "Erreur de traitement", "message": "Une exception est survenue",
        }, credentials={"gmailOAuth2": {"id": "stale"}}),
        _n("Envoyer le rapport", "n8n-nodes-base.gmail", {
            "resource": "message", "operation": "send", "sendTo": "",
            "subject": "Votre rapport", "message": "Bonjour",
        }),
    ], "connections": {}}
    assert idem_fix.fix_unconfigured_exception_alert(wf) == 1
    assert wf["nodes"][0]["type"] == "n8n-nodes-base.noOp"
    assert "credentials" not in wf["nodes"][0]
    assert wf["nodes"][1]["type"] == "n8n-nodes-base.gmail"
    assert idem_fix.fix_unconfigured_exception_alert(wf) == 0


def test_safe_stop_becomes_clean_terminal_only_after_non_write_guard():
    wf = {"nodes": [
        _n("Stop erreur facture incomplète", "n8n-nodes-base.stopAndError", {
            "errorMessage": "Extraction incomplète : aucun brouillon comptable créé."}),
        _n("Stop erreur générique", "n8n-nodes-base.stopAndError", {
            "errorMessage": "Erreur réseau inconnue"}),
    ], "connections": {}}
    assert idem_fix.fix_safe_stop_as_noop(wf) == 1
    assert wf["nodes"][0]["type"] == "n8n-nodes-base.noOp"
    assert wf["nodes"][1]["type"] == "n8n-nodes-base.stopAndError"
    assert idem_fix.fix_safe_stop_as_noop(wf) == 0


def test_resource_answers_reach_sheets_and_notion_without_title_cross_talk():
    """Les réponses métier nommées alimentent le bon réparateur, jamais l'autre."""
    answers = (
        "Dans quel tableau Google Sheets veux-tu enregistrer les résultats ? : Factures 2026"
        " | Dans quelle base Notion veux-tu créer les éléments ? : Dépenses validées"
    )
    sheets = {"nodes": [_n("Écrire", "n8n-nodes-base.googleSheets",
        {"operation": "append", "documentId": ""})], "connections": {}}
    notion = {"nodes": [_n("Créer", "n8n-nodes-base.notion",
        {"resource": "databasePage", "operation": "create", "databaseId": ""})],
        "connections": {}}

    assert idem_fix.fix_sheet_by_title(sheets, answers) == 1
    assert any(n["name"] == "Trouver « Factures 2026 »" for n in sheets["nodes"])
    assert idem_fix.fix_notion_by_title(notion, answers) == 1
    assert any(n["name"] == "Trouver Notion « Dépenses validées »"
               for n in notion["nodes"])


def test_gemini_invoice_receives_the_real_pdf_binary():
    """Une analyse de facture doit transmettre le PDF, pas seulement son sujet Gmail."""
    wf = {"nodes": [
        _n("Factures", "n8n-nodes-base.gmailTrigger",
           {"filters": {"hasAttachment": True}}),
        _n("Extraire PDF", "n8n-nodes-base.code",
           {"jsCode": "return $input.all().map(i => ({json:i.json,binary:{data:i.binary.pdf}}));"}),
        _n("Analyser", "@n8n/n8n-nodes-langchain.googleGemini",
           {"resource": "text", "operation": "message",
            "modelId": "models/gemini-flash-latest",
            "messages": {"values": [{"content": "Extrais les champs de cette facture PDF"}]}}),
    ], "connections": {}}

    assert idem_fix.fix_gemini_pdf_binary_input(wf) == 1
    p = wf["nodes"][2]["parameters"]
    assert p["resource"] == "document" and p["operation"] == "analyze"
    assert p["inputType"] == "binary" and p["binaryPropertyName"] == "data"
    assert "facture PDF" in p["text"]
    assert idem_fix.fix_gemini_pdf_binary_input(wf) == 0

    # Un usage Gemini purement textuel n'est jamais modifié.
    wf2 = {"nodes": [
        _n("G", "@n8n/n8n-nodes-langchain.googleGemini",
           {"resource": "text", "operation": "message",
            "messages": {"values": [{"content": "Résume ce texte"}]}}),
    ], "connections": {}}
    assert idem_fix.fix_gemini_pdf_binary_input(wf2) == 0


def test_gmail_downloaded_pdf_routes_binary_directly_to_gemini():
    """A Drive archive must never consume the PDF before document Gemini sees it."""
    wf = {"nodes": [
        _n("Télécharger", "n8n-nodes-base.gmail",
           {"operation": "get", "options": {"downloadAttachments": True}}),
        _n("Archiver", "n8n-nodes-base.googleDrive",
           {"resource": "file", "operation": "upload"}),
        _n("Préparer", "n8n-nodes-base.code", {"jsCode": "return $input.all();"}),
        _n("Gemini", "@n8n/n8n-nodes-langchain.googleGemini",
           {"resource": "text", "operation": "message", "modelId": "models/gemini-flash-latest",
            "messages": {"values": [{"content": "Extrais cette facture PDF"}]}}),
    ], "connections": {
        "Télécharger": {"main": [[{"node": "Archiver", "type": "main", "index": 0}]]},
        "Archiver": {"main": [[{"node": "Préparer", "type": "main", "index": 0}]]},
        "Préparer": {"main": [[{"node": "Gemini", "type": "main", "index": 0}]]},
    }}
    assert idem_fix.fix_gemini_pdf_binary_input(wf) == 1
    gemini = wf["nodes"][3]["parameters"]
    assert gemini["resource"] == "document" and gemini["inputType"] == "binary"
    assert any(x["node"] == "Gemini" for x in wf["connections"]["Télécharger"]["main"][0])
    assert not wf["connections"]["Préparer"]["main"][0]
    assert idem_fix.fix_gemini_pdf_binary_input(wf) == 0


def test_unprotected_code_reference_is_guarded():
    wf = {"nodes": [_n("Vérifier", "n8n-nodes-base.code", {
        "jsCode": "const facture = $('Parser').item.json;\nreturn [{json: facture}];"})]}
    assert idem_fix.fix_unprotected_code_reference(wf) == 1
    code = wf["nodes"][0]["parameters"]["jsCode"]
    assert "try { facture = $('Parser').item.json || {}; } catch (e) { return []; }" in code
    assert idem_fix.fix_unprotected_code_reference(wf) == 0


def test_indexed_all_fallback_never_uses_ambiguous_item():
    wf = {"nodes": [_n("Contexte final", "n8n-nodes-base.code", {
        "jsCode": (
            "const items = $input.all();\n"
            "return items.map((x, index) => {\n"
            "  const original = $('Identifier').all()?.[index]?.json ?? "
            "$('Identifier').item?.json ?? {};\n"
            "  return { json: original };\n"
            "});"
        ),
    })]}
    assert idem_fix.fix_ambiguous_item_fallback(wf) == 1
    code = wf["nodes"][0]["parameters"]["jsCode"]
    assert "$('Identifier').first().json" in code
    assert "$('Identifier').item?.json" not in code
    assert idem_fix.fix_ambiguous_item_fallback(wf) == 0


def test_single_webhook_event_uses_unambiguous_named_references():
    wf = {"nodes": [
        _n("Entrée", "n8n-nodes-base.webhook", {}),
        _n("Envoyer", "n8n-nodes-base.gmail", {
            "message": "=Score {{ $('Parser').item.json.score }}",
            "subject": "={{ $('Parser').item?.json.label }}",
        }),
    ]}
    assert idem_fix.fix_single_event_item_references(wf) == 1
    params = wf["nodes"][1]["parameters"]
    assert "$('Parser').first().json.score" in params["message"]
    assert "$('Parser').first().json.label" in params["subject"]
    assert idem_fix.fix_single_event_item_references(wf) == 0

    fanout = {"nodes": wf["nodes"] + [
        _n("Séparer", "n8n-nodes-base.splitOut", {"fieldToSplitOut": "leads"}),
    ]}
    fanout["nodes"][1]["parameters"]["message"] = "={{ $('Parser').item.json.score }}"
    assert idem_fix.fix_single_event_item_references(fanout) == 0


def test_empty_object_fallback_also_catches_unexecuted_branch():
    wf = {"nodes": [_n("Restaurer", "n8n-nodes-base.code", {
        "jsCode": (
            "const items = $input.all();\n"
            "return items.map((x, index) => {\n"
            "  const decision = $('Décision').all()?.[index]?.json ?? {};\n"
            "  return { json: { ...decision } };\n"
            "});"
        ),
    })]}
    assert idem_fix.fix_code_reference_default_guards(wf) == 1
    code = wf["nodes"][0]["parameters"]["jsCode"]
    assert "let decision = {};" in code
    assert "try { decision =" in code
    assert "catch (e) { decision = {}; }" in code
    assert idem_fix.fix_code_reference_default_guards(wf) == 0


def test_notion_database_row_is_not_false_idempotence_failure():
    from prod_lint import lint
    wf = {"nodes": [
        _n("Inbox", "n8n-nodes-base.gmailTrigger", {}),
        _n("Créer une ligne", "n8n-nodes-base.notion",
           {"resource": "database", "operation": "create"}),
    ], "connections": {}}
    assert not any(d["cls"] == "idempotence" for d in lint(wf))


def test_sheet_create_is_repaired_despite_unrelated_drive_search():
    """Une recherche Drive d'archive ne doit pas masquer un Sheet recréé à chaque run."""
    wf = {"nodes": [
        _n("Chaque matin", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Lister PDF", "n8n-nodes-base.googleDrive",
           {"resource": "fileFolder", "operation": "search", "queryString": "pdf"}),
        _n("Créer suivi", "n8n-nodes-base.googleSheets",
           {"resource": "spreadsheet", "operation": "create", "title": "Suivi"}),
    ], "connections": {
        "Chaque matin": {"main": [[
            {"node": "Lister PDF", "type": "main", "index": 0},
            {"node": "Créer suivi", "type": "main", "index": 0},
        ]]},
    }}
    assert idem_fix.fix_idempotent_storage(wf) == 1
    assert wf["connections"]["Chaque matin"]["main"][0][1]["node"] == "Trouver feuille 1"
    assert idem_fix.fix_idempotent_storage(wf) == 0


def test_sheet_create_missing_resource_is_linted_then_repaired():
    """n8n rejects a Sheets create without its mandatory ``spreadsheet`` resource."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Créer journal", "n8n-nodes-base.googleSheets",
           {"operation": "create", "title": "Journal retours"}),
    ], "connections": {}}
    assert any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_model_agnostic_structure(wf) == 1
    assert wf["nodes"][0]["parameters"]["resource"] == "spreadsheet"
    assert not any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_model_agnostic_structure(wf) == 0


def test_idempotent_sheet_merge_chooses_created_spreadsheet_id():
    """First-run Sheet creation must not leave downstream .first() on an empty id."""
    wf = {"nodes": [
        _n("Id feuille 1", "n8n-nodes-base.code", {"jsCode": "return [{json:{spreadsheetId:''}}];"}),
        _n("Feuille (id) 1", "n8n-nodes-base.merge", {"mode": "append"}),
    ], "connections": {}}
    assert idem_fix.fix_idempotent_sheet_merge(wf) == 1
    raw = next(n for n in wf["nodes"] if n["name"] == "Feuille brutes (id) 1")
    node = next(n for n in wf["nodes"] if n["name"] == "Feuille (id) 1")
    assert raw["type"] == "n8n-nodes-base.merge"
    assert node["type"] == "n8n-nodes-base.code"
    code = node["parameters"]["jsCode"]
    assert "selected.spreadsheetId || selected.id" in code
    assert "$('Id feuille 1')" in code
    assert idem_fix.fix_idempotent_sheet_merge(wf) == 0


def test_reheal_converts_sheet_merge_added_in_same_cycle():
    """The server order must normalize the merge created by idempotence immediately."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("test_server", HERE / "site" / "server.py")
    server = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(server)
    wf = {"nodes": [
        _n("Chaque matin", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Créer suivi", "n8n-nodes-base.googleSheets", {
            "resource": "spreadsheet", "operation": "create", "title": "Suivi test",
        }),
    ], "connections": {
        "Chaque matin": {"main": [[{"node": "Créer suivi", "type": "main", "index": 0}]]},
    }}
    assert server._deterministic_reheal(wf) >= 2
    canonical = next(n for n in wf["nodes"] if n["name"] == "Feuille (id) 1")
    assert canonical["type"] == "n8n-nodes-base.code"


def test_generated_repair_wrappers_preserve_their_class_name():
    """Repair outcome telemetry must never collapse generated fixes into ``_w``."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("test_server_names", HERE / "site" / "server.py")
    server = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(server)

    assert server._fix_dg("fix_schedule_interval").__name__ == "fix_schedule_interval"
    assert (
        server._fix_dataflow("fix_canonical_field_refs").__name__
        == "fix_canonical_field_refs"
    )


def test_final_reheal_reapplies_resource_locator_schema_repairs():
    """A late LLM candidate cannot reintroduce activation-blocking plain strings."""
    import importlib.util

    from validator import validate

    spec = importlib.util.spec_from_file_location("test_server_final", HERE / "site" / "server.py")
    server = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(server)
    wf = {"nodes": [
        _n("Slack final", "n8n-nodes-base.slack", {
            "resource": "message", "operation": "post", "select": "channel",
            "channelId": "C012345", "text": "Terminé",
        }, typeVersion=2.5, position=[0, 0]),
    ], "connections": {}}

    assert any(issue["code"] == "V9-resourcelocator-string" for issue in validate(wf))
    assert server._deterministic_reheal(wf) >= 1
    assert not any(issue["code"] == "V9-resourcelocator-string" for issue in validate(wf))
    assert wf["nodes"][0]["parameters"]["channelId"]["value"] == "C012345"


def test_native_parameter_aliases_are_detected_repaired_and_idempotent():
    """API-shaped Airtable/HubSpot parameters must become native n8n parameters."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Doublon Airtable", "n8n-nodes-base.airtable", {
            "resource": "record", "operation": "search",
            "baseId": {"__rl": True, "mode": "list", "value": "appTest"},
            "tableName": {"__rl": True, "mode": "list", "value": "Factures"},
        }),
        _n("Lire HubSpot", "n8n-nodes-base.hubspot", {
            "resource": "contact", "operation": "get",
            "contactId": "={{ $('Chercher HubSpot').item.json.results[0].id }}",
        }),
    ], "connections": {}}

    assert len([issue for issue in lint(wf)
                if issue["cls"] in {"config", "reference"}]) >= 2
    assert idem_fix.fix_native_parameter_aliases(wf) == 3
    airtable = wf["nodes"][0]["parameters"]
    hubspot = wf["nodes"][1]["parameters"]
    assert "baseId" not in airtable and airtable["base"]["value"] == "appTest"
    assert "tableName" not in airtable and airtable["table"]["value"] == "Factures"
    assert hubspot["contactId"] == "={{ $('Chercher HubSpot').first().json.id }}"
    assert not any("baseId/tableName" in issue["msg"] or "results[0].id" in issue["msg"]
                   for issue in lint(wf))
    assert idem_fix.fix_native_parameter_aliases(wf) == 0


def test_legacy_airtable_v1_fields_become_current_resource_mapper():
    wf = {"nodes": [
        _n("Chercher", "n8n-nodes-base.airtable", {
            "operation": "search", "application": "", "table": "",
            "filterByFormula": "=LOWER({email})='x'", "options": {},
        }, typeVersion=1),
        _n("Mettre à jour", "n8n-nodes-base.airtable", {
            "operation": "update", "application": "appTest", "table": "Prospects",
            "id": "={{ $json.id }}", "fields": {"score": "={{ $json.score }}"},
            "options": {},
        }, typeVersion=1),
        _n("Créer", "n8n-nodes-base.airtable", {
            "operation": "create", "application": "appTest", "table": "Prospects",
            "fields": {"email": "={{ $json.email }}"}, "options": {},
        }, typeVersion=1),
    ], "connections": {}}

    assert idem_fix.fix_native_parameter_aliases(wf) > 0
    search, update, create = wf["nodes"]
    for node in (search, update, create):
        params = node["parameters"]
        assert node["typeVersion"] == 2.1
        assert params["resource"] == "record"
        assert isinstance(params["base"], dict)
        assert isinstance(params["table"], dict)
        assert "application" not in params and "fields" not in params
    assert "id" not in update["parameters"]
    assert update["parameters"]["columns"]["value"]["id"] == "={{ $json.id }}"
    assert update["parameters"]["columns"]["matchingColumns"] == ["id"]
    assert create["parameters"]["columns"]["value"]["email"] == "={{ $json.email }}"
    assert idem_fix.fix_native_parameter_aliases(wf) == 0


def test_retired_gemini_models_migrate_to_stable_36():
    """Both native and LangChain Gemini nodes avoid the retired 2.5 alias."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Gemini natif", "@n8n/n8n-nodes-langchain.googleGemini", {
            "modelId": {"__rl": True, "mode": "id",
                        "value": "models/gemini-flash-latest"},
        }),
        _n("Gemini chat", "@n8n/n8n-nodes-langchain.lmChatGoogleGemini", {
            "model": {"__rl": True, "mode": "id", "value": "models/gemini-2.5-flash"},
        }, typeVersion=1),
    ], "connections": {}}

    assert len([issue for issue in lint(wf) if "modèle Gemini" in issue["msg"]]) == 2
    assert idem_fix.fix_gemini_model_id(wf) == 2
    direct, chat = wf["nodes"]
    assert direct["parameters"]["modelId"]["value"] == "models/gemini-3.6-flash"
    assert chat["parameters"]["modelName"] == "models/gemini-3.6-flash"
    assert "model" not in chat["parameters"]
    assert chat["typeVersion"] == 1.1
    assert not any("modèle Gemini" in issue["msg"] for issue in lint(wf))
    assert idem_fix.fix_gemini_model_id(wf) == 0


def test_sheet_read_on_document_resource_is_linted_then_repaired():
    """Google Sheets read is a sheet operation, not a document operation."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Relire journal", "n8n-nodes-base.googleSheets", {
            "resource": "spreadsheet", "operation": "read",
            "documentId": {"__rl": True, "mode": "list", "value": "={{ $json.id }}"},
            "sheetName": {"__rl": True, "mode": "id", "value": "gid=0"},
        }),
    ], "connections": {}}
    assert any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_model_agnostic_structure(wf) == 1
    assert wf["nodes"][0]["parameters"]["resource"] == "sheet"
    assert not any(d["cls"] == "config" for d in lint(wf))


def test_drive_download_binary_policy_is_linted_then_repaired():
    """A downloaded policy must reach the agent as binary content, never empty JSON."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Télécharger politique", "n8n-nodes-base.googleDrive",
           {"resource": "file", "operation": "download"}),
        _n("Lire politique", "n8n-nodes-base.code", {"jsCode": (
            "const items = $input.all();\nconst out = [];\n"
            "for (let i = 0; i < items.length; i++) {\n"
            "  const item = items[i];\n"
            "  const policy = Buffer.from(item?.data || '', 'base64').toString('utf-8');\n"
            "  out.push({json:{policy}});\n}\nreturn out;"
        )}),
    ], "connections": {
        "Télécharger politique": {"main": [[
            {"node": "Lire politique", "type": "main", "index": 0}
        ]]},
    }}
    assert any(d["cls"] == "substance" for d in lint(wf))
    assert idem_fix.fix_drive_download_binary_text(wf) == 1
    code = wf["nodes"][1]["parameters"]["jsCode"]
    assert "await this.helpers.getBinaryDataBuffer(i," in code
    assert not any(d["cls"] == "substance" for d in lint(wf))
    assert idem_fix.fix_drive_download_binary_text(wf) == 0


def test_drive_folder_pdf_listing_is_linted_then_repaired():
    """A folder identifier cannot be used as the URL for a Drive PDF listing."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Lister PDF", "n8n-nodes-base.httpRequest", {
            "method": "GET", "url": "={{ $json.id }}",
            "options": {"queryParameters": [{
                "name": "q",
                "value": "='{{ $json.id }}' in parents and mimeType='application/pdf'",
            }]},
        }),
        _n("Éclater PDF", "n8n-nodes-base.splitOut",
           {"fieldToSplitOut": "files", "options": {}}),
    ], "connections": {
        "Lister PDF": {"main": [[
            {"node": "Éclater PDF", "type": "main", "index": 0},
        ]]},
    }}
    assert any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_drive_folder_pdf_listing(wf) == 2
    lister, split = wf["nodes"]
    assert lister["type"] == "n8n-nodes-base.googleDrive"
    assert lister["parameters"]["operation"] == "search"
    assert "in parents" in lister["parameters"]["queryString"]
    assert split["type"] == "n8n-nodes-base.code"
    assert split["parameters"]["jsCode"] == "return $input.all();"
    assert not any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_drive_folder_pdf_listing(wf) == 0


def test_hubspot_search_method_is_linted_then_repaired():
    """HubSpot CRM v3 search calls must use POST even with a JSON body."""
    from prod_lint import lint

    wf = {"nodes": [_n("Chercher bon de commande", "n8n-nodes-base.httpRequest", {
        "method": "GET",
        "url": "=https://api.hubapi.com/crm/v3/objects/deals/search",
        "sendBody": True,
        "jsonBody": "={{ JSON.stringify({filterGroups: []}) }}",
    })], "connections": {}}
    assert any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_hubspot_search_method(wf) == 1
    assert wf["nodes"][0]["parameters"]["method"] == "POST"
    assert not any(d["cls"] == "config" for d in lint(wf))
    assert idem_fix.fix_hubspot_search_method(wf) == 0


def test_gemini_markdown_answer_parser_is_linted_then_repaired():
    """A labelled Gemini answer must not leak undefined into customer messages."""
    from prod_lint import lint

    wf = {"nodes": [
        _n("Parser Gemini", "n8n-nodes-base.code", {"jsCode": (
            "const j = $input.first()?.json ?? {};\n"
            "const raw = j?.content?.parts?.[0]?.text ?? '';\n"
            "let data = {}; try { const m = String(raw).match(/\\{[\\s\\S]*\\}/); "
            "data = m ? JSON.parse(m[0]) : {}; } catch (_) {}\n"
            "return [{json:{...j, ...data, decision:data.decision, "
            "reasonSummary:data.reasonSummary, exceptionFlag:data.exceptionFlag}}];"
        )}),
        _n("Alerter", "n8n-nodes-base.slack", {
            "text": "={{ $('Parser Gemini').item.json.decision + $('Parser Gemini').item.json.reasonSummary + $('Parser Gemini').item.json.exceptionFlag }}",
        }),
    ], "connections": {}}
    assert any(d["cls"] == "substance" for d in lint(wf))
    assert idem_fix.fix_gemini_markdown_response_parser(wf) == 1
    code = wf["nodes"][0]["parameters"]["jsCode"]
    assert "fluxo:markdown-ai-parser" in code
    assert "decision" in code and "reasonSummary" in code and "exceptionFlag" in code
    assert r"\s*(approved|refused)" in code
    assert r"\s*(true|false)" in code
    assert not any(d["cls"] == "substance" for d in lint(wf))
    assert idem_fix.fix_gemini_markdown_response_parser(wf) == 0


def test_gemini_markdown_repair_preserves_agent_output_parser():
    """An agent's domain-specific ``output`` parser is not a generic Gemini parser."""
    from prod_lint import lint

    code = (
        "const agentResponse = $input.first().json;\n"
        "const raw = agentResponse?.output || agentResponse?.content?.parts?.[0]?.text || '';\n"
        "const data = JSON.parse(raw);\n"
        "return [{json:{priorite:data.priorite}}];"
    )
    wf = {"nodes": [_n("Parser lead", "n8n-nodes-base.code", {"jsCode": code})],
          "connections": {}}
    assert not any(d["cls"] == "substance" for d in lint(wf))
    assert idem_fix.fix_gemini_markdown_response_parser(wf) == 0
    assert wf["nodes"][0]["parameters"]["jsCode"] == code


def test_gemini_markdown_repair_preserves_domain_specific_gemini_parser():
    """A parser whose downstream needs invoice fields must retain its own schema."""
    from prod_lint import lint

    code = (
        "const raw = $input.first().json?.content?.parts?.[0]?.text ?? '';\\n"
        "const data = JSON.parse(raw);\\n"
        "return [{json:{fournisseur:data.fournisseur, lignes:data.lignes}}];"
    )
    wf = {"nodes": [
        _n("Parser devis", "n8n-nodes-base.code", {"jsCode": code}),
        _n("Créer dépense", "n8n-nodes-base.set", {
            "assignments": {"assignments": [{
                "name": "fournisseur",
                "value": "={{ $('Parser devis').item.json.fournisseur }}",
            }]},
        }),
    ], "connections": {}}
    assert not any(d["cls"] == "substance" for d in lint(wf))
    assert idem_fix.fix_gemini_markdown_response_parser(wf) == 0
    assert wf["nodes"][0]["parameters"]["jsCode"] == code


def test_business_if_before_sheet_create_is_not_an_idempotence_guard():
    """Un IF métier quelconque ne prouve pas qu'un Sheet existant a été recherché."""
    wf = {"nodes": [
        _n("Chaque matin", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Seulement si ventes", "n8n-nodes-base.if",
           {"conditions": {"conditions": [{"leftValue": "={{ $json.total }}"}]}}),
        _n("Créer rapport", "n8n-nodes-base.googleSheets",
           {"resource": "spreadsheet", "operation": "create", "title": "Rapport"}),
    ], "connections": {
        "Chaque matin": {"main": [[
            {"node": "Seulement si ventes", "type": "main", "index": 0}
        ]]},
        "Seulement si ventes": {"main": [[
            {"node": "Créer rapport", "type": "main", "index": 0}
        ]]},
    }}
    assert idem_fix.fix_idempotent_storage(wf) == 1
    assert wf["connections"]["Seulement si ventes"]["main"][0][0]["node"] \
        == "Trouver feuille 1"
    assert idem_fix.fix_idempotent_storage(wf) == 0


def test_idempotence_repair_never_reuses_an_existing_generated_id():
    wf = {"nodes": [
        _n("Chaque matin", "n8n-nodes-base.scheduleTrigger", {}),
        _n("Ancien nœud", "n8n-nodes-base.noOp", {}, id="idem-search-1"),
        _n("Créer rapport", "n8n-nodes-base.googleSheets",
           {"resource": "spreadsheet", "operation": "create", "title": "Rapport"}),
    ], "connections": {
        "Chaque matin": {"main": [[
            {"node": "Créer rapport", "type": "main", "index": 0}
        ]]},
    }}
    assert idem_fix.fix_idempotent_storage(wf) == 1
    ids = [node.get("id") for node in wf["nodes"] if node.get("id")]
    assert len(ids) == len(set(ids))
    assert "idem-search-2" in ids


def test_build_meter_counts_live_tokens_and_verification_llm():
    """Le budget voit le streaming et les juges, sans écraser le coût des nœuds."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "srv_meter", HERE / "site" / "server.py"
    )
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)
    job = {}
    meter = srv.BuildMeter(job)

    meter.live_gen(4000)
    assert job["costs"]["total"] > srv.CR_BASE_PLAN
    meter.usage("verif")(srv.FLASH, 0, 1000)
    llm_verif = job["costs"]["verif"]
    assert llm_verif > 0
    meter.verif_nodes(2)
    assert job["costs"]["verif"] == llm_verif + 2 * srv.CR_PER_NODE_VERIF
    assert srv._credits_llm("modele-inconnu", 0, 1000) == max(
        srv.CR_PER_1K_OUT.values()
    )


def test_nmcp_gate_mapping():
    """S1.4 : conversion n8n-mcp -> défauts Fluxo. Observation stricte : erreurs en sev
    « moyen » (jamais bloquant), warnings ignorés, illisible/None -> None (rien d'ajouté)."""
    from nmcp_gate import defects_from

    res = json.dumps({
        "valid": False,
        "errors": [{"node": "IF X", "message": "Operation 'larger' is not valid"},
                   {"node": "Slack", "message": "Required property cannot be empty"}],
        "warnings": [{"node": "Y", "message": "executeOnce is enabled"}]})
    d = defects_from(res)
    assert len(d) == 2
    assert all(x["sev"] == "moyen" and x["cls"] == "nmcp" for x in d)
    assert "larger" in d[0]["msg"]

    assert defects_from(json.dumps({"valid": True, "errors": []})) == []
    assert defects_from(None) is None
    assert defects_from("pas du json") is None


def test_runtime_substance_defects():
    """S1.3 PBT-lite : le livrable RÉELLEMENT produit au banc est contrôlé — placeholder
    arrivé par le flux ou valeurs toutes vides = défaut ; contenu réel = silence."""
    from prod_lint import runtime_substance_defects as rsd

    wf = {"nodes": [
        _n("Envoyer", "n8n-nodes-base.gmail", {}),
        _n("Analyser", "n8n-nodes-base.code", {}),
        _n("Poster", "n8n-nodes-base.slack", {})]}

    # placeholder dans le contenu livré -> défaut
    rep = [{"node": "Envoyer", "status": "ok",
            "sample": '{"resume": "Valeur exemple", "sujet": "Rapport"}'}]
    d = rsd(wf, rep)
    assert len(d) == 1 and d[0]["cls"] == "substance" and "valeur exemple" in d[0]["msg"]

    # « undefined » concaténé dans le texte livré -> défaut (cas mesuré)
    rep2 = [{"node": "Poster", "status": "ok",
             "sample": '{"text": "Total: undefined\\nMerci de votre confiance."}'}]
    assert len(rsd(wf, rep2)) == 1

    # livrable aux valeurs toutes vides -> défaut
    rep3 = [{"node": "Envoyer", "status": "ok",
             "sample": '{"resume": "", "detail": {"a": "", "b": null}}'}]
    d3 = rsd(wf, rep3)
    assert len(d3) == 1 and "VIDE" in d3[0]["msg"]

    # contenu réel -> AUCUN défaut (0 FP)
    rep4 = [{"node": "Envoyer", "status": "ok",
             "sample": '{"resume": "3 opportunités chaudes: Acme (12k), Beta (8k)"}'}]
    assert rsd(wf, rep4) == []

    # nœud NON-livraison (code) ou statut non-ok : jamais contrôlé
    rep5 = [{"node": "Analyser", "status": "ok", "sample": '{"x": "Valeur exemple"}'},
            {"node": "Envoyer", "status": "error", "sample": '{"x": "Valeur exemple"}'}]
    assert rsd(wf, rep5) == []

    # Une sortie désactivée uniquement au banc (ressource client à connecter) est
    # un passe-plat ; son item vide ne doit pas devenir un faux défaut de substance.
    wf["nodes"][0]["disabled"] = True
    assert rsd(wf, rep3) == []


def test_missing_output_channel():
    """S1.2 : la demande exige une sortie (« par email », « sur telegram ») absente du
    workflow -> nœud d'envoi ajouté, câblé au producteur terminal, valeurs client
    reprises. Mention SOURCE (« lis mes emails ») -> jamais d'ajout. Idempotent."""
    def base():
        return {"nodes": [
            _n("T", "n8n-nodes-base.scheduleTrigger", {}),
            _n("Météo", "n8n-nodes-base.httpRequest", {"url": "https://api.x/y"}),
            _n("Résumer", "n8n-nodes-base.code", {"jsCode": "return [{json:{resume:'ok'}}];"})],
            "connections": {
                "T": {"main": [[{"node": "Météo", "type": "main", "index": 0}]]},
                "Météo": {"main": [[{"node": "Résumer", "type": "main", "index": 0}]]}}}

    # email exigé + adresse unique dans answers -> gmail ajouté, câblé, sendTo rempli
    wf = base()
    ask = "Chaque matin à 7h30, récupère la météo de Lyon et envoie-moi un résumé par email"
    assert idem_fix.fix_missing_output(wf, ask, "mon adresse: loeis@test.fr") == 1
    out = next(n for n in wf["nodes"] if n["name"] == "Sortie email (exigée)")
    assert out["parameters"]["sendTo"] == "loeis@test.fr"
    assert any(l["node"] == "Sortie email (exigée)"
               for l in wf["connections"]["Résumer"]["main"][0])
    assert idem_fix.fix_missing_output(wf, ask, "loeis@test.fr") == 0   # idempotent

    # rev_dev_02 : « envoyer automatiquement un rappel email » est une sortie
    # client, même sans la formulation plus artificielle « par email ».
    wf_reminder = base()
    assert idem_fix.fix_missing_output(
        wf_reminder,
        "Envoyer automatiquement un rappel email adapté après une réservation",
        "test@example.com",
    ) == 1

    # telegram exigé + chat ID connu (format front) -> telegram ajouté avec chatId
    wf2 = base()
    assert idem_fix.fix_missing_output(
        wf2, "envoie l'alerte sur Telegram",
        "chat ID Telegram à utiliser: 5208904816") == 1
    tg = next(n for n in wf2["nodes"] if n["name"] == "Sortie telegram (exigée)")
    assert tg["parameters"]["chatId"] == "5208904816"

    # « lis mes emails » = SOURCE, pas sortie -> aucun ajout (0 FP)
    wf3 = base()
    assert idem_fix.fix_missing_output(
        wf3, "lis mes emails Gmail et classe-les dans un tableur", "") == 0

    # leçons du scan 171 builds réels (21/07) : les 3 familles de FP restent muettes
    for fp_ask in (
        "déduplication sur l'adresse email, jamais de doublon",          # champ
        "chercher le client dans QuickBooks Online par email",           # critère
    ):
        assert idem_fix.fix_missing_output(base(), fp_ask, "") == 0, fp_ask
    # « réponds sur Slack en allant chercher dans Notion » : slack = VRAIE sortie
    # (ajoutée), notion = SOURCE (jamais ajoutée) — la leçon ag005/ag039
    w_mix = base()
    assert idem_fix.fix_missing_output(
        w_mix, "réponds sur Slack en allant chercher les infos dans Notion", "") == 1
    added = [n["name"] for n in w_mix["nodes"] if n["name"].startswith("Sortie ")]
    assert added == ["Sortie slack (exigée)"], added
    # ...et les vrais positifs du même scan tirent toujours
    for tp_ask, node in (
        ("crée une tâche pour mon équipe dans Notion", "Sortie notion (exigée)"),
        ("rédige un plan d'action sur Notion", "Sortie notion (exigée)"),
    ):
        w = base()
        assert idem_fix.fix_missing_output(w, tp_ask, "") == 1, tp_ask
        assert any(n["name"] == node for n in w["nodes"])

    # canal déjà présent -> aucun ajout
    wf4 = base()
    wf4["nodes"].append(_n("Envoyer", "n8n-nodes-base.gmail",
                           {"sendTo": "x@y.fr", "message": "={{ $json.resume }}"}))
    assert idem_fix.fix_missing_output(wf4, "envoie le résumé par email", "") == 0

    # 0-FP sur squelettes certifiés (avec leur propre ask quand il existe)
    store = HERE / "data" / "skeletons.jsonl"
    if store.exists():
        fired = []
        for line in open(store):
            if not line.strip():
                continue
            obj = json.loads(line)
            skel, s_ask = obj.get("workflow") or {}, obj.get("ask") or ""
            if not s_ask:
                continue
            k = idem_fix.fix_missing_output(copy.deepcopy(skel), s_ask, "")
            if k:
                fired.append(obj.get("id") or s_ask[:40])
        assert not fired, f"ajouts sur squelettes certifiés: {fired[:5]}"


def test_substance_spread_aware():
    """Classe agents3 (S1.1) : le détecteur « Sheet nourri d'ids techniques » ne voyait
    pas le SPREAD (`{...s, spreadsheetId: sid}`) et flaguait notre propre recombine doré
    (3 FP mesurés : ag016/ag018/ag021, tous verts à l'exécution). Spread -> abstention ;
    chaîne d'ids PURE (cas Léo d'origine) -> toujours flaguée."""
    from prod_lint import lint

    def mk(feeder_code):
        return {"nodes": [
            _n("T", "n8n-nodes-base.scheduleTrigger", {}),
            _n("Recombiner", "n8n-nodes-base.code", {"jsCode": feeder_code}),
            _n("Ajouter", "n8n-nodes-base.googleSheets",
               {"operation": "append",
                "documentId": {"__rl": True, "mode": "id",
                               "value": "={{ $('Recombiner').first().json.spreadsheetId }}"},
                "columns": {"mappingMode": "autoMapInputData"}})],
            "connections": {
                "T": {"main": [[{"node": "Recombiner", "type": "main", "index": 0}]]},
                "Recombiner": {"main": [[{"node": "Ajouter", "type": "main", "index": 0}]]}}}

    # spread = la donnée voyage -> PAS de flag substance (le motif doré exact d'ag018)
    wf_ok = mk("let srcs = $('Extraction').all().map(i => i.json);\n"
               "return srcs.map(s => ({ json: { ...s, spreadsheetId: sid, "
               "spreadsheetUrl: surl } }));")
    assert not [d for d in lint(wf_ok) if d.get("cls") == "substance"]

    # chaîne d'ids PURE (aucun spread) -> flag conservé (vrai positif historique)
    wf_bad = mk("return [{ json: { spreadsheetId: sid, spreadsheetUrl: surl } }];")
    assert [d for d in lint(wf_bad) if d.get("cls") == "substance"]

    # même garde côté réparateur : jamais de rebranchement sur un feeder à spread
    wf_fx = mk("return srcs.map(s => ({ json: { ...s, spreadsheetId: sid } }));")
    wf_fx["nodes"].append(_n("Séparer", "n8n-nodes-base.splitOut",
                             {"fieldToSplitOut": "items"}))
    assert idem_fix.fix_append_data_source(wf_fx) == 0


def test_append_data_source():
    wf = {"nodes": [
        _n("Normaliser", "n8n-nodes-base.code",
           {"jsCode": "return [{json:{allNews: [1], count: 1}}];"}),
        _n("Séparer", "n8n-nodes-base.splitOut", {"fieldToSplitOut": "allNews"}),
        _n("Ids", "n8n-nodes-base.code",
           {"jsCode": "return [{json:{spreadsheetId: 'x', spreadsheetUrl: 'y'}}];"}),
        _n("Écrire", "n8n-nodes-base.googleSheets",
           {"operation": "append",
            "documentId": {"__rl": True, "mode": "id",
                           "value": "={{ $('Ids').first().json.spreadsheetId }}"},
            "columns": {"mappingMode": "autoMapInputData"}})],
        "connections": {
            "Normaliser": {"main": [[{"node": "Séparer", "type": "main", "index": 0}]]},
            "Ids": {"main": [[{"node": "Écrire", "type": "main", "index": 0}]]}}}
    assert idem_fix.fix_append_data_source(wf) == 1
    assert any(l["node"] == "Écrire"
               for l in wf["connections"]["Séparer"]["main"][0])
    assert not any(l["node"] == "Écrire"
                   for l in wf["connections"]["Ids"]["main"][0])
    assert idem_fix.fix_append_data_source(wf) == 0


def test_question_calibration_and_free_text():
    """Étape « Préciser » (Léo 23/07) : le COMPLEXE doit déclencher 6-8 questions sans
    rouvrir les doublons, un modèle plus solide sert le complexe, et le champ libre
    « Détails supplémentaires » est honoré par le plan ET le build."""
    import intake

    # 1) calibrage 6-8 injecté SANS supprimer les garde-fous anti-doublon / anti-technique
    q = intake.Q_JSON_PROMPT
    assert "6-8" in q and "NE SOUS-QUESTIONNE PAS" in q
    assert "UNE SEULE QUESTION PAR DESTINATION" in q          # doublon 21/07 préservé
    assert "d'authentification" in q                          # garde-fou technique 18/07
    assert "ZÉRO question" in q                               # défaut sûr conservé
    assert "NE SOUS-QUESTIONNE JAMAIS" in intake.Q_PROMPT     # repli texte aligné

    # 2) heuristique de complexité (biais rappel) : simple -> Flash, complexe -> costaud
    simple = "Envoie-moi un email chaque matin avec la météo de Paris."
    assert intake.wants_deep_questions(simple) is False
    # plusieurs outils
    assert intake.wants_deep_questions(
        "Quand un email arrive dans Gmail, préviens-moi sur Slack.") is True
    # plusieurs étapes/verbes
    assert intake.wants_deep_questions(
        "Récupère les articles, filtre les doublons et résume le tout.") is True
    # description longue = complexe d'office
    assert intake.wants_deep_questions("détaille " * 60) is True
    assert intake.wants_deep_questions("") is False
    assert intake.wants_deep_questions(None) is False         # robustesse

    # 3) champ libre « Détails supplémentaires » : source unique honorée côté PLAN
    assert "Détails supplémentaires" in intake.FREE_TEXT_RULE
    assert "Détails supplémentaires" in intake.PLAN_PROMPT
    assert "<<FREE_TEXT_RULE>>" not in intake.PLAN_PROMPT      # token bien substitué
    intake.PLAN_PROMPT.format(ask="x", answers="y")            # se formate toujours

    # 4) côté serveur : le build injecte la même règle et /api/questions route le modèle
    src = (HERE / "site" / "server.py").read_text(encoding="utf-8")
    assert "f\"({FREE_TEXT_RULE})\\n\\n\"" in src              # build honore le champ libre
    assert "wants_deep_questions" in src and "SONNET if wants_deep_questions" in src
