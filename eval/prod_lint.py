"""CONTRÔLEUR DE PRÊT-POUR-LA-PRODUCTION (statique).

Le harnais dynamique (live_verify) répond à une question FAIBLE : « chaque nœud
s'allume-t-il une fois ? ». Il masque structurellement des classes d'échec réelles :
il injecte les comptes manquants, ne lance qu'une fois (donc jamais l'idempotence /
la dédup entre deux runs), force alwaysOutputData (donc jamais les résultats vides),
et compte « a sorti des données » et non « les BONNES données ».

Ce module attrape statiquement (sans exécuter) ce que le dynamique ne peut pas voir.
Sources : pratiques de fiabilité n8n en production (idempotence sur cron, retry/backoff
sur tout appel externe, credentials complets, validation avant déploiement).

Chaque défaut = (severity, classe, nœud, message).
"""
from __future__ import annotations

import json
import re

# Types de nœuds qui EXIGENT un credential quand ils sont utilisés (hors httpRequest,
# dont le credential est légitimement optionnel).
_NEEDS_CRED = (
    ".googlesheets", ".gmail", ".slack", ".notion", ".telegram", ".airtable",
    ".hubspot", ".googledrive", ".googlecalendar", ".googledocs", ".stripe",
    ".quickbooks", ".googlegemini", ".openai",
)
_TRIGGERS_SCHEDULED = (".scheduletrigger", ".cron", ".intervaltrigger")
# Déclencheurs qui NE se répètent PAS (un seul run) : eux seuls sont exempts d'idempotence.
_TRIGGERS_ONESHOT = (".manualtrigger", ".errortrigger", ".executeworkflowtrigger",
                     ".formtrigger")


def _is_recurring(types) -> bool:
    """Un workflow est récurrent dès qu'un déclencheur peut se redéclencher : schedule,
    cron, MAIS AUSSI gmailTrigger, *Trigger de polling, webhook... (tout sauf manuel/erreur).
    Sinon la création d'une ressource de stockage se répète -> bug d'idempotence."""
    for t in types:
        if t.endswith(".cron"):
            return True
        if t.endswith("trigger") and not any(t.endswith(x) for x in _TRIGGERS_ONESHOT):
            return True
    return False


def _is_external_http(n: dict) -> bool:
    t = (n.get("type") or "").lower()
    if not t.endswith(".httprequest"):
        return False
    url = str((n.get("parameters") or {}).get("url") or "")
    return url.startswith("http") or url.startswith("={{") or "://" in url


def _malformed_http_origin(url: object) -> bool:
    """Catch a scheme with no host, e.g. ``https:///admin``.

    This was previously accepted because it begins with ``https`` although n8n cannot
    execute it.  Expressions are kept for the runtime verifier unless they contain the
    same literal impossible prefix.
    """
    value = str(url or "").strip()
    if value.startswith("="):
        value = value[1:].lstrip()
    return bool(re.match(r"^https?://(?:/|$)", value, re.I))


def _native_service_replacement(n: dict) -> str | None:
    """Name the native node required for a covered first-party API operation."""
    if not (n.get("type") or "").lower().endswith(".httprequest"):
        return None
    p = n.get("parameters") or {}
    url = str(p.get("url") or "").lower().lstrip("=")
    method = str(p.get("method") or "GET").upper()
    if "api.hubapi.com/crm/v3/objects/contacts" in url:
        return "HubSpot"
    if "api.notion.com/v1/" not in url:
        return None
    path = url.split("api.notion.com", 1)[-1].split("?", 1)[0]
    # Le node Notion courant ne sait pas créer la base elle-même : HTTP légitime.
    if method == "POST" and path.rstrip("/") == "/v1/databases":
        return None
    if (path == "/v1/search" or re.search(r"/v1/databases/.+/query$", path)
            or path.startswith("/v1/pages") or path.startswith("/v1/blocks")):
        return "Notion"
    return None


