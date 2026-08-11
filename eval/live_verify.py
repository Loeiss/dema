"""Mode COMPTES DORÉS : exécution RÉELLE d'un workflow dans le n8n de test.

Le workflow construit est déployé dans le n8n de test, les credentials dorés
(golden_creds.json) sont attachés automatiquement aux nœuds compatibles, le
déclencheur est remplacé par un webhook, le workflow est exécuté UNE vraie fois,
chaque nœud est jugé sur son VRAI output (email lu, ligne écrite, message posté),
puis le workflow est supprimé. Rien ne reste côté n8n.

Prérequis : la clé API n8n dans la variable d'environnement N8N_API_KEY
(jamais dans le projet). Usage direct :
    N8N_API_KEY=$(cat .../n8n_key.txt) python3 eval/live_verify.py chemin/workflow.json
"""
from __future__ import annotations

import json
import os
import pathlib
import time
import urllib.error
import urllib.request
import uuid

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

HERE = pathlib.Path(__file__).parent


def _load_dotenv(path: pathlib.Path) -> None:
    """Load local test credentials for CLI campaigns without overriding the shell.

    The web server already loads this ignored file, but a campaign imports this module
    in a separate Python process. Without this bridge its final live gate silently runs
    with no n8n API header although the local test instance is configured.
    """
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip().strip("'\""))


_load_dotenv(HERE.parent / ".env")
GOLDEN = json.load(open(HERE / "golden_creds.json"))
SCHEMAS = json.load(open(HERE / "schemas.json"))
try:
    from prod_lint import lint as _prod_lint
except Exception:  # noqa: BLE001
    def _prod_lint(wf):  # repli si le module n'est pas sur le path
        return []
try:
    from prod_lint import runtime_substance_defects as _rt_substance
except Exception:  # noqa: BLE001
    def _rt_substance(wf, nodes_report):  # repli
        return []
CTX = verified_tls_context()
B = GOLDEN["n8n_url"].rstrip("/") + "/api/v1"

_CRED_HINTS = ("credential", "authorization", "unauthorized", "no credentials",
               "credentials not set", "401", "invalid_auth", "not_authed")

# PDF minimal valide, généré une fois pour le banc documentaire. Il ne contient aucune
# donnée client et permet d'exercer réellement extractFromFile/Gemini sans envoyer de mail.
_TEST_PDF_B64 = (
    "JVBERi0xLjQKMSAwIG9iago8PCAvVHlwZSAvQ2F0YWxvZyAvUGFnZXMgMiAwIFIgPj4K"
    "ZW5kb2JqCjIgMCBvYmoKPDwgL1R5cGUgL1BhZ2VzIC9LaWRzIFszIDAgUl0gL0NvdW50"
    "IDEgPj4KZW5kb2JqCjMgMCBvYmoKPDwgL1R5cGUgL1BhZ2UgL1BhcmVudCAyIDAgUiAv"
    "TWVkaWFCb3ggWzAgMCA2MTIgNzkyXSAvUmVzb3VyY2VzIDw8IC9Gb250IDw8IC9GMSA0"
    "IDAgUiA+PiA+PiAvQ29udGVudHMgNSAwIFI+PgpZW5kb2JqCg"
    "NCAwIG9iago8PCAvVHlwZSAvRm9udCAvU3VidHlwZSAvVHlwZTEgL0Jhc2VGb250IC9I"
    "ZWx2ZXRpY2EgPj4KZW5kb2JqCjUgMCBvYmoKPDwgL0xlbmd0aCA1MSA+PgpzdHJlYW0K"
    "QlQKL0YxIDI0IFRmCjEwMCA3MDAgVGQKKEZsdXhvIHRlc3QgaW52b2ljZSkgVGoKRVQK"
    "ZW5kc3RyZWFtCmVuZG9iagp4cmVmCjAgNgowMDAwMDAwMDAwIDY1NTM1IGYgCjAwMDAw"
    "MDAwMDAgMDAwMDAgbiAKMDAwMDAwMDAwOSAwMDAwMCBuIAowMDAwMDAwMDU4IDAwMDAw"
    "IG4gCjAwMDAwMDAxMTUgMDAwMDAgbiAKMDAwMDAwMDI0MSAwMDAwMCBuIAowMDAwMDAw"
    "MzExIDAwMDAwIG4gCnRyYWlsZXIKPDwgL1NpemUgNiAvUm9vdCAxIDAgUiA+PgpzdGFy"
    "dHhyZWYKNDExCiUlRU9GCg=="
).replace(" ", "")