def lint(wf: dict) -> list[dict]:
    """Renvoie la liste des défauts prêt-pour-prod d'un workflow n8n."""
    out: list[dict] = []
    nodes = wf.get("nodes") or []
    types = [(n.get("type") or "").lower() for n in nodes]
    # types dont AU MOINS un nœud porte déjà un credential : dans ce workflow, un autre
    # nœud du même type SANS credential est une vraie omission du générateur (ex : deux
    # Gemini, un seul relié). Sur un build pré-déploiement où AUCUN nœud d'un type n'a de
    # compte, c'est normal (les comptes se branchent au déploiement) -> on ne flague pas.
    def _real_cred(c):   # credential réellement branché (id non vide)
        return any((v or {}).get("id") for v in (c or {}).values())
    _typed_with_cred = {n.get("type") for n in nodes if _real_cred(n.get("credentials"))}
    # motif « trouver-ou-créer » présent (un nœud googleDrive de recherche) : dans ce cas
    # une création de Sheet est GARDÉE (create seulement si absent) -> plus un bug d'idempotence.
    def _is_drive_search(n):
        if not (n.get("type") or "").lower().endswith(".googledrive"):
            return False
        p = n.get("parameters") or {}
        # n8n retire 'operation: search' à l'export (défaut de fileFolder) -> on reconnaît
        # aussi le nœud par sa ressource fileFolder ou la présence d'une requête.
        return (str(p.get("operation")) == "search"
                or str(p.get("resource")).lower() == "filefolder"
                or "queryString" in p or "searchMethod" in p)

    def _downstream_requires_contract(name):
        """A generic Gemini parser is only unsafe if its three fields are consumed."""
        needle = "$('" + str(name) + "')"
        for other in nodes:
            blob = json.dumps(other.get("parameters") or {}, ensure_ascii=False)
            if needle in blob and any(
                f".json.{field}" in blob
                for field in ("decision", "reasonSummary", "exceptionFlag")
            ):
                return True
        return False

    _has_find = any(_is_drive_search(n) for n in nodes)
    scheduled = _is_recurring(types)

    # GARDÉ PAR NŒUD : une création est idempotente si un IF la garde DIRECTEMENT (branche
    # « n'existe pas » du motif trouver-ou-créer). Le critère global _has_find était trop
    # grossier : une recherche N'IMPORTE OÙ dans le graphe exemptait TOUTES les créations
    # (vu en réel : un 'Lire = create' non gardé passait car un search de dossier existait
    # ailleurs), et inversement un create correctement gardé par IF était flagué.
    def _if_guarded(name):
        for src, cc in (wf.get("connections") or {}).items():
            for o in (cc.get("main") or []):
                for l in (o or []):
                    if l and l.get("node") == name and _type_of(wf, src).endswith(".if"):
                        return True
        return False

    for n in nodes:
        t = (n.get("type") or "").lower()
        p = n.get("parameters") or {}
        name = n.get("name", "?")

        native = _native_service_replacement(n)
        if native:
            out.append({"sev": "haut", "cls": "native_node", "node": name,
                        "msg": f"appel HTTP brut vers {native} alors que le node "
                               "natif n8n couvre cette opération : utiliser le node "
                               "natif avec son credential"})

        # 1) IDEMPOTENCE : créer une ressource de STOCKAGE dans un workflow récurrent
        # -> recréée vide chaque run, la dédup / mémoire d'état est cassée.
        if (scheduled and t.endswith(".googlesheets")
                and str(p.get("resource")) == "spreadsheet" and not _if_guarded(name)):
            out.append({"sev": "haut", "cls": "idempotence", "node": name,
                        "msg": "crée un NOUVEAU Sheet à chaque exécution du cron "
                               "-> aucune mémoire d'un run à l'autre (dédup cassée)"})
        # Notion/Airtable ``create`` is normally a record/page insertion, not the
        # creation of a new database/base. It is therefore the intended behaviour of
        # an invoice/log workflow and must not be flagged as a false idempotence bug.
        if scheduled and str(p.get("operation")) == "create" and t.endswith(".googledocs"):
            out.append({"sev": "haut", "cls": "idempotence", "node": name,
                        "msg": "crée une ressource à chaque run du cron -> état non persistant"})
        # DOSSIER Drive créé à chaque run (cas Cofrex) : encombre le Drive de dossiers vides.
        if (scheduled and t.endswith(".googledrive")
                and str(p.get("resource")) == "folder"
                and str(p.get("operation") or "create") == "create"
                and not _if_guarded(name)):
            out.append({"sev": "haut", "cls": "idempotence", "node": name,
                        "msg": "crée un dossier Drive à chaque run du cron -> dossiers "
                               "vides qui s'accumulent"})

        # CREDENTIAL À ID VIDE alors qu'un FRÈRE du même type en a un vrai (incohérence
        # du générateur, cas freelance) -> échec certain. Un build où AUCUN nœud du type
        # n'a de compte = pré-déploiement légitime, pas flagué.
        if (n.get("type") in _typed_with_cred and not _real_cred(n.get("credentials"))
                and n.get("credentials")):
            out.append({"sev": "haut", "cls": "credential", "node": name,
                        "msg": "compte présent mais VIDE alors qu'un nœud du même type "
                               "en a un -> omission, le nœud échoue à l'exécution"})

        # URL VIDE/INVALIDE : atteint le banc en « Invalid URL » (5x le 18/07) alors
        # que c'est détectable statiquement. Bloquant : la cascade doit régénérer.
        if t.endswith(".httprequest") and not n.get("disabled"):
            _u = str(p.get("url") or "").strip()
            if (not _u or _malformed_http_origin(_u)
                    or (_u not in ("", ) and not _u.startswith(("http", "={{", "={{ "))
                        and "://" not in _u)):
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "URL du nœud HTTP vide, sans domaine ou invalide -> "
                                   "« Invalid URL » garanti à l'exécution"})
        # Google Sheets ``create`` sans ``resource: spreadsheet`` est refusé par n8n
        # dès l'activation (retour WooCommerce, 27/07). On ne normalise que la clé
        # absente : ``resource: sheet`` reste un choix explicite à ne pas écraser.
        if (t.endswith(".googlesheets") and str(p.get("operation")).lower() == "create"
                and p.get("resource") is None):
            out.append({"sev": "haut", "cls": "config", "node": name,
                        "msg": "création Google Sheets sans resource='spreadsheet' -> "
                               "n8n refuse l'activation (paramètre requis manquant)"})
        if (t.endswith(".googlesheets") and str(p.get("operation")).lower() == "read"
                and str(p.get("resource")).lower() == "spreadsheet"):
            out.append({"sev": "haut", "cls": "config", "node": name,
                        "msg": "lecture Google Sheets sur resource='spreadsheet' -> "
                               "utiliser resource='sheet', sinon n8n échoue avec "
                               "undefined.execute"})

        # Google Drive download met le contenu dans un stockage binaire qui peut être
        # externe. Seul getBinaryDataBuffer le lit de manière portable ; Buffer.from
        # sur item.data/binary peut donner une politique vide sans erreur runtime.
        if t.endswith(".code"):
            code = str(p.get("jsCode") or "")
            # Gemini can honour the semantic schema but format the answer as labelled
            # Markdown rather than a JSON object. A JSON-only parser silently turns
            # those fields into undefined and contaminates client-facing messages.
            if ("content?.parts" in code and "JSON.parse" in code
                    and ".output" not in code
                    and _downstream_requires_contract(name)
                    and "fluxo:markdown-ai-parser" not in code):
                out.append({"sev": "haut", "cls": "substance", "node": name,
                            "msg": "parseur Gemini limité au JSON strict : une réponse "
                                   "Markdown transmettrait decision/reason/exceptionFlag "
                                   "à undefined dans les messages client"})
            for predecessor in _preds_of(wf, name):
                prev = next((x for x in nodes if x.get("name") == predecessor), {})
                pp = prev.get("parameters") or {}
                is_download = (
                    (prev.get("type") or "").lower().endswith(".googledrive")
                    and str(pp.get("resource")) == "file"
                    and str(pp.get("operation")) == "download"
                )
                if (is_download and "Buffer.from(" in code
                        and "getBinaryDataBuffer" not in code):
                    out.append({"sev": "haut", "cls": "substance", "node": name,
                                "msg": "décode un téléchargement Drive sans "
                                       "getBinaryDataBuffer : le fichier peut être hors "
                                       "JSON/binary inline, la politique transmise à l'IA "
                                       "serait vide"})
                    break
        if t.endswith(".httprequest"):
            url = str(p.get("url") or "").replace(" ", "")
            blob = json.dumps(p.get("options") or {}, ensure_ascii=False).lower().replace(" ", "")
            if ("$json.id" in url and not re.search(r"https?://", url)
                    and "inparents" in blob and "application/pdf" in blob):
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "identifiant de dossier Drive utilisé comme URL HTTP "
                                   "pour lister des PDF : utiliser googleDrive/search, "
                                   "sinon n8n échoue avant l'extraction"})
            if ("api.hubapi.com/crm/v3/objects/" in url.lower()
                    and "/search" in url.lower()
                    and str(p.get("method") or "GET").upper() != "POST"):
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "recherche HubSpot CRM v3 configurée hors POST : "
                                   "l'endpoint /search renvoie 405 et bloque le "
                                   "rapprochement"})
        # SHEET NOURRI DE MÉTADONNÉES (fichier Léo 19/07) : un append autoMap dont
        # l'amont direct ne produit QUE des clés techniques (spreadsheetId, id, url...)
        # écrit un tableau creux — les données réelles (liste produite ailleurs) ne
        # l'atteignent jamais. Bloquant : la génération doit recâbler l'append sur les
        # données, pas sur la chaîne d'identifiants.
        if t.endswith(".googlesheets") and str(p.get("operation")) == "append" \
                and (p.get("columns") or {}).get("mappingMode") == "autoMapInputData":
            _TECH = {"spreadsheetid", "spreadsheeturl", "id", "name", "kind",
                     "mimetype", "url", "webviewlink"}
            _preds_c = _preds_of(wf, name)
            _tech_only = False
            for _pn in _preds_c:
                _pnode = next((x for x in nodes if x.get("name") == _pn), None)
                _code = str(((_pnode or {}).get("parameters") or {}).get("jsCode") or "")
                if _code:
                    import re as _re2
                    # SPREAD = passe-plat de données (`{...s, spreadsheetId: sid}`) : les
                    # clés LITTÉRALES sont techniques mais la donnée VOYAGE par le spread.
                    # C'est le motif de notre propre recombine doré (find-or-create) —
                    # le flaguer forçait des régénérations sur des builds CORRECTS
                    # (3 faux positifs mesurés agents3 : ag016/ag018/ag021, tous verts à
                    # l'exécution). Au moindre spread -> abstention (doctrine 0 FP).
                    if _re2.search(r"\.\.\.\s*[A-Za-z_$]", _code):
                        _tech_only = False
                        break
                    _keys = set(k.lower() for k in _re2.findall(
                        r"[{,]\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", _code))
                    _keys -= {"json"}                 # enrobage n8n, pas une donnée
                    _keys = {k for k in _keys if len(k) > 1}   # variables d'une lettre
                    if _keys and _keys <= _TECH:
                        _tech_only = True
            if _tech_only:
                out.append({"sev": "haut", "cls": "substance", "node": name,
                            "msg": "le Sheet reçoit des identifiants techniques, pas les "
                                   "données — recâbler l'append sur les éléments produits "
                                   "(la liste), l'id du classeur passe en expression"})
        # BOUCLE splitInBatches SANS RETOUR (fichier Poisson 19/07) : la chaîne de
        # traitement ne revient jamais au nœud de lot -> la boucle ne tourne qu'une
        # fois, silencieusement. Bloquant : le générateur doit recâbler le retour.
        if t.endswith(".splitinbatches"):
            _adj = {}
            for _s, _cc in (wf.get("connections") or {}).items():
                for _arr in (_cc.get("main") or []):
                    for _l in (_arr or []):
                        if _l:
                            _adj.setdefault(_s, set()).add(_l["node"])
            _vus, _pile = set(), list(_adj.get(name, set()))
            _retour = False
            while _pile:
                _c = _pile.pop()
                if _c == name:
                    _retour = True
                    break
                if _c in _vus:
                    continue
                _vus.add(_c)
                _pile.extend(_adj.get(_c, set()))
            if not _retour:
                out.append({"sev": "haut", "cls": "structure", "node": name,
                            "msg": "boucle par lots SANS retour vers le nœud de lot "
                                   "-> un seul tour s'exécute ; recâbler la fin de la "
                                   "chaîne de traitement vers ce nœud"})
        # URL-EXPRESSION NON-URL (fichier Poisson : l'URL de l'appel API = le NOM du
        # championnat « Ligue 1 ») : l'expression pointe un champ dont les valeurs
        # littérales amont ne sont pas des URLs -> « Invalid URL » garanti.
        if t.endswith(".httprequest") and not n.get("disabled"):
            _u = str(p.get("url") or "")
            _m = re.search(r"\{\{\s*\$(?:\('[^']+'\)\.item\.)?json\.([A-Za-z_]\w*)", _u)
            if _u.startswith("=") and _m:
                _champ = _m.group(1)
                for _n2 in nodes:
                    _code = str(((_n2.get("parameters") or {}).get("jsCode")) or "")
                    _lit = re.search(_champ + r"s?\s*:\s*\[([^\]]{1,200})\]", _code)                         or re.search(_champ + r"s?\s*:\s*'([^']{1,120})'", _code)
                    if _lit and "http" not in _lit.group(1):
                        out.append({"sev": "haut", "cls": "config", "node": name,
                                    "msg": f"l'URL vient du champ « {_champ} » dont les "
                                           "valeurs ne sont pas des URLs (ex: "
                                           + _lit.group(1)[:40].strip()
                                           + ") -> Invalid URL garanti"})
                        break
        # 2) RETRY : tout appel HTTP externe sans réessai casse au premier 429/5xx/timeout.
        if _is_external_http(n) and not n.get("retryOnFail"):
            out.append({"sev": "moyen", "cls": "retry", "node": name,
                        "msg": "appel HTTP externe sans retryOnFail -> plante au premier "
                               "429/5xx/timeout (fréquent sur API gratuites)"})

        # 3) CREDENTIAL : nœud d'un type authentifié sans compte, ALORS QU'un frère du
        # même type en a un (vraie omission). Un build où AUCUN nœud du type n'a de compte
        # est un pré-déploiement légitime (comptes branchés au déploiement) -> pas flagué.
        if (any(t.endswith(s) for s in _NEEDS_CRED) and not n.get("credentials")
                and not n.get("disabled") and n.get("type") in _typed_with_cred):
            out.append({"sev": "haut", "cls": "credential", "node": name,
                        "msg": "un nœud frère du même type a un compte, pas celui-ci "
                               "-> omission du générateur, échec certain à l'exécution"})

        # PARAMÈTRES NATIFS MAL NOMMÉS : formes observées sur le corpus dev. Elles
        # ressemblent à l'API distante mais ne sont pas les paramètres du nœud n8n.
        if (t.endswith(".airtable")
                and (("baseId" in p and "base" not in p)
                     or ("tableName" in p and "table" not in p))):
            out.append({"sev": "haut", "cls": "config", "node": name,
                        "msg": "Airtable utilise baseId/tableName au lieu des paramètres "
                               "natifs base/table -> activation n8n refusée"})
        if (t.endswith(".hubspot") and str(p.get("operation") or "") == "get"
                and re.search(r"\.json\.results\[0\]\.id", str(p.get("contactId") or ""))):
            out.append({"sev": "haut", "cls": "reference", "node": name,
                        "msg": "HubSpot search émet un contact par item : results[0].id "
                               "n'existe pas, utiliser .first().json.id"})

        # Le compte Gemini du banc résout encore l'ancien alias flash-latest vers
        # gemini-2.5-flash, désormais refusé. Un identifiant stable évite que le même
        # workflow devienne rouge sans modification du graphe.
        if t.endswith((".googlegemini", ".lmchatgooglegemini")):
            _chat = t.endswith(".lmchatgooglegemini")
            _mf = "modelName" if _chat else "modelId"
            _mv = p.get(_mf, p.get("model") if _chat else None)
            _mv = _mv.get("value") if isinstance(_mv, dict) else _mv
            if _chat and "model" in p:
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "le modèle de chat Gemini attend modelName ; le champ "
                                   "model est ignoré et n8n reprend son ancien défaut"})
            if str(_mv or "") in {
                    "gemini-flash-latest", "models/gemini-flash-latest",
                    "gemini-2.5-flash", "models/gemini-2.5-flash"}:
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "modèle Gemini retiré/alias obsolète -> utiliser "
                                   "models/gemini-3.6-flash (stable)"})

        # 4) MERGE : chooseBranch qui recombine plusieurs entrées -> jette les autres ;
        # et combine (positionnel/combineAll) sur les 2 branches EXCLUSIVES d'un IF ->
        # mélange des items différents / produit cartésien (3e variante vue en réel).
        if t.endswith(".merge") and str(p.get("mode")) == "chooseBranch":
            inc = _incoming_count(wf, name)
            if inc >= 2:
                out.append({"sev": "haut", "cls": "merge", "node": name,
                            "msg": f"merge chooseBranch avec {inc} entrées -> jette tout "
                                   "sauf une (utiliser append pour recombiner)"})
        if t.endswith(".merge") and str(p.get("mode")) == "combine":
            try:
                from idem_fix import _exclusive_if_feeds
                if _exclusive_if_feeds(wf, name):
                    out.append({"sev": "haut", "cls": "merge", "node": name,
                                "msg": "merge 'combine' sur les 2 branches exclusives "
                                       "d'un IF -> apparie/croise des items DIFFÉRENTS "
                                       "(utiliser append)"})
            except Exception:  # noqa: BLE001
                pass

        # 4bis) NOM vs CONFIG : un nœud Sheets dont le nom promet une LECTURE mais dont
        # l'opération est 'create' (vu 2x en réel : la dédup lisait un create cassé).
        # L'opération ABSENTE compte comme create (défaut n8n de resource:spreadsheet) —
        # les builds #9/#10 passaient à travers avec l'opération omise.
        if (t.endswith(".googlesheets")
                and (str(p.get("operation")) == "create"                      # explicite
                     or (str(p.get("resource")) == "spreadsheet"              # défaut du
                         and p.get("operation") is None))                     # resource
                and re.search(r"\b(lire|lecture|read|lis)\b", name, re.I)):
            out.append({"sev": "haut", "cls": "config", "node": name,
                        "msg": "le nom promet une LECTURE mais l'opération est 'create' "
                               "-> la donnée attendue n'est jamais lue"})

        # 4bis-Drive) NOM vs CONFIG (Drive) : un nœud googleDrive dont le nom promet une
        # RECHERCHE/lecture (trouver, chercher, lire...) mais dont l'opération CRÉE un
        # fichier (createFromText, upload, création de dossier). Vu en réel : « Trouver
        # feuille » en createFromText -> crée un fichier.txt à chaque run ET son id de
        # FICHIER part comme id de Sheet -> Bad request. C'est la variante Drive du motif
        # trouver-ou-créer cassé (le nœud de recherche fait en fait une création).
        # Restreint aux créations de FICHIER (createFromText/upload) : c'est le cas où l'id
        # du fichier créé part comme id de Sheet -> Bad request. La création de DOSSIER a son
        # propre traitement (idempotence) et un id de dossier est souvent un usage légitime.
        if (t.endswith(".googledrive")
                and re.search(r"\b(trouver|trouve|chercher|cherche|recherch|find|"
                              r"search|lire|read)\b", name, re.I)
                and str(p.get("operation")) in ("createFromText", "upload")):
            out.append({"sev": "haut", "cls": "config", "node": name,
                        "msg": "le nom promet une RECHERCHE mais l'opération CRÉE/téléverse "
                               "un fichier -> crée à chaque run, et son id de fichier part "
                               "comme id de Sheet -> « Bad request » au runtime"})

        # 4bis) SHEETNAME LITTÉRALEMENT VIDE sur une opération Sheets qui lit/écrit une
        # feuille -> « Can not get sheet with a value of '' » au runtime (vu en réel). Le cas
        # sheetName = expression qui se résout à vide est couvert par dataflow (dead_param_refs).
        if t.endswith(".googlesheets") and str(p.get("operation")) in (
                "append", "update", "appendOrUpdate", "read", "clear", "delete", "lookup"):
            _sn = p.get("sheetName")
            _snv = _sn.get("value") if isinstance(_sn, dict) else _sn
            if _sn is not None and (_snv is None or (isinstance(_snv, str)
                                    and _snv.strip() == "")):
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "sheetName VIDE sur une opération qui lit/écrit une "
                                   "feuille -> « Can not get sheet with a value of '' » au "
                                   "runtime (mets un nom de feuille ou gid=0)"})

        # 4sexies) WEBHOOK sans responseMode='responseNode' alors que le workflow a des
        # nœuds respondToWebhook -> n8n refuse à l'exécution (« Unused Respond to
        # Webhook node », vu en réel). Invisible à la barrière (webhook remplacé).
        if t.endswith(".webhook") and str(p.get("responseMode")) != "responseNode" \
                and any((x.get("type") or "").lower().endswith(".respondtowebhook")
                        for x in nodes):
            out.append({"sev": "haut", "cls": "config", "node": name,
                        "msg": "webhook sans responseMode='responseNode' alors que des "
                               "nœuds de réponse existent -> « Unused Respond to "
                               "Webhook node », HTTP 500 à l'exécution"})

        # 4bis) AUTO-RÉFÉRENCE : un nœud qui référence SON PROPRE nom dans ses
        # expressions ($('lui-même')) -> « Invalid expression » garanti à l'exécution.
        # Classe attrapée par la barrière de livraison sur son premier build.
        if f"$('{name}')" in json.dumps(p, ensure_ascii=False):
            out.append({"sev": "haut", "cls": "reference", "node": name,
                        "msg": "le nœud référence son PROPRE nom dans ses expressions "
                               "-> Invalid expression à l'exécution"})

        # 4ter) PARSEUR GEMINI : un Code branché derrière un nœud googleGemini qui lit
        # la réponse sans passer par content.parts[0].text -> '[object Object]' ->
        # valeurs par défaut silencieuses (score 0, récap vide). Classe vue sur un
        # vrai build : tout vert, livrable éternellement creux.
        if t.endswith(".code"):
            _code = str(p.get("jsCode") or p.get("code") or "")
            _gemini_preds = [s for s in _preds_of(wf, name)
                             if "googlegemini" in (_type_of(wf, s) or "")]
            if (_gemini_preds and "parts" not in _code
                    and re.search(r"\$input|\$json", _code)):
                out.append({"sev": "haut", "cls": "parse", "node": name,
                            "msg": "lit la sortie Gemini sans content.parts[0].text -> "
                                   "'[object Object]', valeurs par défaut silencieuses "
                                   "(score 0 / texte vide)"})

        # 4quater) LECTURE APRÈS UN ENVOI : un nœud dont le PRÉDÉCESSEUR DIRECT est un
        # envoi (gmail send, slack) lit $json.<champ métier> -> il récupère la RÉPONSE de
        # l'envoi (messageId, threadId...), pas les données. Il faut référencer le nœud
        # métier via $('Nom'). Classe vue en réel (Préparer lignes lisant la sortie Gmail).
        if t.endswith((".code", ".googlesheets", ".gmail", ".googledrive")):
            _txt = json.dumps(p, ensure_ascii=False)
            for _pred in _preds_of(wf, name):
                _pp = next((x.get("parameters") or {} for x in nodes
                            if x.get("name") == _pred), {})
                _pt = _type_of(wf, _pred)
                _is_send = ((_pt.endswith(".gmail") and _pp.get("sendTo"))
                            or (_pt.endswith(".slack")
                                and str(_pp.get("select") or "channel")))
                if _is_send and re.search(
                        r"\$json\??\.(?!messageId|threadId|id\b|ts\b|labelIds|"
                        r"success|sent)\w", _txt):
                    out.append({"sev": "haut", "cls": "reference", "node": name,
                                "msg": f"lit $json après l'envoi « {_pred} » -> récupère "
                                       "sa réponse (messageId...), pas vos données ; "
                                       "référencez le nœud métier via $('Nom')"})
                    break

        # 4quinquies) MISMATCH MODE/MÉTHODE Code : '$input.item' en mode tous-les-items
        # (défaut) ou '.all()/.first()/.last()' en mode par-item -> crash n8n garanti,
        # le workflow s'arrête net à ce nœud (vu builds réels). Invalide dans TOUS les
        # cas -> zéro faux positif par construction. Réparé par fix_input_item_mode.
        if t.endswith(".code"):
            _c = str(p.get("jsCode") or p.get("code") or "")
            _m = str(p.get("mode") or "runOnceForAllItems")
            if _m == "runOnceForAllItems" and re.search(r"\$input\.item\b", _c):
                out.append({"sev": "haut", "cls": "js_mode", "node": name,
                            "msg": "$input.item en mode « tous les items » (défaut) -> "
                                   "n'existe pas, le nœud plante (utiliser $input.first())"})
            elif _m == "runOnceForEachItem" and re.search(
                    r"\$input\.(all|first|last)\s*\(", _c):
                out.append({"sev": "haut", "cls": "js_mode", "node": name,
                            "msg": "$input.all()/.first() en mode « par item » -> "
                                   "n'existe pas, le nœud plante"})
            # DERNIER return AU NIVEAU RACINE = objet nu { json: ... } au lieu d'un
            # TABLEAU d'items -> « Code doesn't return items properly » (vu build #17).
            # PROFONDEUR OBLIGATOIRE : un return { json } DANS un .map(...) est du code
            # CORRECT (il produit un tableau) — l'ancienne version regardait « le
            # dernier return du fichier » et a bloqué des livraisons saines en série
            # (nuit du 17/07 : p06/p22/p23/p33/p40/p41, 40 % tout-vert à cause de ça).
            if _m == "runOnceForAllItems" and _c:
                _lastret = None
                for _mm in re.finditer(r"\breturn\s*(\S)", _c):
                    if _brace_depth(_c, _mm.start()) == 0:
                        _lastret = _mm
                if _lastret and _lastret.group(1) == "{" and re.match(
                        r"\s*['\"]?json['\"]?\s*:", _c[_lastret.end():]):
                    out.append({"sev": "haut", "cls": "js_mode", "node": name,
                                "msg": "le dernier return (niveau racine) renvoie un "
                                       "OBJET nu au lieu d'un tableau d'items -> "
                                       "« Code doesn't return items properly »"})

        # 4sexies) SLOT MAL RANGÉ : du texte métier dans modelId d'un nœud Gemini
        # (vu build #19 : la consigne de scoring dans modelId) -> « model not found ».
        if t.endswith(".googlegemini"):
            _mid = p.get("modelId")
            _mv = _mid.get("value") if isinstance(_mid, dict) else _mid
            if _mv is not None and str(_mv) \
                    and not str(_mv).startswith(("models/", "={{")):
                out.append({"sev": "haut", "cls": "config", "node": name,
                            "msg": "modelId ne contient pas un identifiant de modèle "
                                   "(texte métier rangé dans le mauvais champ) -> "
                                   "« model not found » à l'exécution"})

        # 5) RÉFÉRENCE NON GARDÉE : Code lisant $('X') sans try/catch -> lève
        # « hasn't been executed » si la branche X a produit 0 item.
        if t.endswith(".code"):
            code = str(p.get("jsCode") or p.get("code") or "")
            if re.search(r"\$\(['\"][^'\"]+['\"]\)\.(all|item|first)", code) and "try" not in code:
                out.append({"sev": "moyen", "cls": "reference", "node": name,
                            "msg": "Code référence un autre nœud via $('..') sans try/catch "
                                   "-> plante si ce nœud n'a pas tourné (branche vide)"})

    out.extend(_structural_defects(wf))
    out.extend(_dead_reads_safe(wf))
    out.extend(_js_syntax_safe(wf))
    out.extend(_substance_defects(wf))
    return out