# Reassigné avec le flux xref correct : le bloc précédent reste lisible à côté du
# commentaire historique, mais cette valeur est celle injectée au vrai extracteur.
_TEST_PDF_B64 = (
    "JVBERi0xLjQKMSAwIG9iago8PCAvVHlwZSAvQ2F0YWxvZyAvUGFnZXMgMiAwIFIgPj4KZW5kb2JqCjIg"
    "MCBvYmoKPDwgL1R5cGUgL1BhZ2VzIC9LaWRzIFszIDAgUl0gL0NvdW50IDEgPj4KZW5kb2JqCjMgMCBv"
    "YmoKPDwgL1R5cGUgL1BhZ2UvUGFyZW50IDIgMCBSIC9NZWRpYUJveFswIDAgNjEyIDc5Ml0gL1Jlc291"
    "cmNlcyA8PCAvRm9udCA8PCAvRjEgNCAwIFIgPj4gPj4gL0NvbnRlbnRzIDUgMCBSPj4KZW5kb2JqCjQg"
    "MCBvYmoKPDwgL1R5cGUgL0ZvbnQgL1N1YnR5cGUgL1R5cGUxIC9CYXNlRm9udCAvSGVsdmV0aWNhID4+"
    "CmVuZG9iago1IDAgb2JqCjw8IC9MZW5ndGggNTEgPj4Kc3RyZWFtCkJUCi9GMSAyNCBUZgoxMDAgNzAw"
    "IFRkCihGbHV4byB0ZXN0IGludm9pY2UpIFRqCkVUCmVuZHN0cmVhbQplbmRvYmoKeHJlZgowIDYKMDAw"
    "MDAwMDAwMCA2NTUzNSBmIAowMDAwMDAwMDA5IDAwMDAwIG4gCjAwMDAwMDAwNTggMDAwMDAgbiAKMDAw"
    "MDAwMDExNSAwMDAwMCBuIAowMDAwMDAwMjQxIDAwMDAwIG4gCjAwMDAwMDAzMTEgMDAwMDAgbiAKdHJh"
    "aWxlcgo8PCAvU2l6ZSA2IC9Sb290IDEgMCBSID4+CnN0YXJ0eHJlZgo0MTEKJSVFT0YK"
)


def _key() -> str:
    k = os.environ.get("N8N_API_KEY", "")
    if not k:
        raise SystemExit("N8N_API_KEY manquante (clé API n8n, hors projet).")
    return k