# marqueur de nos données de TEST : s'il est écrit EN DUR dans un paramètre livré,
# le modèle a recopié la donnée de banc au lieu de câbler la vraie donnée
_SEED_MARKER = re.compile(r"valeur exemple", re.I)
# {{ $json }} / {{ $('X').item.json }} SANS accès de champ, NOYÉ dans du texte ->
# coercition chaîne -> « [object Object] » garanti dans le livrable
_BARE_OBJ = re.compile(
    r"\{\{\s*\$(?:json|\(\s*'[^']+'\s*\)(?:\.item|\.first\(\)|\.last\(\))?\.json)\s*\}\}")


def _substance_defects(wf: dict) -> list:
    """CREUX DÉTERMINISTE, détecté AVANT exécution sur le fichier livré (le juge de
    substance lit le livrable réel, mais seulement quand un email de test existe) :
    - syntaxe de template {% ... %} : n8n ne la rend JAMAIS -> texte brut chez le client
      (vu en réel : « Rapport exécutions échouées » livré avec la boucle {% for %}) ;
    - objet nu {{ $json }} noyé dans du texte -> « [object Object] » (vu en réel :
      « Résumé tarifs concurrent ») ;
    - « Valeur exemple » écrit en dur : la donnée de TEST recopiée dans le livrable
      (vu en réel : code de parrainage = « Valeur exemple »). Zéro cas légitime."""
    out = []
    for n in wf.get("nodes") or []:
        name = n.get("name", "?")
        blob = json.dumps(n.get("parameters") or {}, ensure_ascii=False)
        if "{%" in blob:
            out.append({"sev": "haut", "cls": "substance", "node": name,
                        "msg": "syntaxe de template {% %} : n8n ne la rend jamais, "
                               "le client recevra le gabarit brut — construire le "
                               "texte en JS ou en expressions {{ }}"})
        if _SEED_MARKER.search(blob):
            out.append({"sev": "haut", "cls": "substance", "node": name,
                        "msg": "« Valeur exemple » écrit en dur : donnée de test "
                               "recopiée — câbler la vraie donnée amont via "
                               "{{ $json.champ }} ou $('Nœud').item.json.champ"})
        for m in _BARE_OBJ.finditer(blob):
            s, e = m.span()
            # objet nu SEUL comme valeur entière (ex : responseBody JSON) : légitime.
            # noyé dans du texte : coercition chaîne garantie.
            before = blob[max(0, s - 40):s]
            after = blob[e:e + 20]
            if not (before.rstrip().endswith(('"=', '":"=')) or before.endswith('"=')) \
                    or not after.startswith('"'):
                out.append({"sev": "haut", "cls": "substance", "node": name,
                            "msg": "objet entier {{ $json }} dans du texte -> "
                                   "« [object Object] » chez le client — accéder à "
                                   "un champ précis ({{ $json.champ }})"})
                break
    return out


def _js_syntax_safe(wf: dict) -> list:
    """Code JS qui ne PARSE pas (apostrophe française dans une chaîne, etc.) : crash
    garanti à l'exécution, invisible aux motifs regex. Vérifié par le vrai parseur V8
    (node --check) -> zéro faux positif. Module isolé ; jamais casser le linter."""
    try:
        from js_lint import js_syntax_defects
        return js_syntax_defects(wf)
    except Exception:  # noqa: BLE001
        return []


def _brace_depth(code: str, pos: int) -> int:
    """Profondeur d'accolades à `pos`, chaînes et commentaires ignorés (approximation
    robuste : suffisante pour distinguer le niveau racine d'un callback imbriqué)."""
    depth = 0
    i, n = 0, min(pos, len(code))
    in_str = ""
    while i < n:
        c = code[i]
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == in_str:
                in_str = ""
        elif c in "'\"`":
            in_str = c
        elif c == "/" and i + 1 < n and code[i + 1] == "/":
            j = code.find("\n", i)
            i = (j if j != -1 else n)
            continue
        elif c == "/" and i + 1 < n and code[i + 1] == "*":
            j = code.find("*/", i + 2)
            i = (j + 2 if j != -1 else n)
            continue
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return depth


def _dead_reads_safe(wf: dict) -> list:
    """Analyse de flux de données (bugs SILENCIEUX invisibles au motif ET à l'exécution) :
    (a) clés testées via hasOwnProperty qu'AUCUN nœud amont ne produit -> branches mortes ;
    (b) agrégat figé : clé liée à une variable déclarée vide/0 et jamais calculée ;
    (c) variante orthographique de champ prouvée ;
    (d) agrégateur multi-entrées sans Merge explicite. Module isolé ; enveloppé pour ne
    jamais casser le linter."""
    try:
        from dataflow_lint import (canonical_field_defects, dead_aggregates,
                                   dead_param_refs, dead_prompt_refs, dead_reads,
                                   unmerged_input_defects)
        return (dead_reads(wf) + dead_aggregates(wf) + dead_param_refs(wf)
                + dead_prompt_refs(wf) + canonical_field_defects(wf)
                + unmerged_input_defects(wf))
    except Exception:  # noqa: BLE001
        return []