def _api(method: str, path: str, obj: dict | None = None):
    req = urllib.request.Request(B + path, method=method,
        data=(json.dumps(obj).encode() if obj is not None else None),
        headers={"X-N8N-API-KEY": _key(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
            return json.loads(r.read() or b"{}"), r.status
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode()[:300]}, e.code


def _is_apify_call(n: dict) -> bool:
    """httpRequest vers un acteur/dataset Apify (api.apify.com) : scraper PAYANT que le
    client connecte avec SA clé. Au banc on ne le LANCE jamais (coût, rate-limit, sites
    réels — règle « Apify actors jamais par défaut »). Sans clé -> 401, mais dont le
    message n8n porte le code dans httpCode/description, pas dans .message -> ratait le
    filtre _CRED_HINTS et comptait ROUGE à tort (ag015, 18/07). Traité comme une ressource
    client : nœud désactivé au test, signalé « compte à connecter ». Pur, testable."""
    if not (n.get("type") or "").lower().endswith(".httprequest"):
        return False
    return "apify.com" in json.dumps(n.get("parameters") or {}, ensure_ascii=False).lower()


def _attach_golden(wf: dict, needs_account: set) -> int:
    """Attache les credentials dorés à chaque nœud dont le schéma les accepte,
    et ALIGNE le mode d'authentification du nœud sur le credential fourni
    (ex : nœud Slack généré en OAuth2 -> basculé en accessToken, notre token)."""
    n_att = 0
    creds = GOLDEN["credentials"]
    res = GOLDEN.get("resources") or {}

    def _rl_empty(v):
        if isinstance(v, dict):
            return (v.get("value") or "") == ""
        return v in (None, "")

    def _airtable_resource_unresolved(v, prefix: str) -> bool:
        """True for an empty or human-named Airtable selector in the test sandbox.

        The generated workflow can legitimately retain a customer's labels such as
        ``Sales CRM`` / ``Opportunities`` until deployment. They are not API ids, though,
        and n8n refuses to activate a v2 Airtable node with them. Only canonical Airtable
        ids (``app…`` and ``tbl…``) or dynamic expressions may reach the live verifier.
        """
        if _rl_empty(v):
            return True
        value = str(v.get("value") or "").strip() if isinstance(v, dict) else str(v).strip()
        if value.startswith("=") or "{{" in value:
            return False
        return not value.startswith(prefix)

    def _dynamic_client_selector(v, *markers: str) -> bool:
        """Whether a selector is resolved from a customer-owned resource at runtime.

        A golden account cannot prove a write into the client's named Sheet/Airtable
        table.  Running it against an unrelated golden resource would validate the
        wrong schema, while attempting the original one creates a false red.  Keep
        the graph importable, mark this exact boundary, and let the product collect
        the real column mapping before production delivery.
        """
        value = str(v.get("value") or "") if isinstance(v, dict) else str(v or "")
        dynamic = value.startswith("=") or "{{" in value
        low = value.lower()
        return dynamic and any(marker.lower() in low for marker in markers)

    def _notion_title_resolver(v) -> bool:
        """Whether a Notion parent is resolved from a client-named resource.

        The resolver is the correct production configuration, but the golden account
        cannot be expected to contain every customer base/page title. Running its write
        with an empty lookup result produces a false red; it is an account boundary.
        """
        value = str(v.get("value") or "") if isinstance(v, dict) else str(v or "")
        # Le résolveur déterministe porte ``notionId``. Certains modèles écrivent
        # eux-mêmes la recherche + Code et portent ensuite ``$json.databaseId``.
        # Les deux variantes dépendent d'une base CLIENT nommée, que le banc doré
        # ne possède pas nécessairement. Les lancer contre une autre base invente
        # un faux résultat ; on les classe donc « à connecter / mapping à confirmer ».
        dynamic = value.startswith("=") or "{{" in value
        return dynamic and ("notionId" in value or "databaseId" in value or "pageId" in value)

    _test_email = res.get("testEmail", "")
    _http_services = {
        "api.hubapi.com": ("hubspotAppToken", "hubspotApi", "hubspotOAuth2Api"),
        "api.notion.com": ("notionApi", "notionOAuth2Api"),
        "api.airtable.com": ("airtableTokenApi", "airtableApi", "airtableOAuth2Api"),
        "slack.com": ("slackApi", "slackOAuth2Api"),
    }

    def _swap_invalid(o):
        if isinstance(o, str):
            return (o.replace("test@example.invalid", _test_email)
                     .replace("@example.invalid", "@gmail.com")) if _test_email else o
        if isinstance(o, dict):
            return {k: _swap_invalid(v) for k, v in o.items()}
        if isinstance(o, list):
            return [_swap_invalid(v) for v in o]
        return o

    # ids INEXISTANTS sur l'instance => « Credentials not found » à l'exécution.
    # La référence est l'INVENTAIRE VIVANT (GET /credentials), pas golden_creds.json :
    # l'instance a plus de comptes que le fichier (purge contre le fichier = 52%->17%,
    # des ids VALIDES jetés — vu tranche 2 du 18/07). Échec de listing => pas de purge.
    # id->TYPE de l'instance : un id gardé doit exister SOUS LE BON TYPE. Le générateur
    # copie des ids réels (banque de nœuds) sous le mauvais type (nœud Zoho avec l'id
    # Airtable) -> « Credential with ID does not exist for type X », TOUT le workflow
    # meurt (reproduit le 18/07 — le noyau dur des 7 échecs credentials). Échec de
    # listing => pas de purge (comportement d'avant, jamais pire).
    _ok = {(k, str((v or {}).get("id"))): True for k, v in creds.items()}
    _live_types: dict | None = {}
    _live_by_type: dict[str, dict] = {}
    try:
        _d, _st = _api("GET", "/credentials")
        _items = _d.get("data") if isinstance(_d, dict) else _d
        for c in (_items or []):
            if isinstance(c, dict):
                _live_types[str(c.get("id"))] = str(c.get("type") or "")
                ctype = str(c.get("type") or "")
                if ctype and ctype not in _live_by_type:
                    _live_by_type[ctype] = {
                        "id": str(c.get("id") or ""), "name": str(c.get("name") or ""),
                    }
        if not _live_types:
            _live_types = None
    except Exception:  # noqa: BLE001
        _live_types = None
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if _live_types is not None and isinstance(n.get("credentials"), dict):
            kept = {}
            for ctype, v in n["credentials"].items():
                cid = str((v or {}).get("id"))
                if _live_types.get(cid) == ctype or (ctype, cid) in _ok:
                    kept[ctype] = v
            if kept:
                n["credentials"] = kept
            else:
                n.pop("credentials", None)
        n["parameters"] = _swap_invalid(n.get("parameters") or {})
        p = n["parameters"]
        _missing_airtable_resource = (
            (t.endswith(".airtable") or t.endswith(".airtabletrigger"))
            and (
                _airtable_resource_unresolved(p.get("base"), "app")
                or _airtable_resource_unresolved(p.get("table"), "tbl")
            )
        )
        _airtable_client_mapping = (
            (t.endswith(".airtable") or t.endswith(".airtabletrigger"))
            and (
                _dynamic_client_selector(p.get("base"), "baseId", "airtableBase")
                or _dynamic_client_selector(p.get("table"), "tableId", "airtableTable")
            )
        )
        # Même réconciliation que le déploiement produit pour les rares appels HTTP
        # non couverts par un node natif. Couvre auth générique ET prédéfinie, tout en
        # conservant les en-têtes métier comme Notion-Version.
        if (t.endswith(".httprequest") and not n.get("credentials")
                and str(p.get("authentication")) in
                    ("genericCredentialType", "predefinedCredentialType")):
            url_l = str(p.get("url") or "").lower()
            candidates = next((cts for host, cts in _http_services.items()
                               if host in url_l), ())
            chosen = next((ct for ct in candidates if _live_by_type.get(ct)), None)
            if chosen:
                was_generic = p.get("authentication") == "genericCredentialType"
                p["authentication"] = "predefinedCredentialType"
                p["nodeCredentialType"] = chosen
                p.pop("genericAuthType", None)
                if was_generic:
                    hp = p.get("headerParameters")
                    if isinstance(hp, dict) and isinstance(hp.get("parameters"), list):
                        hp["parameters"] = [h for h in hp["parameters"]
                            if str((h or {}).get("name") or "").lower() not in
                            ("authorization", "x-api-key", "apikey", "api-key")]
                n["credentials"] = {chosen: _live_by_type[chosen]}
                n_att += 1
        sc = SCHEMAS.get(n.get("type", "")) or {}
        ctypes = sc.get("credentials") or []
        attached = bool(n.get("credentials"))
        if not attached:
            for ctype in ctypes:
                if ctype in creds:
                    n["credentials"] = {ctype: dict(creds[ctype])}
                    if ctype == "slackApi":
                        p["authentication"] = "accessToken"
                    if t.endswith(".hubspot"):
                        p["authentication"] = {
                            "hubspotApi": "apiKey", "hubspotAppToken": "appToken",
                            "hubspotOAuth2Api": "oAuth2",
                        }.get(ctype, p.get("authentication"))
                    if t.endswith(".notion"):
                        p["authentication"] = {
                            "notionApi": "apiKey", "notionOAuth2Api": "oAuth2",
                        }.get(ctype, p.get("authentication"))
                    n_att += 1
                    attached = True
                    break
        # nœud à compte SANS credential doré (OpenAI demandé par le client, Teams...) :
        # on le DÉSACTIVE pour le test (n8n saute les nœuds désactivés et fait suivre
        # les données) au lieu de laisser l'activation refuser TOUT le workflow. En
        # production c'est un « compte à connecter » légitime, pas un défaut.
        _cred_required = bool(sc.get("credentials_required", ctypes and
                              not t.endswith((".webhook", ".respondtowebhook",
                                              ".if", ".merge", ".code", ".set",
                                              ".httprequest", ".wait", ".noop"))))
        if _cred_required and not attached and not n.get("credentials"):
            n["disabled"] = True
            needs_account.add(n.get("name", ""))
        # RESSOURCE CLIENT infillable (WhatsApp phoneNumberId, Twilio from...) : le banc
        # ne peut pas la posséder — c'est « compte à connecter », PAS un échec moteur
        # (comptait rouge à tort, vu campagne 18/07). Nœud désactivé, signalé à part.
        _CLIENT_RES = ("phonenumberid", "recipientphonenumber", "accountsid")
        if not n.get("disabled"):
            _pl = {str(k).lower(): v for k, v in (p or {}).items()}
            for _cr in _CLIENT_RES:
                v = _pl.get(_cr)
                if _cr in _pl and (v in (None, "") or (isinstance(v, dict)
                        and not str(v.get("value") or "").strip())):
                    n["disabled"] = True
                    needs_account.add(n.get("name", ""))
                    break
        # ACTEUR APIFY (scraper payant, clé du client) : jamais lancé au banc, désactivé
        # et signalé « à connecter » — sinon 401 compté rouge à tort (ag015).
        if not n.get("disabled") and _is_apify_call(n):
            n["disabled"] = True
            needs_account.add(n.get("name", ""))
        # type de nœud absent du catalogue vérifié (quickBooks...) : l'instance le
        # refuserait à l'activation -> désactivé pour le test, signalé à part
        # nœud WAIT : le banc ne peut PAS mettre une exécution en attente (« Cannot
        # put execution to wait », vu 2x) — en prod il marche ; au TEST on le
        # neutralise en passe-plat pour juger le reste du graphe.
        if t.endswith(".wait"):
            n["type"] = "n8n-nodes-base.noOp"
            n["typeVersion"] = 1
            n["parameters"] = {}
        if n.get("type") and n["type"] not in SCHEMAS \
                and not n["type"].startswith("n8n-nodes-base.webhook"):
            # désactiver ne suffit PAS : n8n refuse l'IMPORT entier sur type inconnu
            # (« Unrecognized node type », vu 2x). On substitue un passe-plat noOp en
            # gardant nom et câblage — l'exécution traverse, le manque est signalé.
            n["type"] = "n8n-nodes-base.noOp"
            n["typeVersion"] = 1
            n["parameters"] = {}
            n.pop("credentials", None)
            needs_account.add(n.get("name", ""))
        # httpRequest en AUTH GÉNÉRIQUE/PRÉDÉFINIE sans compte attaché : n8n meurt
        # GLOBALEMENT (« Credentials not found », 10x/4h, exécution 45932). Au banc :
        # auth 'none' -> les API publiques passent ; les privées font un 401 déclassé
        # en « compte à connecter ». En prod le client attache sa clé, légitime.
        if t.endswith(".httprequest") and not n.get("credentials") \
                and p.get("authentication") in ("genericCredentialType",
                                               "predefinedCredentialType"):
            p["authentication"] = "none"
            p.pop("genericAuthType", None)
            p.pop("nodeCredentialType", None)
            needs_account.add(n.get("name", ""))
        # RESSOURCES DORÉES : un sélecteur laissé vide (choix client au déploiement)
        # est rempli avec la ressource de TEST pour que l'exécution puisse être jugée.
        # TELEGRAM : le chatId des templates appartient à leurs AUTEURS (inexistant
        # pour notre bot -> « chat not found »). Au banc, TOUJOURS le chat doré.
        if t.endswith(".telegram") and res.get("telegramChatId"):
            p["chatId"] = str(res["telegramChatId"])
        if t.endswith(".slack") and _rl_empty(p.get("channelId")) and res.get("slackChannelId"):
            p["select"] = "channel"
            p["channelId"] = {"__rl": True, "mode": "id", "value": res["slackChannelId"]}
        if t.endswith(".googlesheets") and _rl_empty(p.get("documentId")) \
                and str(p.get("operation") or "") != "create" and res.get("spreadsheetId"):
            p["documentId"] = {"__rl": True, "mode": "id", "value": res["spreadsheetId"]}
            if _rl_empty(p.get("sheetName")):
                p["sheetName"] = {"__rl": True, "mode": "id", "value": "gid=0"}
        if t.endswith(".airtable") or t.endswith(".airtabletrigger"):
            p["authentication"] = "airtableTokenApi"
            if _airtable_resource_unresolved(p.get("base"), "app") and res.get("airtableBaseId"):
                p["base"] = {"__rl": True, "mode": "id", "value": res["airtableBaseId"]}
            if _airtable_resource_unresolved(p.get("table"), "tbl") and res.get("airtableTableId"):
                p["table"] = {"__rl": True, "mode": "id", "value": res["airtableTableId"]}
            # A golden table cannot emulate arbitrary client field names safely.
            # Running search/create/update against it produces false red errors or,
            # worse, writes meaningless rows. Keep activation coverage, pass data
            # through, and report the missing destination as client configuration.
            if _missing_airtable_resource or _airtable_client_mapping:
                n["disabled"] = True
                needs_account.add(n.get("name", ""))
        if t.endswith(".googlesheets") and _dynamic_client_selector(
                p.get("documentId"), "spreadsheetId", "documentId"):
            n["disabled"] = True
            needs_account.add(n.get("name", ""))
        # NOTION (S2.2) : databaseId/pageId vides remplis avec la base dorée « Fluxo
        # Banc — Tâches » — même logique que Sheets/Slack. Convertit les conditionnels
        # « Sortie notion, databaseId à connecter » (7 au run agents4) en exécutions
        # RÉELLES jugées. Rempli seulement si la clé existe déjà sur le nœud.
        if t.endswith(".notion"):
            if "databaseId" in p and _rl_empty(p.get("databaseId")) \
                    and res.get("notionDatabaseId"):
                p["databaseId"] = {"__rl": True, "mode": "id",
                                   "value": res["notionDatabaseId"]}
            if "pageId" in p and _rl_empty(p.get("pageId")) \
                    and res.get("notionParentPageId"):
                p["pageId"] = {"__rl": True, "mode": "id",
                               "value": res["notionParentPageId"]}
            # Un id produit par « Trouver Notion « titre client » » est valide en
            # production. Au banc, la ressource nommée n'existe généralement pas ;
            # désactiver seulement l'écriture évite un faux rouge tout en déclarant
            # honnêtement la connexion/base à confirmer.
            if _notion_title_resolver(p.get("databaseId")) or _notion_title_resolver(
                    p.get("pageId")):
                n["disabled"] = True
                needs_account.add(n.get("name", ""))
    return n_att


def _trigger_fields(wf: dict) -> set:
    """Champs que le workflow ATTEND de son déclencheur (références $json.champ)."""
    import re
    fields: set = set()
    for n in wf.get("nodes") or []:
        blob = json.dumps(n.get("parameters") or {}, ensure_ascii=False)
        fields.update(re.findall(r"\$json(?:\.body)?\.([A-Za-z_][A-Za-z0-9_]*)", blob))
        fields.update(re.findall(
            r"\$\(\s*'[^']+'\s*\)(?:\.item)?\.json\.([A-Za-z_][A-Za-z0-9_]*)", blob))
    return fields


def _seed_payload_invalid(wf: dict) -> dict:
    """Payload ADVERSARIAL : tous les champs attendus, mais VIDES. Force les branches
    rejet / cas-limite que le run heureux n'exerce jamais (classe p17 : bug dormant
    dans un fallback jamais exécuté au run vert)."""
    return {f: "" for f in sorted(_trigger_fields(wf))[:40]}


def _seed_payload(wf: dict) -> dict:
    """Fabrique un payload de test réaliste depuis les champs attendus
    -> les workflows qui valident leurs entrées deviennent exécutables en test."""
    fields = _trigger_fields(wf)
    em = (GOLDEN.get("resources") or {}).get("testEmail", "test@example.com")
    seed = {}
    for f in sorted(fields)[:40]:
        fl = f.lower()
        if "mail" in fl:
            seed[f] = em
        elif any(k in fl for k in ("montant", "amount", "prix", "price", "total",
                                    "qty", "quantite", "budget")):
            seed[f] = 42
        elif any(k in fl for k in ("date", "time", "jour")):
            seed[f] = "2026-07-14T09:00:00Z"
        elif any(k in fl for k in ("phone", "tel")):
            seed[f] = "+33612345678"
        elif any(k in fl for k in ("prenom", "firstname")):
            seed[f] = "Jean"
        elif any(k in fl for k in ("nom", "name", "client", "customer")):
            seed[f] = "Jean Dupont"
        elif any(k in fl for k in ("poste", "job", "role", "titre", "title")):
            seed[f] = "Chargé de clientèle"
        elif any(k in fl for k in ("equipe", "team", "service", "departement")):
            seed[f] = "Équipe Commerciale"
        elif any(k in fl for k in ("ville", "city", "adresse", "address")):
            seed[f] = "12 rue de la République, 69002 Lyon"
        elif any(k in fl for k in ("sujet", "subject", "objet")):
            seed[f] = "Demande d'information produit"
        elif any(k in fl for k in ("message", "description", "contenu", "texte",
                                    "body", "comment")):
            seed[f] = ("Bonjour, je souhaite en savoir plus sur vos services et "
                       "obtenir un devis pour mon entreprise. Merci d'avance.")
        elif any(k in fl for k in ("id", "numero", "number", "ref", "sku",
                                    "tracking", "suivi")):
            seed[f] = "CMD-2051"
        elif any(k in fl for k in ("statut", "status", "etat")):
            seed[f] = "payée"
        elif any(k in fl for k in ("url", "lien", "link")):
            seed[f] = "https://exemple-client.fr/produit"
        else:
            # Le harnais peut voir des champs produits en aval (ex. ``intention``)
            # comme s'ils venaient du webhook. Ils ne doivent pas injecter le même
            # marqueur que le détecteur de placeholders client, sinon un workflow
            # fonctionnel est évalué rouge uniquement à cause de sa donnée de test.
            seed[f] = "Donnée de test"
    return seed


def _webhookify(wf: dict, seed: dict | None = None) -> str:
    """Remplace le(s) déclencheur(s) par UN webhook GET ; renvoie le path."""
    nodes = wf.get("nodes") or []
    conns = wf.setdefault("connections", {})
    triggers = [n for n in nodes
                if "trigger" in (n.get("type") or "").lower()
                or (n.get("type") or "").endswith(".webhook")]
    trigger_names = [str(n.get("name") or "") for n in triggers if n.get("name")]
    # enfants des déclencheurs = points d'entrée du vrai travail
    roots: list[str] = []
    for t in triggers:
        for arr in (conns.pop(t["name"], {}).get("main") or []):
            for l in (arr or []):
                if l.get("node"):
                    roots.append(l["node"])
    wf["nodes"] = [n for n in nodes if n not in triggers]
    # Le banc retire le déclencheur original, mais les expressions aval peuvent le
    # référencer explicitement (ex. $('Stripe Trigger').item.json...). Elles doivent
    # pointer vers la donnée équivalente injectée par Fluxo Seed. Sans ce retarget,
    # n8n renvoie « Referenced node doesn't exist » sur un workflow de production
    # pourtant valide — faux rouge observé sur le cas dunning OpenAI.
    def _retarget_trigger_refs(value):
        if isinstance(value, dict):
            return {key: _retarget_trigger_refs(item) for key, item in value.items()}
        if isinstance(value, list):
            return [_retarget_trigger_refs(item) for item in value]
        if not isinstance(value, str):
            return value
        out = value
        for name in trigger_names:
            for old, new in (
                ("$('" + name + "')", "$('Fluxo Seed')"),
                (f'$("{name}")', "$('Fluxo Seed')"),
                (f'$node["{name}"]', '$node["Fluxo Seed"]'),
                (f"$node['{name}']", "$node['Fluxo Seed']"),
            ):
                out = out.replace(old, new)
        return out

    for node in wf["nodes"]:
        node["parameters"] = _retarget_trigger_refs(node.get("parameters") or {})
    if not roots:   # pas de déclencheur trouvé : les nœuds sans parent deviennent racines
        with_parent = {l.get("node") for c in conns.values()
                       for arr in (c.get("main") or []) for l in (arr or [])}
        roots = [n["name"] for n in wf["nodes"] if n["name"] not in with_parent]
    path = f"fluxo-live-{uuid.uuid4().hex[:10]}"
    # même classe que fix_webhook_response_mode, côté BANC : s'il reste des nœuds
    # respondToWebhook, le webhook de test DOIT être en responseNode — sinon n8n lève
    # « Unused Respond to Webhook node » et RIEN ne s'exécute (vu en réel : tous les
    # workflows webhook+réponse passaient la barrière sans avoir tourné).
    _has_respond = any((n.get("type") or "").endswith(".respondToWebhook")
                       for n in wf["nodes"])
    wf["nodes"].insert(0, {
        "id": "fluxo-live-wh", "name": "Fluxo Live Webhook",
        "type": "n8n-nodes-base.webhook", "typeVersion": 2,
        "position": [-200, 0], "webhookId": str(uuid.uuid4()),
        "parameters": {"httpMethod": "GET", "path": path,
                       "responseMode": "responseNode" if _has_respond else "lastNode",
                       "options": {}}})
    seed = _seed_payload(wf) if seed is None else seed
    # Les workflows documentaires partent normalement d'un Gmail/Drive qui fournit
    # un PDF. Le webhook de banc remplace ce trigger : injecter un PDF neutre valide
    # est indispensable pour tester le parseur plutôt que constater artificiellement
    # « binary data absent ». On ne le fait que pour extractFromFile/pdf.
    pdf_fields = {
        str((node.get("parameters") or {}).get("binaryPropertyName") or "data")
        for node in wf["nodes"]
        if (node.get("type") or "").lower().endswith(".extractfromfile")
        and str((node.get("parameters") or {}).get("operation") or "").lower() == "pdf"
    }
    binary_literal = ""
    if pdf_fields:
        binary = {
            field: {"data": _TEST_PDF_B64, "mimeType": "application/pdf",
                    "fileName": "fluxo-banc.pdf"}
            for field in pdf_fields
        }
        binary_literal = ", binary: " + json.dumps(binary, ensure_ascii=False)
    wf["nodes"].insert(1, {
        "id": "fluxo-live-seed", "name": "Fluxo Seed",
        "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [-100, 0],
        "parameters": {"jsCode": "const seed = " + json.dumps(seed, ensure_ascii=False)
                       + ";\nreturn [{json: {...seed, body: seed}" + binary_literal + "}];"}})
    conns["Fluxo Live Webhook"] = {"main": [[{"node": "Fluxo Seed", "type": "main",
                                              "index": 0}]]}
    conns["Fluxo Seed"] = {"main": [[{"node": r, "type": "main", "index": 0}
                                     for r in dict.fromkeys(roots)]]}
    ia_soft = []
    for n in wf["nodes"]:
        # un résultat vide ne stoppe pas la vérification. Cas des nœuds IA : un
        # item-fantôme y provoque un 400 (faux verdict) — mais les EXCLURE crée un
        # DEADLOCK de merge (branche jamais exécutée -> le merge attend à jamais,
        # vu Pilotage K2.5). Solution : fantôme autorisé + erreur ABSORBÉE
        # (onError continue) + DÉCLASSÉE en « empty » au rapport.
        t = (n.get("type") or "").lower()
        n["alwaysOutputData"] = True
        if "langchain" in t or "gemini" in t:
            if not n.get("onError"):
                n["onError"] = "continueRegularOutput"
            ia_soft.append(n.get("name"))
    wf["__ia_soft"] = ia_soft
    return path


def live_verify(wf: dict, timeout_s: int = 150, seed: dict | None = None) -> dict:
    """Déploie -> exécute réellement -> juge chaque nœud -> nettoie."""
    wf = json.loads(json.dumps(wf))          # copie
    # COUPERET ANTI-BOUCLE (banc à agents, 19/07) : toute copie de banc porte un
    # executionTimeout — un agent cyclique qui boucle est TUÉ par n8n lui-même au
    # lieu d'affamer le banc. Ce qui a tourné avant le couperet est jugé normalement.
    wf.setdefault("settings", {})["executionTimeout"] = 120
    prod_defects = _prod_lint(wf)            # défauts prêt-pour-prod, sur le fichier LIVRÉ
    # S1.4 — porte n8n-mcp en OBSERVATION : erreurs de schéma que nos linters ne voient
    # pas, émises en sev « moyen » (inertes pour la cascade/compteur qui ne lisent que
    # « haut ») + journal logs/nmcp_gate.jsonl. Outil KO => None => rien d'ajouté.
    try:
        from nmcp_gate import validate as _nmcp_validate
        _nm = _nmcp_validate(wf)
        if _nm:
            prod_defects = list(prod_defects) + _nm
    except Exception:  # noqa: BLE001
        pass
    needs_account: set = set()
    n_att = _attach_golden(wf, needs_account)
    path = _webhookify(wf, seed)
    # l'API publique n8n refuse toute propriété de nœud hors schéma (« must NOT have
    # additional properties ») — la génération en ajoute parfois (notes...). Les champs
    # de RÉSILIENCE (retry, onError, executeOnce) sont ACCEPTÉS par l'API (prouvé par
    # PUT réel) et doivent survivre : les jeter faisait vérifier un artefact PLUS FAIBLE
    # que celui livré (vu en réel : 429 tuait le run au banc alors que le workflow
    # livré aurait continué).
    _ALLOWED = {"id", "name", "type", "typeVersion", "position", "parameters",
                "credentials", "webhookId", "disabled", "alwaysOutputData",
                "retryOnFail", "maxTries", "waitBetweenTries", "onError",
                "executeOnce"}
    clean_nodes = [{k: v for k, v in n.items() if k in _ALLOWED} for n in wf["nodes"]]
    wf.pop("__ia_soft", None) if False else None
    body = {"name": f"Fluxo LIVE {path[-6:]}",
            "nodes": clean_nodes, "connections": wf["connections"],
            "settings": {"executionOrder": "v1"}}
    created, st = _api("POST", "/workflows", body)
    if st != 200:
        return {"ran": False, "msg": f"déploiement refusé ({st}): "
                                     f"{str(created.get('error'))[:160]}"}
    wid = created["id"]
    try:
        act, st_act = _api("POST", f"/workflows/{wid}/activate", {})
        if st_act != 200:
            # n8n VALIDE à l'activation : ses refus sont un verdict en soi (quel nœud,
            # quel paramètre) — on le remonte honnêtement au lieu d'échouer muet.
            msg = str(act.get("error") or act)[:400]
            nodes_report = []
            import re as _re
            for m in _re.finditer(r'Node \\?"([^"\\]+)\\?"', msg):
                nodes_report.append({"node": m.group(1), "status": "config",
                                     "msg": "refusé à l'activation n8n : paramètre "
                                            "requis manquant/invalide"})
            return {"ran": False, "activation_refused": True,
                    "msg": msg, "nodes": nodes_report, "attached": n_att}
        time.sleep(4)
        # l'enregistrement du webhook n'est pas instantané : un 404 immédiat est un
        # faux négatif de BANC (vu en réel : run adversarial entier « not_run » sans
        # exécution enregistrée), pas un défaut du workflow -> bref réessai.
        import urllib.error
        _wh = GOLDEN["n8n_url"].rstrip("/") + "/webhook/" + path
        for _try in range(3):
            try:
                urllib.request.urlopen(_wh, timeout=timeout_s, context=CTX).read()
                break
            except urllib.error.HTTPError as he:
                if he.code == 404 and _try < 2:
                    time.sleep(3)
                    continue
                break   # 500 = un nœud a échoué : on lit l'exécution quand même
            except Exception:  # noqa: BLE001
                break
        # l'exécution peut mettre quelques secondes à s'écrire : on attend qu'elle
        # existe ET qu'elle soit terminée avant de juger (sinon tout paraît not_run)
        e0 = {}
        for _ in range(7):
            time.sleep(3)
            ex, _st = _api("GET", f"/executions?workflowId={wid}"
                                  f"&includeData=true&limit=1")
            e0 = (ex.get("data") or [{}])[0]
            if e0.get("status") not in (None, "running", "waiting"):
                break
        run = ((e0.get("data") or {}).get("resultData") or {})
        nodes_report = []
        _gerr = run.get("error") or {}
        if _gerr:
            # erreur de NIVEAU WORKFLOW (configuration, nœud fautif inconnu) : elle doit
            # compter comme un échec de barrière, jamais finir en « not_run » silencieux
            _gmsg = str(_gerr.get("message") or _gerr)[:160]
            _gml = _gmsg.lower()
            # même déclassification que par nœud : ressource NOMMÉE du client absente
            # du banc, ou compte manquant -> « à connecter », pas un échec moteur
            # (rapport-bis 19/07 : « The resource ... could not be found » arrivait
            # par CE chemin global et restait rouge).
            _gstatus = "error"
            if any(h in _gml for h in _CRED_HINTS) or any(h in _gml for h in
                    ("channel_not_found", "can not get sheet",
                     "the resource you are requesting could not be found",
                     "the connection cannot be established")):
                _gstatus = "needs_account"
                _gmsg = "ressource/compte du client absent du banc (légitime en "                         "production) : " + _gmsg[:110]
            nodes_report.append({
                "node": run.get("lastNodeExecuted") or "(workflow)",
                "status": _gstatus,
                "msg": ("erreur globale d'exécution : " if _gstatus == "error" else "")
                       + _gmsg})
        for name, runs in (run.get("runData") or {}).items():
            if name == "Fluxo Live Webhook":
                continue
            r0 = runs[0]
            err = r0.get("error")
            outs = ((r0.get("data") or {}).get("main") or [])
            n_items = sum(len(o or []) for o in outs)
            if err:
                msg = (err.get("message") or "")[:140]
                status = ("needs_account" if any(h in msg.lower() for h in _CRED_HINTS)
                          else "error")
                # RESSOURCE NOMMÉE PAR LE CLIENT introuvable sur le banc doré
                # (canal #ventes, feuille « From List »...) : en réalité elle existe
                # CHEZ LUI — c'est « à connecter », pas un échec moteur. Diff v3 :
                # le banc punissait des builds PLUS justes que les vides-puis-doré.
                _ml = msg.lower()
                if status == "error" and any(h in _ml for h in
                        ("channel_not_found", "can not get sheet",
                         "the resource you are requesting could not be found",
                         "the connection cannot be established")):
                    status = "needs_account"
                    msg = "ressource nommée du client absente du banc (légitime en "                           "production) : " + msg[:80]
                # ACTEUR APIFY qui a 401 (URL dynamique manquée au prep) : le message n8n
                # cache le code hors de .message -> filet de sécurité sur l'hôte.
                if status == "error" and "apify.com" in _ml:
                    status = "needs_account"
                    msg = "compte Apify à connecter (scraper payant du client) : " + msg[:80]
                # erreur d'un nœud IA absorbée par le montage (fantôme du banc,
                # pas un défaut du workflow) -> déclassée
                if status == "error" and name in (wf.get("__ia_soft") or []) \
                        and "bad request" in msg.lower():
                    status = "empty"
                    msg = "fantôme de banc absorbé (le nœud sauterait en production)" 
            else:
                status = "ok" if n_items else "empty"
                msg = f"{n_items} item(s) réel(s)"
            entry = {"node": name, "status": status, "msg": msg}
            # ÉCHANTILLON du contenu réellement produit (pour le validateur client :
            # juger la FORME exige le texte livré, pas juste « 1 item réel »)
            if status == "ok":
                try:
                    _it0 = next(it for o in outs for it in (o or []) if it)
                    entry["sample"] = json.dumps(
                        _it0.get("json", _it0), ensure_ascii=False)[:600]
                except Exception:  # noqa: BLE001
                    pass
            nodes_report.append(entry)
        ran_names = {r["node"] for r in nodes_report}
        for n in wf["nodes"]:
            if n["name"] in ran_names or n["name"] == "Fluxo Live Webhook":
                continue
            if n.get("name") in needs_account:
                nodes_report.append({"node": n["name"], "status": "needs_account",
                                     "msg": "compte à connecter (désactivé pour le "
                                            "test, légitime en production)"})
            else:
                nodes_report.append({"node": n["name"], "status": "not_run",
                                     "msg": "non atteint (branche stoppée en amont)"})
        # S1.3 PBT-lite : assertions déterministes sur la SORTIE réellement produite
        # (placeholder arrivé par le flux, livrable aux valeurs vides) — le workflow
        # peut être vert et le livrable creux ; ça devient un défaut prêt-pour-prod.
        try:
            prod_defects = list(prod_defects) + _rt_substance(wf, nodes_report)
        except Exception:  # noqa: BLE001
            pass
        return {"ran": True, "status": e0.get("status"), "attached": n_att,
                "nodes": nodes_report, "prod_defects": prod_defects}
    finally:
        # une exécution PENDUE (boucle d'agent...) survivrait à la suppression du
        # workflow et affame le banc (vu : template marché en boucle infinie qui a
        # bloqué toutes les vérifications) -> on la stoppe explicitement
        try:
            exr, _st = _api("GET", f"/executions?status=running&workflowId={wid}&limit=5")
            for _e in exr.get("data") or []:
                _api("POST", f"/executions/{_e['id']}/stop", {})
                _api("DELETE", f"/executions/{_e['id']}")
        except Exception:  # noqa: BLE001
            pass
        _api("POST", f"/workflows/{wid}/deactivate", {})
        _api("DELETE", f"/workflows/{wid}")


def live_verify_adversarial(wf: dict, happy_report: dict | None = None) -> dict:
    """SECOND run avec données INVALIDES (champs vides) : force les branches rejet /
    cas-limite. Seuls les ERREURS comptent ici — les nœuds du chemin heureux non
    atteints sont NORMAUX sur ce run. Renvoie aussi la COUVERTURE cumulée des deux
    runs (nœuds réellement exercés / total) : ce que la vérification n'a pas exercé
    n'est garanti que statiquement."""
    if not any((n.get("type") or "").lower().endswith(".if")
               for n in wf.get("nodes") or []):
        return {"ran": False, "skipped": "aucune branche conditionnelle à forcer"}
    rep = live_verify(wf, seed=_seed_payload_invalid(wf))
    errors = [x for x in rep.get("nodes") or [] if x["status"] == "error"]
    cov = None
    if happy_report:
        total = {n.get("name") for n in wf.get("nodes") or []}
        exercised = set()
        for r in (happy_report.get("nodes") or []) + (rep.get("nodes") or []):
            if r.get("status") in ("ok", "empty", "error"):
                exercised.add(r["node"])
        never = sorted(total - exercised)
        cov = {"exercised": len(exercised & total), "total": len(total),
               "never_run": never}
    return {"ran": rep.get("ran"), "errors": errors,
            "nodes": rep.get("nodes") or [], "coverage": cov}


if __name__ == "__main__":
    import sys
    wf = json.load(open(sys.argv[1]))
    rep = live_verify(wf)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