def _structural_defects(wf: dict) -> list:
    """Défauts de STRUCTURE catastrophiques (import n8n cassé ou boucle infinie),
    invisibles à l'exécution seedée : noms de nœuds en DOUBLE (n8n référence par nom),
    nœud connecté à LUI-MÊME (auto-boucle), référence $('X') vers un nœud INEXISTANT.
    Vus en réel (squelette + réparation idempotence dupliqués, refs hallucinées)."""
    out = []
    nodes = wf.get("nodes") or []
    conns = wf.get("connections") or {}
    names = [n.get("name") for n in nodes]
    valid = {nm for nm in names if nm}
    for nm in {n for n in names if n and names.count(n) > 1}:
        out.append({"sev": "haut", "cls": "structure", "node": nm,
                    "msg": "nom de nœud EN DOUBLE -> les $('...') et l'exécution cassent"})
    ids = [n.get("id") for n in nodes if n.get("id")]
    for i in {x for x in ids if ids.count(x) > 1}:
        out.append({"sev": "haut", "cls": "structure", "node": i,
                    "msg": "id de nœud EN DOUBLE -> import n8n cassé"})
    for nm, cc in conns.items():
        for o in (cc.get("main") or []):
            for link in (o or []):
                if link and link.get("node") == nm:
                    out.append({"sev": "haut", "cls": "structure", "node": nm,
                                "msg": "nœud connecté à LUI-MÊME -> boucle infinie"})
    for n in nodes:
        params = n.get("parameters") or {}
        # Le code des nœuds Code : on RETIRE les commentaires avant d'y chercher des $('X').
        # Une réf dans un commentaire n'est PAS exécutée -> ce n'est pas une réf pendante
        # (sinon un commentaire « // remplace $('MonNœud') » ferait un faux positif bloquant).
        code = str(params.get("jsCode") or params.get("code") or "")
        code = re.sub(r"/\*[\s\S]*?\*/", "", code)          # blocs /* ... */
        code = re.sub(r"(?<!:)//[^\n]*", "", code)          # lignes // ... (préserve https://)
        other = {k: v for k, v in params.items() if k not in ("jsCode", "code")}
        text = code + " " + json.dumps(other, ensure_ascii=False)
        refs = set(re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", text))
        for r in refs:
            if r not in valid:
                out.append({"sev": "haut", "cls": "structure", "node": n.get("name"),
                            "msg": f"référence $('{r}') vers un nœud qui N'EXISTE PAS"})
    return out


def _preds_of(wf: dict, target: str) -> list:
    """Noms des nœuds branchés directement en amont de `target`."""
    out = []
    for src, conns in (wf.get("connections") or {}).items():
        for o in (conns.get("main") or []):
            for link in (o or []):
                if link and link.get("node") == target:
                    out.append(src)
    return out


def _type_of(wf: dict, name: str) -> str:
    for n in wf.get("nodes") or []:
        if n.get("name") == name:
            return (n.get("type") or "").lower()
    return ""


def _incoming_count(wf: dict, target: str) -> int:
    c = 0
    for src, conns in (wf.get("connections") or {}).items():
        for outp in (conns.get("main") or []):
            for link in (outp or []):
                if link and link.get("node") == target:
                    c += 1
    return c


if __name__ == "__main__":
    import glob
    import pathlib
    HERE = pathlib.Path(__file__).parent
    files = []
    # workflows complets stockés
    for f in glob.glob(str(HERE / "outputs" / "**" / "*.json"), recursive=True):
        if any(x in f for x in ("_exec", "_results", "pm_repair", "mapping")):
            continue
        files.append(f)
    total = flagged = 0
    by_cls: dict = {}
    worst = []
    for f in sorted(files):
        try:
            d = json.load(open(f))
        except Exception:  # noqa: BLE001
            continue
        wf = d.get("workflow") if isinstance(d, dict) and "nodes" not in d else d
        if not isinstance(wf, dict) or "nodes" not in wf:
            continue
        total += 1
        defts = lint(wf)
        if defts:
            flagged += 1
            for x in defts:
                by_cls[x["cls"]] = by_cls.get(x["cls"], 0) + 1
            hi = [x for x in defts if x["sev"] == "haut"]
            if hi:
                worst.append((pathlib.Path(f).name, len(defts), hi[0]["cls"], hi[0]["msg"]))
    print(f"Workflows complets analysés : {total}")
    print(f"  avec au moins un défaut prêt-pour-prod : {flagged} "
          f"({100*flagged//max(total,1)} %)")
    print("  défauts par classe :", dict(sorted(by_cls.items(), key=lambda x: -x[1])))
    print("\nExemples (workflows qui passaient l'ancienne barre) :")
    for nm, n, cls, msg in worst[:8]:
        print(f"  - {nm}: {n} défaut(s), dont [{cls}] {msg[:80]}")


# ── S1.3 PBT-lite : substance de la SORTIE RÉELLEMENT EXÉCUTÉE ────────────────────
_DELIVERY_SUFX = (".gmail", ".emailsend", ".slack", ".telegram", ".notion",
                  ".discord", ".googlesheets", ".googledocs")
_RUNTIME_PLACEHOLDERS = ("valeur exemple", "[object object]", "lorem ipsum",
                         "your_", "votre_", "replace_me", "undefined")


def runtime_substance_defects(wf: dict, nodes_report: list) -> list:
    """Assertions déterministes sur les ÉCHANTILLONS produits au banc (S1.3, plan
    AMELIORATIONS) : les détecteurs statiques lisent les paramètres livrés, mais un
    placeholder peut arriver PAR LE FLUX (donnée de test recopiée en amont, « undefined »
    concaténé, valeurs toutes vides) — le workflow est vert, le livrable est creux
    (mesuré : « résumé = Valeur exemple », « undefined\\nMerci de votre confiance »).
    Contrôle borné aux nœuds de LIVRAISON en statut ok avec échantillon ; deux
    assertions sûres (doctrine 0 FP, pas d'heuristique de longueur) :
    - un jeton de placeholder dans le contenu livré ;
    - toutes les valeurs du livrable vides.
    Ne touche PAS au juge v1 (figé) : sortie = défauts prêt-pour-prod (sev haut)."""
    # Les nœuds désactivés par le banc sont des frontières client (ressource ou
    # credential absent du compte doré), pas des livraisons réellement exécutées.
    # Leur passe-plat n8n peut produire un objet vide : ne pas le confondre avec un
    # livrable vide du workflow de production.
    types = {n.get("name"): "" if n.get("disabled") else (n.get("type") or "").lower()
             for n in wf.get("nodes") or []}
    out = []
    for r in nodes_report or []:
        if r.get("status") != "ok" or not r.get("sample"):
            continue
        if not types.get(r.get("node"), "").endswith(_DELIVERY_SUFX):
            continue
        sample = str(r["sample"])
        low = sample.lower()
        hit = next((p for p in _RUNTIME_PLACEHOLDERS if p in low), None)
        if hit:
            out.append({"sev": "haut", "cls": "substance", "node": r.get("node"),
                        "msg": f"le livrable réellement produit contient « {hit} » "
                               "(placeholder arrivé par le flux de données) — câbler "
                               "la vraie donnée amont"})
            continue
        try:
            data = json.loads(sample)
            vals = []
            def _walk(v):
                if isinstance(v, dict):
                    for x in v.values():
                        _walk(x)
                elif isinstance(v, list):
                    for x in v:
                        _walk(x)
                else:
                    vals.append(str(v or "").strip())
            _walk(data)
            if vals and all(not v for v in vals):
                out.append({"sev": "haut", "cls": "substance", "node": r.get("node"),
                            "msg": "le livrable réellement produit est VIDE (toutes "
                                   "les valeurs sont vides) — la donnée n'atteint pas "
                                   "la sortie"})
        except Exception:  # noqa: BLE001
            pass                     # échantillon non-JSON : abstention
    return out
