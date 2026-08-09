"""Transformation DÉTERMINISTE d'idempotence : 'create spreadsheet à chaque run'
-> motif 'trouver-ou-créer' (Drive search -> IF -> create seulement si absent -> merge).
Testé contre le vrai n8n avant intégration. Aucune IA."""
from __future__ import annotations

import json
import re

_ONESHOT = (".manualtrigger", ".errortrigger", ".executeworkflowtrigger", ".formtrigger")


def _is_recurring(types) -> bool:
    """Récurrent = un déclencheur qui peut se redéclencher (schedule, cron, gmailTrigger,
    tout *Trigger de polling, webhook), tout sauf manuel/erreur -> l'idempotence s'applique."""
    for t in types:
        if t.endswith(".cron") or t.endswith(".webhook"):
            return True   # un webhook se redéclenche à CHAQUE appel -> récurrent
        if t.endswith("trigger") and not any(t.endswith(x) for x in _ONESHOT):
            return True
    return False


def _preds(conns, target):
    out = []
    for src, c in (conns or {}).items():
        for o in (c.get("main") or []):
            for link in (o or []):
                if link and link.get("node") == target:
                    out.append(src)
    return out


def fix_idempotent_storage(wf: dict) -> int:
    nodes = wf["nodes"]
    conns = wf.setdefault("connections", {})
    types = [(n.get("type") or "").lower() for n in nodes]
    if not _is_recurring(types):
        return 0
    # NE PAS DOUBLER un motif déjà appliqué, mais raisonner PAR création. L'ancien
    # garde global abandonnait toute réparation dès qu'une recherche Drive existait
    # n'importe où dans le workflow. Un archivage PDF pouvait ainsi immuniser une
    # création de Sheet totalement indépendante et non idempotente.
    by_name = {n.get("name"): n for n in nodes}

    def _is_drive_search(node: dict) -> bool:
        if not (node.get("type") or "").lower().endswith(".googledrive"):
            return False
        params = node.get("parameters") or {}
        return (
            str(params.get("operation")).lower() == "search"
            or str(params.get("resource")).lower() == "filefolder"
            or "queryString" in params
            or "searchMethod" in params
        )

    def _already_guarded(name: str) -> bool:
        for predecessor in _preds(conns, name):
            node = by_name.get(predecessor) or {}
            if not (node.get("type") or "").lower().endswith(".if"):
                continue
            node_id = str(node.get("id") or "")
            node_name = str(node.get("name") or "").lower()
            if node_id.startswith("idem-if-") or (
                "feuille" in node_name and "existe" in node_name
            ):
                return True
            # Accepte aussi un motif trouver-ou-créer écrit manuellement : le IF teste
            # un spreadsheetId et dépend d'une recherche Drive (directe ou via Code).
            if "spreadsheetid" not in json.dumps(
                node.get("parameters") or {}, ensure_ascii=False
            ).lower():
                continue
            upstream = _preds(conns, predecessor)
            candidates = [by_name.get(source) or {} for source in upstream]
            for source in upstream:
                candidates.extend(
                    by_name.get(grandparent) or {}
                    for grandparent in _preds(conns, source)
                )
            if any(_is_drive_search(candidate) for candidate in candidates):
                return True
        return False
    nfix = 0
    for C in list(nodes):
        t = (C.get("type") or "").lower()
        p = C.get("parameters") or {}
        if not (t.endswith(".googlesheets") and str(p.get("resource")) == "spreadsheet"):
            continue
        cname = C["name"]
        if _already_guarded(cname):
            continue
        title = str(p.get("title") or "Feuille")
        # TITRE : statique -> requête Drive littérale ; DYNAMIQUE (expression / date) ->
        # requête construite comme une EXPRESSION n8n (le {{ }} du titre s'évalue dans la
        # requête), pour que la recherche vise exactement le même nom que la création.
        _dyn = "{{" in title or title.startswith("=")
        _inner = title[1:] if title.startswith("=") else title
        _qs = (f"=name = '{_inner}' and mimeType = "
               "'application/vnd.google-apps.spreadsheet' and trashed = false") if _dyn else (
               f"name = '{title}' and mimeType = "
               "'application/vnd.google-apps.spreadsheet' and trashed = false")
        pos = C.get("position") or [0, 0]
        # NOMS SÛRS : jamais le titre dedans (un {{ }} dans un nom de nœud casse
        # l'analyseur quand on écrit $('...')). Index pour l'unicité — CONTRE LES NŒUDS
        # EXISTANTS aussi (un motif partiel déjà présent porterait les mêmes noms ->
        # doublons, la catastrophe structurelle vue en réel).
        _names_set = {x.get("name") for x in nodes}
        _ids_set = {str(x.get("id") or "") for x in nodes}
        k = nfix + 1
        while (f"Trouver feuille {k}" in _names_set or f"Id feuille {k}" in _names_set
               or f"Feuille {k} existe ?" in _names_set
               or f"Feuille (id) {k}" in _names_set
               or any(f"idem-{part}-{k}" in _ids_set
                      for part in ("search", "resolve", "if", "merge"))):
            k += 1
        s_name = f"Trouver feuille {k}"
        r_name = f"Id feuille {k}"
        if_name = f"Feuille {k} existe ?"
        merge_name = f"Feuille (id) {k}"
        search = {
            "id": f"idem-search-{k}", "name": s_name,
            "type": "n8n-nodes-base.googleDrive", "typeVersion": 3,
            "position": [pos[0] - 500, pos[1]], "alwaysOutputData": True,
            "parameters": {"resource": "fileFolder", "operation": "search",
                           "searchMethod": "query", "queryString": _qs,
                           "returnAll": False, "limit": 1, "filter": {}, "options": {}},
        }
        # COMPTE DRIVE : sans credential, n8n REFUSE L'ACTIVATION (« Missing required
        # credential », vu en réel). On copie celui d'un nœud Drive existant ; sinon la
        # réconciliation au déploiement l'attachera depuis l'inventaire du client.
        for _other in nodes:
            if ((_other.get("type") or "").lower().endswith(".googledrive")
                    and _other.get("credentials")):
                search["credentials"] = json.loads(json.dumps(_other["credentials"]))
                break
        # RÉDUIT la recherche à UN SEUL item (sinon l'item fantôme d'alwaysOutputData
        # fait passer le IF dans les deux branches -> le create tourne quand même).
        # TRANSPORTE aussi les champs d'ORIGINE (l'entrée du create avant recâblage) :
        # sans ça, un titre dynamique « {{ $json.dateStr }} » du create se résout à
        # undefined car son entrée devient {spreadsheetId} (bug vu sur un vrai build).
        _preds_of_c = _preds(conns, cname)
        _carry = (f"let src = {{}};\n"
                  f"try {{ src = $('{_preds_of_c[0]}').first().json || {{}}; }} "
                  "catch(e) {}\n") if _preds_of_c else "const src = {};\n"
        resolve = {
            "id": f"idem-resolve-{k}", "name": r_name,
            "type": "n8n-nodes-base.code", "typeVersion": 2,
            "position": [pos[0] - 320, pos[1]],
            "parameters": {"jsCode":
                _carry
                + "const f = $input.all().map(i => i.json).find(j => j && j.id);\n"
                  "return [{ json: { ...src, spreadsheetId: f ? f.id : '',\n"
                  "  spreadsheetUrl: f ? ('https://docs.google.com/spreadsheets/d/' + f.id) : '' } }];"},
        }
        ifx = {
            "id": f"idem-if-{k}", "name": if_name,
            "type": "n8n-nodes-base.if", "typeVersion": 2.3,
            "position": [pos[0] - 140, pos[1]],
            "parameters": {"conditions": {"combinator": "and", "conditions": [
                {"leftValue": "={{ $json.spreadsheetId }}", "rightValue": "",
                 "operator": {"type": "string", "operation": "notEmpty"}}],
                "options": {"caseSensitive": True, "leftValue": "",
                            "typeValidation": "loose", "version": 2}}, "options": {}},
        }
        merge = {
            "id": f"idem-merge-{k}", "name": merge_name,
            "type": "n8n-nodes-base.merge", "typeVersion": 3,
            "position": [pos[0] + 240, pos[1]], "parameters": {"mode": "append"},
        }
        # brancher les prédecesseurs de C vers la recherche
        for pr in _preds(conns, cname):
            for o in conns[pr]["main"]:
                for link in o:
                    if link and link.get("node") == cname:
                        link["node"] = s_name
        # recâbler le motif : search -> resolve -> IF ; vrai=déjà l'id -> merge ;
        # faux=créer -> merge. Le merge (append) sort UN item {spreadsheetId}.
        conns[s_name] = {"main": [[{"node": r_name, "type": "main", "index": 0}]]}
        conns[r_name] = {"main": [[{"node": if_name, "type": "main", "index": 0}]]}
        conns[if_name] = {"main": [
            [{"node": merge_name, "type": "main", "index": 0}],   # vrai -> id déjà là
            [{"node": cname, "type": "main", "index": 0}],        # faux -> créer
        ]}
        old_C_out = conns.get(cname, {}).get("main") or [[]]
        conns[cname] = {"main": [[{"node": merge_name, "type": "main", "index": 1}]]}
        conns[merge_name] = {"main": old_C_out}
        # insérer les nouveaux nœuds
        idx = nodes.index(C)
        nodes[idx:idx] = [search, resolve, ifx, merge]
        # réécrire les références aval : $('create').item.json.spreadsheetId
        #                            -> $('merge').first().json.spreadsheetId
        def _rew(o):
            if isinstance(o, str):
                return (o.replace(f"$('{cname}').item.json.spreadsheetId",
                                  f"$('{merge_name}').first().json.spreadsheetId")
                         .replace(f"$('{cname}').item.json",
                                  f"$('{merge_name}').first().json")
                         .replace(f"$('{cname}')", f"$('{merge_name}')"))
            if isinstance(o, dict):
                return {k: _rew(v) for k, v in o.items()}
            if isinstance(o, list):
                return [_rew(v) for v in o]
            return o
        for n in nodes:
            if n is C:
                continue
            n["parameters"] = _rew(n.get("parameters") or {})
        nfix += 1
    return nfix


def fix_idempotent_sheet_merge(wf: dict) -> int:
    """Make the generated Sheet find-or-create output deterministic.

    The historical Merge append emits both the empty search-path item and the
    newly-created spreadsheet item. Downstream .first().spreadsheetId can
    therefore resolve to empty and fail only on the first run. The two IF branches
    are mutually exclusive, so a Code resolver can safely select the non-empty id
    and retain the original business payload from the matching Id feuille N.
    """
    nfix = 0
    for node in wf.get("nodes") or []:
        name = str(node.get("name") or "")
        match = re.fullmatch(r"Feuille \(id\) (\d+)", name)
        if not (match and (node.get("type") or "").lower().endswith(".merge")):
            continue
        index = match.group(1)
        resolver = f"Id feuille {index}"
        if not any(n.get("name") == resolver for n in wf.get("nodes") or []):
            continue
        # Keep the Merge: it is the synchronisation point for the two mutually
        # exclusive branches. Insert the resolver AFTER it; replacing it with Code
        # would execute on the first incoming branch before creation has completed.
        raw_name = f"Feuille brutes (id) {index}"
        if any(n.get("name") == raw_name for n in wf.get("nodes") or []):
            continue
        old_out = (wf.get("connections") or {}).pop(name, {"main": [[]]})
        for source, outputs in (wf.get("connections") or {}).items():
            for branch in outputs.get("main") or []:
                for link in branch or []:
                    if link and link.get("node") == name:
                        link["node"] = raw_name
        node["name"] = raw_name
        resolver_node = {
            "id": f"idem-sheet-canonical-{index}",
            "name": name,
            "type": "n8n-nodes-base.code",
            "typeVersion": 2,
            "position": [((node.get("position") or [0, 0])[0] + 140),
                         (node.get("position") or [0, 0])[1]],
            "parameters": {"jsCode": (
            f"const src = $('{resolver}').first().json || {{}};\n"
            "const items = $input.all().map(i => i.json || {});\n"
            "const selected = items.find(j => j.spreadsheetId || j.id) || {};\n"
            "const spreadsheetId = selected.spreadsheetId || selected.id || src.spreadsheetId || '';\n"
            "return [{json: {...src, ...selected, spreadsheetId,\n"
            "  spreadsheetUrl: selected.spreadsheetUrl || src.spreadsheetUrl ||\n"
            "    (spreadsheetId ? ('https://docs.google.com/spreadsheets/d/' + spreadsheetId) : '')}}];"
            )},
        }
        wf.setdefault("connections", {})[raw_name] = {
            "main": [[{"node": name, "type": "main", "index": 0}]]
        }
        wf["connections"][name] = old_out
        wf["nodes"].append(resolver_node)
        nfix += 1
    return nfix


def fix_malformed_idem_search(wf: dict) -> int:
    """Motif 'trouver-ou-créer' PRÉSENT (ids idem-*) mais dont le nœud de RECHERCHE est en
    réalité une CRÉATION de dossier Drive (resource:folder) au lieu d'une recherche de
    fichier (resource:fileFolder). Conséquence vue en réel : il renvoie l'id d'un DOSSIER,
    réutilisé plus loin comme documentId de Sheet -> « Bad request » à l'exécution (un
    dossier n'est pas un tableur). On corrige le nœud EN PLACE en vraie recherche fileFolder
    du Sheet par son nom. Déterministe et idempotent (ne retouche pas une vraie recherche).

    C'est le complément de fix_idempotent_storage : quand le MODÈLE a déjà posé le motif
    (donc fix_idempotent_storage saute pour ne pas dupliquer), mais l'a posé CASSÉ, cette
    fonction répare le seul nœud fautif sans toucher au reste du motif."""
    nodes = wf.get("nodes") or []
    # titre du Sheet cible : lu sur le nœud create spreadsheet du même motif
    title = None
    for n in nodes:
        p = n.get("parameters") or {}
        if ((n.get("type") or "").lower().endswith(".googlesheets")
                and str(p.get("resource")) == "spreadsheet"
                and str(p.get("operation") or "create") == "create"):
            title = str(p.get("title") or "").strip()
            if title:
                break
    if not title:
        return 0
    _dyn = "{{" in title or title.startswith("=")
    _inner = title[1:] if title.startswith("=") else title
    qs = (f"=name = '{_inner}' and mimeType = "
          "'application/vnd.google-apps.spreadsheet' and trashed = false") if _dyn else (
          f"name = '{title}' and mimeType = "
          "'application/vnd.google-apps.spreadsheet' and trashed = false")
    nfix = 0
    for n in nodes:
        if not (n.get("type") or "").lower().endswith(".googledrive"):
            continue
        p = n.get("parameters") or {}
        # SIGNATURE du motif : l'id `idem-search-*`/`read-search-*` que nos motifs
        # produisent, OU le CONTEXTE — le successeur direct est un nœud Code qui produit
        # `spreadsheetId` (le resolver du motif). Le contexte attrape le cas réel du
        # build #16 : le modèle régénère les ids (plus de préfixe idem-) tout en gardant
        # la structure -> la recherche corrompue en folder-create échappait à l'id seul.
        # On NE se fie toujours PAS au nom ('Search for ...' peut viser tout autre chose).
        def _succ_makes_sheetid(name0):
            for _o in (conns.get(name0, {}).get("main") or []):
                for _l in (_o or []):
                    if not _l:
                        continue
                    _sn = next((x for x in nodes if x.get("name") == _l.get("node")), {})
                    if (_sn.get("type") or "").lower().endswith(".code") and \
                            "spreadsheetId" in str((_sn.get("parameters") or {})
                                                   .get("jsCode") or ""):
                        return True
            return False
        conns = wf.get("connections") or {}
        is_idem = (str(n.get("id", "")).startswith(("idem-search", "read-search"))
                   or _succ_makes_sheetid(n.get("name", "")))
        # trois formes cassées vues en réel : création de DOSSIER (resource folder,
        # builds #4/#5/#8), création de FICHIER texte (createFromText/upload, #7/#10),
        # et recherche SANS REQUÊTE (operation list / fileFolder sans queryString, #17 :
        # elle renvoie des fichiers au hasard -> l'id d'un fichier quelconque part comme
        # id de Sheet). Une recherche AVEC queryString est valide -> jamais retouchée.
        _has_query = bool(p.get("queryString"))
        is_create = (str(p.get("resource")).lower() == "folder"
                     or str(p.get("operation")) in ("createFromText", "upload"))
        is_queryless = ((str(p.get("resource")).lower() == "filefolder"
                         or str(p.get("operation")) in ("search", "list"))
                        and not _has_query)
        if not (is_idem and (is_create or is_queryless)):
            continue
        n["parameters"] = {"resource": "fileFolder", "operation": "search",
                           "searchMethod": "query", "queryString": qs,
                           "returnAll": False, "limit": 1, "filter": {}, "options": {}}
        n["alwaysOutputData"] = True
        nfix += 1
    return nfix


def fix_input_item_mode(wf: dict) -> int:
    """Mismatch MODE/MÉTHODE dans un nœud Code -> crash n8n garanti, invisible en statique
    jusqu'ici (vu build #14 : '$input.item' en mode par-défaut « tous les items » -> le
    workflow s'arrête net à ce nœud ; et dans les leçons : « Can't use .first() here » =
    l'inverse). Zéro faux positif PAR CONSTRUCTION : chaque combinaison est invalide dans
    tous les cas.
    - mode tous-les-items (défaut) : $input.item n'existe pas -> $input.first() ;
    - mode par-item (runOnceForEachItem) : $input.all()/.first()/.last() n'existent pas ;
      un code qui les appelle est écrit pour tous-les-items -> on retire le mode."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        p = n.get("parameters") or {}
        code = str(p.get("jsCode") or p.get("code") or "")
        if not code:
            continue
        mode = str(p.get("mode") or "runOnceForAllItems")
        if mode == "runOnceForAllItems" and re.search(r"\$input\.item\b", code):
            new = re.sub(r"\$input\.item\b", "$input.first()", code)
            if "jsCode" in p:
                p["jsCode"] = new
            else:
                p["code"] = new
            nfix += 1
        elif mode == "runOnceForEachItem" and re.search(
                r"\$input\.(all|first|last)\s*\(", code):
            p.pop("mode", None)
            nfix += 1
    return nfix


def _balanced_end(s: str, i: int) -> int:
    """Index de l'accolade fermante appariée à l'ouvrante en i (hors chaînes)."""
    depth = 0
    instr = None
    j = i
    while j < len(s):
        c = s[j]
        if instr:
            if c == instr and s[j - 1] != "\\":
                instr = None
        elif c in "'\"`":
            instr = c
        elif c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def fix_return_shape(wf: dict) -> int:
    """Nœud Code (mode tous-les-items) dont le DERNIER return renvoie un OBJET nu
    `{ json: {...} }` au lieu d'un TABLEAU d'items -> n8n plante (« Code doesn't return
    items properly », vu build #17 et dans les leçons). Réparation : envelopper dans
    [ ... ]. Ne touche que le cas prouvé-invalide (objet littéral final à clé json,
    rien d'autre après) -> zéro faux positif par construction."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        p = n.get("parameters") or {}
        code = str(p.get("jsCode") or p.get("code") or "")
        if not code or str(p.get("mode") or "runOnceForAllItems") != "runOnceForAllItems":
            continue
        last = None
        for m in re.finditer(r"return\s*(\{)", code):
            last = m
        if not last:
            continue
        ob = last.start(1)
        end = _balanced_end(code, ob)
        if end < 0:
            continue
        if code[end + 1:].strip() not in ("", ";"):
            continue                      # pas le dernier statement -> on ne touche pas
        inner = code[ob + 1:end]
        if not re.match(r"\s*['\"]?json['\"]?\s*:", inner):
            continue                      # pas un item n8n -> hors périmètre
        new = code[:last.start()] + "return [" + code[ob:end + 1] + "];"
        if "jsCode" in p:
            p["jsCode"] = new
        else:
            p["code"] = new
        nfix += 1
    return nfix


# FAMILLES DE SERVICES ÉQUIVALENTS : si le compte du service demandé N'EXISTE PAS chez
# l'utilisateur mais qu'un équivalent EST connecté, on substitue le nœud (l'analyse des
# credentials décide de ce qu'on utilise — demande Loeis 16/07 : « Gemini à la place de
# ChatGPT, Google Sheets à la place d'Excel »). v1 : famille des sous-nœuds LLM chat,
# où la substitution est propre (mêmes options, seul le champ modèle diffère).
_LLM_CHAT_FAMILY = {
    "@n8n/n8n-nodes-langchain.lmChatOpenAi": "openAiApi",
    "@n8n/n8n-nodes-langchain.lmChatGoogleGemini": "googlePalmApi",
    "@n8n/n8n-nodes-langchain.lmChatAnthropic": "anthropicApi",
    "@n8n/n8n-nodes-langchain.lmChatMistralCloud": "mistralCloudApi",
}
_LLM_CHAT_DEFAULTS = {
    "@n8n/n8n-nodes-langchain.lmChatGoogleGemini": {"modelName": "models/gemini-3.6-flash"},
    "@n8n/n8n-nodes-langchain.lmChatOpenAi": {"model": {"__rl": True, "mode": "id",
                                                        "value": "gpt-4o-mini"}},
    "@n8n/n8n-nodes-langchain.lmChatAnthropic": {"model": {"__rl": True, "mode": "id",
                                                           "value": "claude-haiku-4-5-20251001"}},
}


def fix_service_substitution(wf: dict, available: dict) -> int:
    """Substitue les nœuds dont le CREDENTIAL n'existe pas chez l'utilisateur par le
    service ÉQUIVALENT connecté. `available` = {cred_type: {"id":..., "name":...}}.
    Déterministe ; ne touche à rien si le compte demandé existe."""
    if not available:
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        t = n.get("type") or ""
        need = _LLM_CHAT_FAMILY.get(t)
        if not need or need in available:
            continue
        target = next((tt for tt, ct in _LLM_CHAT_FAMILY.items()
                       if ct in available), None)
        if not target or target == t:
            continue
        old_opts = (n.get("parameters") or {}).get("options") or {}
        n["type"] = target
        n["typeVersion"] = 1
        n["parameters"] = dict(_LLM_CHAT_DEFAULTS.get(target) or {})
        if old_opts:
            n["parameters"]["options"] = old_opts
        cred_type = _LLM_CHAT_FAMILY[target]
        acc = available[cred_type]
        n["credentials"] = {cred_type: {"id": acc.get("id"), "name": acc.get("name")}}
        nfix += 1
    return nfix


def fix_ia_retry(wf: dict) -> int:
    """Les nœuds IA (agent, modèles chat, Gemini/OpenAI) subissent des 503/quota
    TRANSITOIRES (vu en réel : « Service unavailable » pendant une campagne). Sans
    retry, tout le workflow échoue pour un hoquet d'API. retryOnFail x3, 5 s."""
    nfix = 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if (("lmchat" in t or t.endswith(".agent") or t.endswith(".chainllm")
             or t.endswith(".googlegemini") or t.endswith(".openai"))
                and not n.get("retryOnFail")):
            n["retryOnFail"] = True
            n["maxTries"] = 3
            n["waitBetweenTries"] = 5000
            nfix += 1
    return nfix


def fix_agent_prompt_type(wf: dict) -> int:
    """Nœud Agent/Chain langchain avec un `text` REMPLI mais promptType != 'define' ->
    en mode auto (défaut), l'agent ignore text et cherche $json.chatInput -> « No prompt
    specified » à l'exécution (vu en réel, branche succès d'un workflow livré). Si text
    est rempli, l'intention est évidente : promptType='define'. 0 FP par construction."""
    nfix = 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not (t.endswith(".agent") or t.endswith(".chainllm")):
            continue
        p = n.setdefault("parameters", {})
        if str(p.get("text") or "").strip() and p.get("promptType") != "define":
            p["promptType"] = "define"
            nfix += 1
    return nfix


def fix_webhook_response_mode(wf: dict) -> int:
    """Webhook déclencheur SANS responseMode:'responseNode' alors que le workflow
    contient des nœuds respondToWebhook -> n8n refuse à l'exécution (« Unused Respond
    to Webhook node », HTTP 500, vu en réel sur les deux branches d'un workflow livré).
    Invisible à la barrière live (elle remplace le webhook par le sien). Réparation :
    poser responseMode='responseNode'. 0 FP par construction (n8n erre sinon)."""
    has_respond = any((n.get("type") or "").lower().endswith(".respondtowebhook")
                      for n in wf.get("nodes") or [])
    if not has_respond:
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        if (n.get("type") or "").lower().endswith(".webhook"):
            p = n.setdefault("parameters", {})
            if p.get("responseMode") != "responseNode":
                p["responseMode"] = "responseNode"
                nfix += 1
    return nfix


def fix_structural_dedup(wf: dict) -> int:
    """Réparation STRUCTURELLE déterministe (vu build #12 : le modèle émet le motif
    trouver-ou-créer en DOUBLE avec les mêmes noms -> n8n référence par nom : auto-boucle
    (« Feuille (id) 1 » branché sur lui-même) + nœud terminal orphelin -> workflow cassé).

    1. NOMS EN DOUBLE : on garde la PREMIÈRE occurrence (celle du flux principal, les
       copies arrivent après) et on retire les suivantes. Les connexions étant par nom,
       elles restent valides.
    2. AUTO-BOUCLES : un lien source==cible est retiré (boucle infinie sinon).
    3. ORPHELINS : un nœud sans AUCUNE entrée (hors déclencheurs) dont les paramètres
       référencent $('X'), où X existe et n'a AUCUNE sortie -> on branche X -> nœud
       (c'est le lien que la collision de noms a détruit). Conservateur : uniquement
       quand la cible est libre.
    Idempotent : sur un graphe sain, ne change rien."""
    nodes = wf.get("nodes") or []
    conns = wf.setdefault("connections", {})
    nfix = 0
    # 1) dédoublonnage par nom (garde la première occurrence)
    seen: set = set()
    kept = []
    for n in nodes:
        nm = n.get("name")
        if nm in seen:
            nfix += 1
            continue
        seen.add(nm)
        kept.append(n)
    if len(kept) != len(nodes):
        wf["nodes"] = nodes = kept
    # 2) auto-boucles
    for src, cc in conns.items():
        for o in (cc.get("main") or []):
            before = len(o or [])
            o[:] = [l for l in (o or []) if not (l and l.get("node") == src)]
            nfix += before - len(o)
    # 3) orphelins re-rattachés par référence $('X')
    incoming: set = set()
    for _src, cc in conns.items():
        for o in (cc.get("main") or []):
            for l in (o or []):
                if l:
                    incoming.add(l.get("node"))
    def _has_out(name):
        return any(l for o in (conns.get(name, {}).get("main") or [])
                   for l in (o or []))
    valid = {n.get("name") for n in nodes}
    for n in nodes:
        t = (n.get("type") or "").lower()
        nm = n.get("name")
        if nm in incoming or t.endswith("trigger") or t.endswith(".cron"):
            continue
        refs = re.findall(r"\$\(['\"]([^'\"]+)['\"]\)",
                          json.dumps(n.get("parameters") or {}, ensure_ascii=False))
        for r in refs:
            if r in valid and r != nm and not _has_out(r):
                conns.setdefault(r, {}).setdefault("main", [[]])
                if not conns[r]["main"]:
                    conns[r]["main"] = [[]]
                conns[r]["main"][0].append({"node": nm, "type": "main", "index": 0})
                incoming.add(nm)
                nfix += 1
                break
    return nfix


def fix_read_masquerade(wf: dict) -> int:
    """'Lire X' qui est en réalité une CRÉATION de spreadsheet (resource:spreadsheet,
    operation absente = create par défaut) -> la dédup lit les MÉTADONNÉES du Sheet créé
    au lieu des lignes : dédup morte, et un Sheet neuf s'accumule à chaque run. Le bug le
    plus récurrent du corpus (4 recettes RAG en quarantaine, builds #4-#11).

    Pourquoi le modèle le refait : une LECTURE exige un documentId qu'il n'a pas ; un
    create en renvoie un. La réparation lui donne la bonne réponse : une recherche Drive
    par NOM alimente une vraie lecture — le pendant lecture de fix_idempotent_storage.

    Chirurgie : prédécesseurs -> [recherche fileFolder par titre] -> [résolution id] ->
    le nœud devient une VRAIE lecture (documentId = id trouvé). Il GARDE son nom (les
    références $('...') des nœuds de dédup restent valides). continueOnFail +
    alwaysOutputData : au premier run (feuille pas encore créée) la lecture sort vide
    sans planter, la dédup saute proprement, la feuille naît en aval (motif gardé).
    Ne touche PAS un create gardé par IF (le « créer si absent » légitime du motif)."""
    nodes = wf["nodes"]
    conns = wf.setdefault("connections", {})
    names = {n.get("name") for n in nodes}

    def _if_guarded(name):
        for src, cc in conns.items():
            for o in (cc.get("main") or []):
                for l in (o or []):
                    if l and l.get("node") == name:
                        st = next((x for x in nodes if x.get("name") == src), {})
                        if (st.get("type") or "").lower().endswith(".if"):
                            return True
        return False

    nfix = 0
    for C in list(nodes):
        t = (C.get("type") or "").lower()
        p = C.get("parameters") or {}
        cname = C.get("name", "")
        if not (t.endswith(".googlesheets") and str(p.get("resource")) == "spreadsheet"
                and str(p.get("operation") or "create") == "create"
                and re.search(r"\b(lire|lecture|read|lis)\b", cname, re.I)):
            continue
        if _if_guarded(cname):
            continue
        title = str(p.get("title") or "").strip()
        if not title:
            continue
        _dyn = "{{" in title or title.startswith("=")
        _inner = title[1:] if title.startswith("=") else title
        qs = (f"=name = '{_inner}' and mimeType = "
              "'application/vnd.google-apps.spreadsheet' and trashed = false") if _dyn else (
              f"name = '{title}' and mimeType = "
              "'application/vnd.google-apps.spreadsheet' and trashed = false")
        k = nfix + 1
        s_name = f"Trouver feuille (lecture) {k}"
        r_name = f"Id feuille (lecture) {k}"
        while s_name in names or r_name in names:
            k += 1
            s_name = f"Trouver feuille (lecture) {k}"
            r_name = f"Id feuille (lecture) {k}"
        names.update({s_name, r_name})
        pos = C.get("position") or [0, 0]
        search = {
            "id": f"read-search-{nfix}", "name": s_name,
            "type": "n8n-nodes-base.googleDrive", "typeVersion": 3,
            "position": [pos[0] - 360, pos[1]], "alwaysOutputData": True,
            "parameters": {"resource": "fileFolder", "operation": "search",
                           "searchMethod": "query", "queryString": qs,
                           "returnAll": False, "limit": 1, "filter": {}, "options": {}},
        }
        # même compte Drive que les autres nœuds Drive du workflow, s'il y en a un
        for other in nodes:
            if ((other.get("type") or "").lower().endswith(".googledrive")
                    and other.get("credentials")):
                search["credentials"] = json.loads(json.dumps(other["credentials"]))
                break
        resolve = {
            "id": f"read-resolve-{nfix}", "name": r_name,
            "type": "n8n-nodes-base.code", "typeVersion": 2,
            "position": [pos[0] - 180, pos[1]],
            "parameters": {"jsCode":
                "const f = $input.all().map(i => i.json).find(j => j && j.id);\n"
                "return [{ json: { spreadsheetId: f ? f.id : '' } }];"},
        }
        # prédécesseurs de C -> recherche
        for pr, cc in conns.items():
            for o in (cc.get("main") or []):
                for l in (o or []):
                    if l and l.get("node") == cname:
                        l["node"] = s_name
        conns[s_name] = {"main": [[{"node": r_name, "type": "main", "index": 0}]]}
        # resolve -> C (qui garde ses connexions sortantes existantes)
        conns[r_name] = {"main": [[{"node": cname, "type": "main", "index": 0}]]}
        # C devient une VRAIE lecture (defaults n8n : resource sheet / operation read)
        C["parameters"] = {
            "documentId": {"__rl": True, "mode": "id",
                           "value": "={{ $json.spreadsheetId }}"},
            "sheetName": {"__rl": True, "mode": "id", "value": "gid=0"},
            "options": {},
        }
        C["alwaysOutputData"] = True
        C["continueOnFail"] = True
        idx = nodes.index(C)
        nodes[idx:idx] = [search, resolve]
        nfix += 1
    return nfix


def _exclusive_if_feeds(wf: dict, merge_name: str) -> bool:
    """Vrai si les entrées du merge descendent des DEUX branches du même IF (branches
    EXCLUSIVES : un item passe par l'une OU l'autre). Les recombiner exige 'append' —
    'combine' apparie/croise des items DIFFÉRENTS (contacts mélangés, impairs jetés)."""
    conns = wf.get("connections") or {}
    types = {n.get("name"): (n.get("type") or "").lower() for n in wf.get("nodes") or []}
    rev: dict = {}
    for src, cc in conns.items():
        for oi, outputs in enumerate(cc.get("main") or []):
            for link in (outputs or []):
                if link:
                    rev.setdefault(link.get("node"), []).append((src, oi))

    def _trace(node, hops=6):
        cur = node
        for _ in range(hops):
            preds = rev.get(cur) or []
            if len(preds) != 1:
                return None
            p, oi = preds[0]
            if types.get(p, "").endswith(".if"):
                return (p, oi)
            cur = p
        return None

    origins = []
    for src, _oi in rev.get(merge_name) or []:
        if types.get(src, "").endswith(".if"):
            o = None
            # entrée branchée DIRECTEMENT sur l'IF : l'index de sortie est celui du lien
            for s, cc in conns.items():
                if s != src:
                    continue
                for oi2, outputs in enumerate(cc.get("main") or []):
                    for link in (outputs or []):
                        if link and link.get("node") == merge_name:
                            o = (src, oi2)
            origins.append(o)
        else:
            origins.append(_trace(src))
    seen: dict = {}
    for o in origins:
        if not o:
            continue
        ifname, oi = o
        if ifname in seen and seen[ifname] != oi:
            return True
        seen[ifname] = oi
    return False


def fix_merge_recombine(wf: dict) -> int:
    """Recombinaison de branches ratée -> mode 'append'. Deux classes (toutes vues sur
    de vrais builds) : (1) 'chooseBranch' avec >=2 entrées (jette tout sauf une) ;
    (2) 'combine' (positionnel ou combineAll = produit cartésien) alimenté par les deux
    branches EXCLUSIVES d'un même IF (mélange des items différents, impairs perdus)."""
    conns = wf.get("connections") or {}

    def _inc(name):
        c = 0
        for _src, cc in conns.items():
            for o in (cc.get("main") or []):
                for link in (o or []):
                    if link and link.get("node") == name:
                        c += 1
        return c

    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".merge"):
            continue
        p = n.setdefault("parameters", {})
        mode = str(p.get("mode"))
        name = n.get("name", "")
        hit = (mode == "chooseBranch" and _inc(name) >= 2) or \
              (mode == "combine" and _exclusive_if_feeds(wf, name))
        if hit:
            n["parameters"] = {"mode": "append"}
            nfix += 1
    return nfix


if __name__ == "__main__":
    import sys
    wf = json.load(open(sys.argv[1]))
    n = fix_idempotent_storage(wf)
    json.dump(wf, open(sys.argv[2], "w"), ensure_ascii=False, indent=1)
    print(f"{n} nœud(s) create rendu(s) idempotent(s) -> {sys.argv[2]}")


def fix_sheets_append_schema(wf: dict) -> int:
    """googleSheets append/update en mode 'defineBelow' SANS schema -> n8n leve
    « Could not get parameter » ; et un schema figE peut desynchroniser (« Column names
    were updated »). Bascule en 'autoMapInputData' : n8n lit les en-tetes en direct et
    mappe les champs de l'item par nom (l'item porte deja exactement les bonnes cles).
    Deterministe."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".googlesheets"):
            continue
        p = n.get("parameters") or {}
        if str(p.get("operation")) not in ("append", "update", "appendOrUpdate"):
            continue
        cols = p.get("columns")
        if not isinstance(cols, dict):
            # columns ABSENT -> n8n lève « Could not get parameter » à l'exécution
            # (vu en réel, fiche emploi). Même remède : mappage automatique.
            p["columns"] = {"mappingMode": "autoMapInputData", "matchingColumns": []}
            nfix += 1
            continue
        if cols.get("mappingMode") == "defineBelow":
            p["columns"] = {"mappingMode": "autoMapInputData",
                            "matchingColumns": cols.get("matchingColumns") or []}
            nfix += 1
    return nfix


def fix_notion_database_page(wf: dict) -> int:
    """Notion « créer une page de base » écrit avec une forme INVENTÉE (vu campagne p06 :
    refus d'activation n8n). Le node réel (schéma + 9k templates du marché) veut :
    resource='databasePage', operation='create', databaseId en resourceLocator
    {'__rl':true,'mode':'id'|'url','value':...} et les champs dans
    propertiesUi.propertyValues [{key:'Nom|type', textValue:...}] — PAS la forme
    'columns' de Google Sheets que le modèle recopie.

    Réparations (déterministes, uniquement si la forme est fausse) :
    - resource 'database'+'createPage' (forme legacy) -> databasePage/create ;
    - databaseId en chaîne nue -> enveloppé en resourceLocator (mode url si http) ;
    - 'columns' à la Sheets -> title + propertiesUi (texte ; le type précis des
      propriétés dépend de la base Notion choisie au déploiement).
    Idempotent : une forme déjà correcte n'est jamais touchée."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".notion"):
            continue
        p = n.setdefault("parameters", {})
        res, op = str(p.get("resource") or ""), str(p.get("operation") or "")
        touched = False
        if (res, op) == ("database", "createPage") or \
                (res == "databasePage" and op == "createPage"):
            p["resource"], p["operation"] = "databasePage", "create"
            touched = True
        # opération ABSENTE : n8n prend le défaut du resource (create pour databasePage)
        # — même motif masqué que « Lire-as-create » (vu p06 : ni operation, ni forme)
        if p.get("resource") == "databasePage" and not p.get("operation"):
            p["operation"] = "create"
            touched = True
        if p.get("resource") != "databasePage" or p.get("operation") != "create":
            continue
        dbid = p.get("databaseId")
        if not isinstance(dbid, dict):
            v = str(dbid or "")
            p["databaseId"] = {"__rl": True,
                               "mode": "url" if v.startswith("http") else "id",
                               "value": v}
            touched = True
        cols = p.pop("columns", None)
        if isinstance(cols, dict):
            data = ((cols.get("value") or {}).get("data")
                    if isinstance(cols.get("value"), dict) else None) or {}
            schema = ((cols.get("value") or {}).get("schema")
                      if isinstance(cols.get("value"), dict) else None) or []
            types = {s.get("id"): s.get("type") for s in schema if isinstance(s, dict)}
            pvals = []
            for k, v in data.items():
                if types.get(k) == "title" or k == "title":
                    p.setdefault("title", v)
                else:
                    pvals.append({"key": f"{k}|rich_text", "textValue": v})
            if pvals and not p.get("propertiesUi"):
                p["propertiesUi"] = {"propertyValues": pvals}
            touched = True
        if touched:
            nfix += 1
    return nfix


def fix_gmail_get(wf: dict) -> int:
    """Gmail operation=get écrit avec des paramètres INVENTÉS (vu campagne p08 : « Bad
    request - please check your parameters »). La forme prouvée par le marché (37×) :
    {operation:'get', messageId:'={{ $json.id }}', simple:false, options:{}} ; pour les
    pièces jointes : options.downloadAttachments=true (+ préfixe) — il n'existe AUCUN
    paramètre 'attachmentId' ni option 'dataPropertyAttachments'.

    Réparations (déterministes) : retire les paramètres étrangers à get (attachmentId,
    sendTo, filters — leur présence signale l'intention pièces jointes -> on branche le
    VRAI mécanisme downloadAttachments) ; messageId vide -> '={{ $json.id }}'.
    Idempotent : retraits + poses uniquement quand absent."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".gmail"):
            continue
        p = n.setdefault("parameters", {})
        if str(p.get("operation")) != "get" or \
                str(p.get("resource") or "message") != "message":
            continue
        touched = False
        opts = p.get("options") if isinstance(p.get("options"), dict) else {}
        if "attachmentId" in p:
            p.pop("attachmentId")
            opts["downloadAttachments"] = True
            touched = True
        if "dataPropertyAttachments" in opts:
            opts.pop("dataPropertyAttachments")
            opts["downloadAttachments"] = True
            opts.setdefault("dataPropertyAttachmentsPrefixName", "attachment_")
            touched = True
        for stray in ("sendTo", "filters"):
            if stray in p:
                p.pop(stray)
                touched = True
        if not str(p.get("messageId") or ""):
            p["messageId"] = "={{ $json.id }}"
            touched = True
        if touched:
            p["options"] = opts
            nfix += 1
    return nfix


def fix_source_resilience(wf: dict) -> int:
    """Sources réseau (httpRequest GET, flux RSS) : vu en réel (fiche emploi), UNE source
    externe en timeout un matin -> le Merge attend son entrée -> AUCUN email ce jour-là.
    Durcissement : retry ×3/5s sur toute source GET ; et pour une source qui alimente un
    Merge multi-entrées, onError='continueRegularOutput' — la fiche part avec les sources
    disponibles au lieu de mourir avec la source morte. Additif : ne change jamais le
    chemin heureux. Idempotent (pose uniquement si absent)."""
    conns = wf.get("connections") or {}
    merge_names = {n.get("name") for n in wf.get("nodes") or []
                   if (n.get("type") or "").lower().endswith(".merge")}
    into_merge: dict = {}
    for s, cc in conns.items():
        for outs in (cc.get("main") or []):
            for l in (outs or []):
                if l and l.get("node") in merge_names:
                    into_merge.setdefault(l["node"], set()).add(s)
    multi = {m for m, srcs in into_merge.items() if len(srcs) >= 2}
    feeds_multi = {s for s, cc in conns.items()
                   for outs in (cc.get("main") or []) for l in (outs or [])
                   if l and l.get("node") in multi}
    nfix = 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not (t.endswith(".httprequest") or t.endswith(".rssfeedread")):
            continue
        p = n.get("parameters") or {}
        if t.endswith(".httprequest") and \
                str(p.get("method") or "GET").upper() != "GET":
            continue    # jamais de retry aveugle sur un POST (double-création)
        touched = False
        if not n.get("retryOnFail"):
            n["retryOnFail"] = True
            n["maxTries"] = 3
            n["waitBetweenTries"] = 5000
            touched = True
        if n.get("name") in feeds_multi and not n.get("onError"):
            n["onError"] = "continueRegularOutput"
            touched = True
        nfix += touched
    return nfix


def fix_idem_batch_carry(wf: dict) -> int:
    """Motif trouver-ou-créer sur un FLUX MULTI-ITEMS : le nœud « Id feuille » du motif
    ne transporte que le PREMIER item source (.first()) -> toutes les autres lignes sont
    perdues (vu en réel : fiche emploi, 1 offre écrite au lieu de N). On insère après le
    merge du motif un nœud de RECOMBINAISON qui ré-émet TOUS les items source avec l'id
    de feuille, et on borne le create à UNE exécution (executeOnce) pour que la branche
    « créer » ne fabrique pas N feuilles.

    Périmètre : flux à déclencheur programmé/cron (batch par nature). Les flux webhook
    (un item par appel, motif prouvé tel quel) ne sont pas touchés. Idempotent
    (signature idem-recombine)."""
    import re as _re
    nodes = wf.get("nodes") or []
    conns = wf.get("connections") or {}
    types = [(n.get("type") or "").lower() for n in nodes]
    if any(t.endswith(".webhook") for t in types) or \
            not any("scheduletrigger" in t or "crontrigger" in t for t in types):
        return 0
    byname = {n.get("name"): n for n in nodes}

    def _succs(name):
        return [l["node"] for outs in (conns.get(name, {}).get("main") or [])
                for l in (outs or []) if l]

    nfix = 0
    for R in list(nodes):
        if not (R.get("type") or "").lower().endswith(".code"):
            continue
        code = str((R.get("parameters") or {}).get("jsCode") or "")
        if "spreadsheetId: f ? f.id" not in code:
            continue    # pas la signature du motif
        m = _re.search(r"\$\('([^']+)'\)\.first\(\)\.json", code)
        pred = m.group(1) if m else None
        if not pred or pred not in byname:
            continue    # pas de source amont à recombiner
        ifn = next((s for s in _succs(R["name"])
                    if (byname.get(s, {}).get("type") or "").lower().endswith(".if")), None)
        if not ifn:
            continue
        outs = conns.get(ifn, {}).get("main") or []
        t_true = [l["node"] for l in (outs[0] or [])] if len(outs) > 0 else []
        t_false = [l["node"] for l in (outs[1] or [])] if len(outs) > 1 else []
        mergen = next((x for x in t_true
                       if (byname.get(x, {}).get("type") or "").lower().endswith(".merge")), None)
        create = next((x for x in t_false
                       if (byname.get(x, {}).get("type") or "").lower().endswith(".googlesheets")), None)
        if not mergen:
            continue
        _rc_done = [s for s in _succs(mergen)
                    if str(byname.get(s, {}).get("id", "")).startswith("idem-recombine")]
        if _rc_done:
            # déjà recombiné : on s'assure seulement que les références aval sont
            # reciblées (artefact guéri par une version antérieure du réparateur)
            _retarget_merge_refs(nodes, mergen, _rc_done[0])
            continue
        if create and not byname[create].get("executeOnce"):
            byname[create]["executeOnce"] = True
        names = {n.get("name") for n in nodes}
        k = 1
        while f"Recombiner items {k}" in names:
            k += 1
        rc_name = f"Recombiner items {k}"
        pos = byname[mergen].get("position") or [0, 0]
        rc = {"id": f"idem-recombine-{k}", "name": rc_name,
              "type": "n8n-nodes-base.code", "typeVersion": 2,
              "position": [pos[0] + 200, pos[1]],
              "parameters": {"jsCode":
                  "const idj = $input.all().map(i => i.json)"
                  ".find(j => j && (j.spreadsheetId || j.id)) || {};\n"
                  "const sid = idj.spreadsheetId || idj.id || '';\n"
                  "const surl = sid ? ('https://docs.google.com/spreadsheets/d/' + sid) : '';\n"
                  f"let srcs = [];\ntry {{ srcs = $('{pred}').all()"
                  ".map(i => i.json); } catch(e) {}\n"
                  "if (!srcs.length) srcs = [{}];\n"
                  "return srcs.map(s => ({ json: { ...s, spreadsheetId: sid, "
                  "spreadsheetUrl: surl } }));"}}
        old_out = conns.get(mergen, {}).get("main") or [[]]
        conns[mergen] = {"main": [[{"node": rc_name, "type": "main", "index": 0}]]}
        conns[rc_name] = {"main": old_out}
        nodes.insert(nodes.index(byname[mergen]) + 1, rc)
        byname[rc_name] = rc
        _retarget_merge_refs(nodes, mergen, rc_name)
        nfix += 1
    return nfix


def _retarget_merge_refs(nodes: list, mergen: str, rc_name: str) -> None:
    """Les références aval $('merge du motif') peuvent tomber sur l'item SANS id (branche
    create : le merge émet l'item fantôme puis l'item créé — vu en réel : « Can not get
    sheet with a value of 'undefined' »). Le nœud Recombiner garantit l'id sur CHAQUE
    item -> on recible les références dessus. Remplacement de chaîne : idempotent."""
    for n in nodes:
        if n.get("name") == rc_name:
            continue
        blob = json.dumps(n.get("parameters") or {}, ensure_ascii=False)
        if f"$('{mergen}')" in blob or f'$("{mergen}")' in blob:
            blob = blob.replace(f"$('{mergen}')", f"$('{rc_name}')").replace(
                f'$("{mergen}")', f"$('{rc_name}')")
            n["parameters"] = json.loads(blob)


# familles TABLEUR et EMAIL : traduction de paramètres VÉRIFIÉE champ par champ
# (schémas réels des deux nœuds). On ne traduit que les opérations dont le mappage
# est sans ambiguïté — le reste n'est PAS touché (signalé « compte à connecter »).
_OUTLOOK_TO_GMAIL = {
    # microsoftOutlook send -> gmail send : mappage 1-à-1 des champs
    "subject": "subject", "bodyContent": "message", "toRecipients": "sendTo",
}


def fix_mail_substitution(wf: dict, available: dict) -> int:
    """Outlook demandé mais SEUL Gmail est connecté -> le nœud d'ENVOI est traduit
    (send uniquement : subject/bodyContent/toRecipients -> subject/message/sendTo,
    corps HTML par défaut des deux côtés). Les autres opérations Outlook (lecture,
    dossiers, calendrier) ne sont PAS traduites — mappage non trivial, on signale.
    Déterministe, idempotent (ne touche rien si le compte Outlook existe)."""
    if not available or "gmailOAuth2" not in available:
        return 0
    if "microsoftOutlookOAuth2Api" in available:
        return 0    # l'utilisateur A Outlook : on respecte son choix
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").endswith(".microsoftOutlook"):
            continue
        p = n.get("parameters") or {}
        res = str(p.get("resource") or "message")
        op = str(p.get("operation") or "send")
        if res != "message" or op != "send":
            continue    # seul l'envoi a un mappage sûr
        q = {}
        for src_k, dst_k in _OUTLOOK_TO_GMAIL.items():
            v = p.get(src_k)
            if isinstance(v, dict):     # toRecipients peut être une collection
                v = ", ".join(str(x.get("emailAddress", {}).get("address", x))
                              if isinstance(x, dict) else str(x)
                              for x in (v.get("recipients") or [])) or None
            if v:
                q[dst_k] = v
        if not q.get("sendTo") and not q.get("subject"):
            continue    # rien d'exploitable : ne pas fabriquer un envoi vide
        acc = available["gmailOAuth2"]
        n["type"] = "n8n-nodes-base.gmail"
        n["typeVersion"] = 2
        n["parameters"] = {"sendTo": q.get("sendTo", ""),
                           "subject": q.get("subject", ""),
                           "message": q.get("message", ""), "options": {}}
        n["credentials"] = {"gmailOAuth2": {"id": acc.get("id"),
                                            "name": acc.get("name")}}
        nfix += 1
    return nfix


def fix_sheet_substitution(wf: dict, available: dict) -> int:
    """Excel (Microsoft 365) demandé mais SEUL Google Sheets est connecté -> les
    nœuds d'AJOUT DE LIGNES sont traduits en googleSheets append (mappage sûr :
    autoMapInputData, feuille par défaut ; le classeur cible reste un choix client
    -> documentId vide, signalé au déploiement). Lecture/mise à jour Excel : pas de
    mappage sûr, on ne touche pas. Déterministe, idempotent."""
    if not available or "googleSheetsOAuth2Api" not in available:
        return 0
    if any(k.startswith("microsoftExcel") for k in available):
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").endswith(".microsoftExcel"):
            continue
        p = n.get("parameters") or {}
        op = str(p.get("operation") or "")
        if op not in ("append", "addRow", "upsert"):
            continue
        acc = available["googleSheetsOAuth2Api"]
        n["type"] = "n8n-nodes-base.googleSheets"
        n["typeVersion"] = 4.7
        n["parameters"] = {"operation": "append",
                           "documentId": {"__rl": True, "mode": "id", "value": ""},
                           "sheetName": {"__rl": True, "mode": "id", "value": "gid=0"},
                           "columns": {"mappingMode": "autoMapInputData",
                                       "matchingColumns": []},
                           "options": {}}
        n["credentials"] = {"googleSheetsOAuth2Api": {"id": acc.get("id"),
                                                      "name": acc.get("name")}}
        nfix += 1
    return nfix


CURRENT_GEMINI_MODEL = "models/gemini-3.6-flash"
_RETIRED_GEMINI_MODELS = {
    "gemini-flash-latest", "models/gemini-flash-latest",
    "gemini-2.5-flash", "models/gemini-2.5-flash",
}


def fix_gemini_model_id(wf: dict) -> int:
    """Replace invalid or retired Gemini IDs with a stable production model.

    The former ``gemini-flash-latest`` alias resolved to the unavailable
    ``gemini-2.5-flash`` for some n8n credentials in August 2026.  Both the regular
    Gemini node (``modelId``) and the LangChain chat-model node (``modelName``) are
    covered.  Older generated chat nodes also used the non-existent ``model`` field;
    that alias is migrated instead of being left to n8n's retired default. Explicit
    supported ``models/...`` IDs remain untouched.
    """
    nfix = 0
    for n in wf.get("nodes") or []:
        node_type = str(n.get("type") or "")
        if node_type.endswith(".googleGemini"):
            field = "modelId"
        elif node_type.endswith(".lmChatGoogleGemini"):
            field = "modelName"
        else:
            continue
        p = n.setdefault("parameters", {})
        legacy = p.get("model") if field == "modelName" else None
        mid = p.get(field, legacy)
        val = mid.get("value") if isinstance(mid, dict) else mid
        s = str(val or "")
        if s.startswith("={{"):
            continue
        invalid = not s.startswith("models/")
        wrong_field = field == "modelName" and "model" in p
        if not wrong_field and not invalid and s not in _RETIRED_GEMINI_MODELS:
            continue
        model = CURRENT_GEMINI_MODEL if invalid or s in _RETIRED_GEMINI_MODELS else s
        if field == "modelName":
            # The live n8n schema uses a plain options value, not a resource locator.
            p.pop("model", None)
            p[field] = model
            if float(n.get("typeVersion") or 0) < 1.1:
                n["typeVersion"] = 1.1
        elif isinstance(mid, dict):
            mid["value"] = model
        else:
            p[field] = {"__rl": True, "mode": "id", "value": model}
        nfix += 1
    return nfix


def fix_native_parameter_aliases(wf: dict) -> int:
    """Normalize proven n8n native-node parameter aliases and output shapes."""
    nfix = 0
    hubspot_result = re.compile(
        r"\$\((?P<quote>['\"])(?P<node>[^'\"]+)(?P=quote)\)"
        r"\.(?:item|first\(\))\.json\.results\[0\]\.id"
    )
    for node in wf.get("nodes") or []:
        node_type = str(node.get("type") or "").lower()
        params = node.setdefault("parameters", {})
        if node_type.endswith(".airtable"):
            airtable_changed = False
            if "base" not in params and "baseId" in params:
                params["base"] = params.pop("baseId")
                nfix += 1
                airtable_changed = True
            if "base" not in params and "application" in params:
                params["base"] = params.pop("application")
                nfix += 1
                airtable_changed = True
            if "table" not in params and "tableName" in params:
                params["table"] = params.pop("tableName")
                nfix += 1
                airtable_changed = True
            for field in ("base", "table"):
                value = params.get(field)
                if not isinstance(value, dict):
                    params[field] = {"__rl": True, "mode": "list", "value": value or ""}
                    nfix += 1
                    airtable_changed = True
            operation = str(params.get("operation") or "")
            fields = params.pop("fields", None)
            if isinstance(fields, dict) and operation in {"create", "update", "upsert"}:
                values = dict(fields)
                matching = []
                if operation in {"update", "upsert"} and params.get("id"):
                    values.setdefault("id", params.pop("id"))
                    matching = ["id"]
                params["columns"] = {
                    "value": values,
                    "schema": [],
                    "mappingMode": "defineBelow",
                    "matchingColumns": matching,
                    "attemptToConvertTypes": False,
                    "convertFieldsToString": False,
                }
                nfix += 1
                airtable_changed = True
            if "resource" not in params:
                params["resource"] = "record"
                nfix += 1
                airtable_changed = True
            current_version = float(node.get("typeVersion") or 0)
            if current_version < 2.1:
                node["typeVersion"] = 2.1
                if not airtable_changed:
                    nfix += 1
        if (node_type.endswith(".hubspot")
                and str(params.get("resource") or "contact") == "contact"
                and str(params.get("operation") or "") == "get"):
            contact_id = params.get("contactId")
            value = contact_id.get("value") if isinstance(contact_id, dict) else contact_id
            if not isinstance(value, str):
                continue

            def direct_item(match):
                quote, source = match.group("quote"), match.group("node")
                return f"$({quote}{source}{quote}).first().json.id"

            fixed = hubspot_result.sub(direct_item, value)
            if fixed != value:
                if isinstance(contact_id, dict):
                    contact_id["value"] = fixed
                else:
                    params["contactId"] = fixed
                nfix += 1
    return nfix


def fix_gemini_pdf_binary_input(wf: dict) -> int:
    """Route a real Gmail PDF binary into Gemini's document analyzer.

    A recurring invoice failure used a Gemini text-message operation while the
    upstream Code node correctly exposed the PDF under ``binary.data``.  The prompt
    looked plausible, but Gemini never saw the document.  This repair is intentionally
    narrow: Gmail attachment workflow, binary-producing code, and a PDF/document prompt
    must all be present.
    """
    nodes = wf.get("nodes") or []
    # Deux formes réelles existent : un Code expose explicitement binary.data, ou le
    # nœud Gmail télécharge lui-même les pièces jointes. La seconde forme avait été
    # oubliée : un passage intermédiaire par Drive perd alors le binaire avant Gemini.
    attachment_nodes = [
        n for n in nodes
        if (n.get("type") or "").lower().endswith(".gmail")
        and bool(((n.get("parameters") or {}).get("options") or {}).get(
            "downloadAttachments"))
    ]
    has_gmail_attachment = any(
        (n.get("type") or "").lower().endswith(".gmailtrigger")
        and bool(((n.get("parameters") or {}).get("filters") or {}).get("hasAttachment"))
        for n in nodes
    )
    has_binary_code = any(
        (n.get("type") or "").lower().endswith(".code")
        and "binary" in str((n.get("parameters") or {}).get("jsCode") or "").lower()
        for n in nodes
    )
    if not attachment_nodes and not (has_gmail_attachment and has_binary_code):
        return 0

    nfix = 0
    for n in nodes:
        if not (n.get("type") or "").endswith(".googleGemini"):
            continue
        p = n.setdefault("parameters", {})
        if str(p.get("resource") or "text") != "text" \
                or str(p.get("operation") or "message") != "message":
            continue
        values = ((p.get("messages") or {}).get("values") or [])
        prompt = "\n".join(str(v.get("content") or "") for v in values
                           if isinstance(v, dict))
        if not any(word in prompt.lower() for word in ("pdf", "facture", "document")):
            continue
        mid = p.get("modelId")
        mid_value = mid.get("value") if isinstance(mid, dict) else mid
        model = str(mid_value or CURRENT_GEMINI_MODEL)
        n["parameters"] = {
            "resource": "document",
            "operation": "analyze",
            "modelId": {"__rl": True, "mode": "list", "value": model},
            "text": prompt or "Analyse ce document.",
            "inputType": "binary",
            "binaryPropertyName": "data",
            "simplify": True,
            "options": {},
        }
        # Le binaire ne doit pas traverser Drive (sa sortie ne le contient plus). On
        # branche Gemini directement sur le Gmail qui l'a téléchargé, tout en gardant
        # la branche Drive si elle sert aussi à archiver le PDF.
        if attachment_nodes:
            source = attachment_nodes[0]["name"]
            target = n.get("name")
            conns = wf.setdefault("connections", {})
            for src, cc in conns.items():
                if src == source:
                    continue
                for output in cc.get("main") or []:
                    output[:] = [link for link in output
                                 if not (link and link.get("node") == target)]
            links = conns.setdefault(source, {}).setdefault("main", [[]])
            if not links:
                links.append([])
            if not any(link and link.get("node") == target for link in links[0]):
                links[0].append({"node": target, "type": "main", "index": 0})
        nfix += 1
    return nfix


def fix_unprotected_code_reference(wf: dict) -> int:
    """Guard a simple cross-node Code reference against an unexecuted branch.

    ``$('Source').item`` throws when an IF branch did not execute ``Source``. A
    plain one-line assignment can be made safe without changing its happy-path value:
    return no item on the absent branch rather than crashing the whole workflow.
    """
    nfix = 0
    simple = re.compile(
        r"(?m)^(?P<indent>\s*)const\s+(?P<var>[A-Za-z_$][\w$]*)\s*=\s*"
        r"(?P<expr>\$\(['\"][^'\"]+['\"]\)\.(?:item|first)\.json)\s*;"
    )
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".code"):
            continue
        params = node.get("parameters") or {}
        key = "jsCode" if "jsCode" in params else "code"
        code = str(params.get(key) or "")
        if "try" in code or not simple.search(code):
            continue

        def guarded(m):
            indent, var, expr = m.group("indent"), m.group("var"), m.group("expr")
            return (f"{indent}let {var} = {{}};\n"
                    f"{indent}try {{ {var} = {expr} || {{}}; }} "
                    f"catch (e) {{ return []; }}")

        params[key] = simple.sub(guarded, code)
        nfix += 1
    return nfix


def fix_ambiguous_item_fallback(wf: dict) -> int:
    """Replace an ambiguous ``.item`` fallback after an indexed ``.all()`` lookup.

    n8n raises ``Multiple matches`` when ``.item`` cannot infer which upstream item
    belongs to the current one.  In the recurring generated pattern the preferred
    value is already selected by index; ``.first()`` is only a final fallback when
    that index is absent, so it is deterministic and preserves the intended data.
    """
    nfix = 0
    pattern = re.compile(
        r"(?P<all>\$\((?P<q>['\"])(?P<name>[^'\"]+)(?P=q)\)\.all\(\)\?\.\[index\]"
        r"\?\.json\s*\?\?\s*)"
        r"\$\((?P=q)(?P=name)(?P=q)\)\.item\?\.json"
    )
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".code"):
            continue
        params = node.get("parameters") or {}
        key = "jsCode" if "jsCode" in params else "code"
        code = str(params.get(key) or "")

        def unambiguous(match):
            quote, name = match.group("q"), match.group("name")
            return f"{match.group('all')}$({quote}{name}{quote}).first().json"

        fixed = pattern.sub(unambiguous, code)
        if fixed != code:
            params[key] = fixed
            nfix += 1
    return nfix


def fix_single_event_item_references(wf: dict) -> int:
    """Use ``.first()`` for named references in a proven single-event workflow.

    Webhook/form executions carry one business event, but branching and Merge nodes can
    make n8n's implicit item-linking ambiguous.  ``.item`` then raises ``Multiple
    matches`` even though the intended event is unique.  We abstain as soon as an
    explicit fan-out node exists. Code-node lookups are subsequently protected by the
    control-flow-aware default guard.
    """
    nodes = wf.get("nodes") or []
    types = [str(n.get("type") or "").lower() for n in nodes]
    if not any(t.endswith((".webhook", ".formtrigger", ".typeformtrigger")) for t in types):
        return 0
    if any(t.endswith((".splitout", ".splitinbatches", ".loopoveritems")) for t in types):
        return 0
    pattern = re.compile(r"(\$\(['\"][^'\"]+['\"]\))\.item\??\.json")

    def rewrite(value):
        if isinstance(value, str):
            return pattern.sub(r"\1.first().json", value)
        if isinstance(value, list):
            return [rewrite(v) for v in value]
        if isinstance(value, dict):
            return {k: rewrite(v) for k, v in value.items()}
        return value

    nfix = 0
    for node in nodes:
        params = node.get("parameters") or {}
        fixed = rewrite(params)
        if fixed != params:
            node["parameters"] = fixed
            nfix += 1
    return nfix


def fix_code_reference_default_guards(wf: dict) -> int:
    """Guard named-node lookups that already declare an empty-object fallback.

    ``?? {}`` does not protect against ``$('Branch')`` throwing when that branch never
    ran.  The generated code has already specified the desired fallback, so wrapping
    only that assignment in try/catch is semantics-preserving and deterministic.
    """
    nfix = 0
    assignment = re.compile(
        r"(?m)^(?P<indent>\s*)const\s+(?P<var>[A-Za-z_$][\w$]*)\s*=\s*"
        r"(?P<expr>[^\n;]*\$\(['\"][^'\"]+['\"]\)[^\n;]*\?\?\s*\{\})\s*;"
    )
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".code"):
            continue
        params = node.get("parameters") or {}
        key = "jsCode" if "jsCode" in params else "code"
        code = str(params.get(key) or "")

        def guarded(match):
            indent = match.group("indent")
            var = match.group("var")
            expr = match.group("expr")
            return (f"{indent}let {var} = {{}};\n"
                    f"{indent}try {{ {var} = ({expr}) || {{}}; }} "
                    f"catch (e) {{ {var} = {{}}; }}")

        fixed = assignment.sub(guarded, code)
        if fixed != code:
            params[key] = fixed
            nfix += 1
    return nfix


# variantes de credential d'un MÊME service : le générateur choisit parfois la
# variante OAuth quand le client a la variante token (vu build Pilotage : n8n
# refuse l'activation « Missing required credential » alors que le compte existe)
_CRED_VARIANTS = {
    "hubspotOAuth2Api": "hubspotAppToken",
    "hubspotAppToken": "hubspotOAuth2Api",
    "slackOAuth2Api": "slackApi",
    "airtableOAuth2Api": "airtableTokenApi",
}


def fix_cred_variant(wf: dict, available: dict) -> int:
    """Bascule un nœud vers la VARIANTE de credential que le client possède
    réellement (même service, autre mode d'auth). Déterministe, idempotent."""
    if not available:
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        p = n.get("parameters") or {}
        for ct in list((n.get("credentials") or {}).keys()):
            alt = _CRED_VARIANTS.get(ct)
            if ct in available or not alt or alt not in available:
                continue
            acc = available[alt]
            n["credentials"].pop(ct)
            n["credentials"][alt] = {"id": acc.get("id"), "name": acc.get("name")}
            if p.get("nodeCredentialType") == ct:
                p["nodeCredentialType"] = alt
            nfix += 1
    return nfix


def fix_search_always_output(wf: dict) -> int:
    """Recherche Drive écrite PAR LE MODÈLE (motif trouver-ou-créer imité) sans
    alwaysOutputData : au premier run (rien trouvé), zéro item -> le IF ne tourne
    jamais -> la branche entière est morte, la création n'a jamais lieu (vu build
    « Poste de Pilotage » : jour 1 = tout le flux stockage mort). Toute recherche
    fileFolder qui alimente un IF doit émettre même vide. Inoffensif sinon."""
    conns = wf.get("connections") or {}
    types = {n.get("name"): (n.get("type") or "").lower()
             for n in wf.get("nodes") or []}
    nfix = 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        p = n.get("parameters") or {}
        if not t.endswith(".googledrive"):
            continue
        is_search = (str(p.get("resource")).lower() == "filefolder"
                     or "queryString" in p or "searchMethod" in p)
        if not is_search:
            continue
        touched = False
        if not n.get("alwaysOutputData"):
            n["alwaysOutputData"] = True
            touched = True
        # queryString SANS searchMethod='query' -> Drive reçoit une requête malformée
        # (« Bad request », vu Pilotage) ; et un '=' parasite sur une requête statique
        qs = p.get("queryString")
        if isinstance(qs, str) and qs:
            if str(qs).startswith("=") and "{{" not in qs:
                p["queryString"] = qs[1:]
                touched = True
            if p.get("searchMethod") != "query":
                p["searchMethod"] = "query"
                touched = True
        nfix += touched
    return nfix


# versions MAXIMALES connues par type (nos générateurs + squelettes certifiés).
# Un modèle qui invente v3 pour hubspot/calendar -> « Cannot read properties of
# undefined (reading 'execute') », workflow inexécutable (vu en réel, GLM-5.2).
_TV_MAX = {"hubspot": 2.1, "googlecalendar": 1.3, "googledrive": 3, "gmail": 2.2,
           "googlesheets": 4.7, "slack": 2.3, "httprequest": 4.4, "code": 2,
           "if": 2.3, "merge": 3.2, "webhook": 2.1, "scheduletrigger": 1.3,
           "respondtowebhook": 1.5, "set": 3.4, "googlegemini": 1, "agent": 3.1}


_TV_SEEN: dict | None = None


def _tv_max(s: str) -> float | None:
    """Version max PROUVÉE pour un type : max(table statique, versions vues dans
    les squelettes CERTIFIÉS). La bibliothèque a raison contre la table (4 faux
    positifs attrapés par la validation même de ce réparateur)."""
    global _TV_SEEN
    if _TV_SEEN is None:
        _TV_SEEN = {}
        try:
            import pathlib
            store = pathlib.Path(__file__).parent.parent / "data" / "skeletons.jsonl"
            for line in open(store):
                if not line.strip():
                    continue
                for n in (json.loads(line).get("workflow") or {}).get("nodes") or []:
                    k = (n.get("type") or "").lower().split(".")[-1]
                    v = n.get("typeVersion")
                    if isinstance(v, (int, float)):
                        _TV_SEEN[k] = max(_TV_SEEN.get(k, 0), v)
        except Exception:  # noqa: BLE001
            pass
    import pathlib
    sch = _TV_SEEN.get("__schemas__")
    if sch is None:
        sch = {}
        try:
            sj = json.load(open(pathlib.Path(__file__).parent / "schemas.json"))
            for tt, v in sj.items():
                k2 = tt.lower().split(".")[-1]
                tv = v.get("typeVersion") if isinstance(v, dict) else None
                if isinstance(tv, list):
                    tv = max(tv)
                if isinstance(tv, (int, float)):
                    sch[k2] = max(sch.get(k2, 0), tv)
        except Exception:  # noqa: BLE001
            pass
        _TV_SEEN["__schemas__"] = sch
    # schemas.json = AUTORITÉ (à jour), squelettes + table = compléments
    vals = [x for x in (_TV_MAX.get(s), _TV_SEEN.get(s), sch.get(s))
            if isinstance(x, (int, float))]
    return max(vals) if vals else None


def fix_model_agnostic_structure(wf: dict) -> int:
    """Cinq tueurs indépendants du modèle générateur (vus au banc réel) :
    1. typeVersion au-delà du réel -> bridée à la version prouvée ;
    2. liens sur une 2e sortie d'un déclencheur mono-sortie -> rabattus en sortie 0 ;
    3. racine orpheline (aucune entrée, pas un déclencheur) -> raccordée au trigger ;
    4. Google Sheets ``operation:create`` sans ressource -> spreadsheet ;
    5. Google Sheets ``operation:read`` sur la ressource document -> sheet.

    Le dernier point a été observé sur le retour WooCommerce : n8n refuse
    l'activation avant même l'exécution quand ce champ requis est omis. Il est
    sûr uniquement lorsque ``resource`` est ABSENT, sans écraser une ressource
    explicitement choisie par le workflow.
    """
    nfix = 0
    conns = wf.setdefault("connections", {})
    trig = None
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        s = t.split(".")[-1]
        mx = _tv_max(s)
        if mx and isinstance(n.get("typeVersion"), (int, float)) \
                and n["typeVersion"] > mx:
            n["typeVersion"] = mx
            nfix += 1
        # Le schéma n8n 4.7 requiert resource=spreadsheet pour créer un classeur.
        # Sans cette clé le node semble complet au lint de surface mais n8n le refuse
        # à l'activation (« Missing or invalid required parameters »).
        p = n.setdefault("parameters", {})
        if (s == "googlesheets" and str(p.get("operation")).lower() == "create"
                and p.get("resource") is None):
            p["resource"] = "spreadsheet"
            nfix += 1
        # ``read`` est une opération de « Sheet Within Document », jamais de
        # « Document » : cette combinaison échoue en n8n 2.x par undefined.execute.
        if (s == "googlesheets" and str(p.get("operation")).lower() == "read"
                and str(p.get("resource")).lower() == "spreadsheet"):
            p["resource"] = "sheet"
            nfix += 1
        if "trigger" in t or s == "webhook":
            trig = trig or n.get("name")
    for src, cc in conns.items():
        st = (next((n.get("type") for n in wf["nodes"]
                    if n.get("name") == src), "") or "").lower()
        outs = cc.get("main") or []
        if ("trigger" in st or st.endswith(".webhook")) and len(outs) > 1:
            merged = [l for arr in outs for l in (arr or []) if l]
            cc["main"] = [merged]
            nfix += 1
    has_in = {l["node"] for c in conns.values() for arr in (c.get("main") or [])
              for l in (arr or []) if l}
    subn = {s for s, c in conns.items() for ct in c if ct != "main"}
    for n in wf.get("nodes") or []:
        nm, t = n.get("name"), (n.get("type") or "").lower()
        if (nm not in has_in and "trigger" not in t and not t.endswith(".webhook")
                and nm not in subn and nm != trig and trig and conns.get(nm)):
            conns.setdefault(trig, {}).setdefault("main", [[]])
            conns[trig]["main"][0].append({"node": nm, "type": "main", "index": 0})
            nfix += 1
    return nfix


def fix_drive_download_binary_text(wf: dict) -> int:
    """Read a downloaded Drive file through n8n's binary-data helper.

    ``googleDrive:file/download`` keeps the file body in ``item.binary``. A generated
    downstream Code node that decodes ``item.data`` therefore silently supplies an
    empty policy to the agent while still returning a green execution. Even the
    binary metadata can omit the base64 payload when n8n uses filesystem storage,
    so ``this.helpers.getBinaryDataBuffer`` is the only portable reader. Restrict
    the repair to direct download -> Code edges and a policy-text decode expression.
    """
    nodes = wf.get("nodes") or []
    by_name = {node.get("name"): node for node in nodes}
    download_names = {
        node.get("name")
        for node in nodes
        if (node.get("type") or "").lower().endswith(".googledrive")
        and str((node.get("parameters") or {}).get("resource")) == "file"
        and str((node.get("parameters") or {}).get("operation")) == "download"
    }
    if not download_names:
        return 0
    direct_targets = set()
    for source, outputs in (wf.get("connections") or {}).items():
        if source not in download_names:
            continue
        for branch in (outputs.get("main") or []):
            for link in branch or []:
                if link and link.get("node"):
                    direct_targets.add(link["node"])
    nfix = 0
    pattern = re.compile(
        r"Buffer\.from\([^\n;]+\)\.toString\(\s*(['\"])utf-?8\1\s*\)"
    )
    for name in direct_targets:
        node = by_name.get(name) or {}
        if not (node.get("type") or "").lower().endswith(".code"):
            continue
        params = node.get("parameters") or {}
        code = str(params.get("jsCode") or "")
        if "getBinaryDataBuffer" in code:
            continue
        # A Code node that loops over items must read the corresponding binary item;
        # a one-item node uses index 0. Both forms are valid n8n Code-node APIs.
        index = "i" if re.search(r"for\s*\(\s*let\s+i\s*=", code) else "0"
        replacement = (
            f"(await this.helpers.getBinaryDataBuffer({index}, "
            "Object.keys(item.binary || {})[0] || 'data')).toString('utf8')"
        )
        fixed, count = pattern.subn(replacement, code, count=1)
        if count:
            params["jsCode"] = fixed
            nfix += 1
    return nfix


_GEMINI_MARKDOWN_PARSER = """/* fluxo:markdown-ai-parser */
const responses = $input.all();
const out = [];
const first = (text, patterns, fallback = '') => {
  for (const pattern of patterns) {
    const match = String(text).match(pattern);
    if (match?.[1]) return String(match[1]).trim().replace(/[*`]/g, '');
  }
  return fallback;
};
for (const response of responses) {
  const json = response?.json ?? {};
  const raw = json?.content?.parts?.[0]?.text ?? json?.message?.content ?? json?.text ?? '';
  let parsed = {};
  try {
    const match = String(raw).match(/\\{[\\s\\S]*\\}/);
    parsed = match ? JSON.parse(match[0]) : {};
  } catch (_) { parsed = {}; }
  const decision = parsed.decision ?? first(raw, [/decision\\*{0,2}\\s*:\\s*\\*{0,2}\\s*(approved|refused)/i]);
  const reasonSummary = parsed.reasonSummary ?? first(raw, [/reason(?:\\s+summary)?\\*{0,2}\\s*:\\s*\\*{0,2}([^\\n]+)/i]);
  const exceptionFlag = parsed.exceptionFlag ?? first(raw, [/exception(?:\\s+flag)?\\*{0,2}\\s*:\\s*\\*{0,2}\\s*(true|false)/i]);
  out.push({ json: { ...json, ...parsed, decision, reasonSummary, exceptionFlag } });
}
return out;"""


def fix_gemini_markdown_response_parser(wf: dict) -> int:
    """Parse a Gemini answer even when it is Markdown rather than strict JSON.

    Live validation showed Gemini returning labelled Markdown (``Decision: Refused``)
    despite the prompt requesting JSON.  A JSON-only Code node then propagated
    ``undefined`` into email and Slack.  This narrow repair recognises the generated
    Gemini response parser and replaces it with a JSON-first parser that also extracts
    the three contractual labels.  It never guesses absent values.
    """
    nfix = 0
    nodes = wf.get("nodes") or []

    def _downstream_requires_contract(name: str) -> bool:
        """True only when another node consumes this parser's standard fields."""
        needle = "$('" + name + "')"
        for other in nodes:
            blob = json.dumps(other.get("parameters") or {}, ensure_ascii=False)
            if needle in blob and any(
                f".json.{field}" in blob
                for field in ("decision", "reasonSummary", "exceptionFlag")
            ):
                return True
        return False

    for node in nodes:
        if not (node.get("type") or "").lower().endswith(".code"):
            continue
        params = node.get("parameters") or {}
        code = str(params.get("jsCode") or "")
        # A LangChain Agent conventionally returns its answer in ``.output``.  Its
        # parser can also offer ``content.parts`` as a fallback, but it is already
        # semantically tailored (lead scoring, routing, etc.) and must never be
        # replaced by this three-field Gemini repair.
        is_gemini_parser = (
            "content?.parts" in code and "JSON.parse" in code
            and ".output" not in code
            and _downstream_requires_contract(str(node.get("name") or ""))
        )
        if is_gemini_parser and "fluxo:markdown-ai-parser" not in code:
            params["jsCode"] = _GEMINI_MARKDOWN_PARSER
            nfix += 1
    return nfix


def _sheet_title_in_graph(wf: dict) -> str:
    """Titre du Sheet cible du graphe (nœud create spreadsheet), '' si dynamique/absent."""
    for n in wf.get("nodes") or []:
        p = n.get("parameters") or {}
        if ((n.get("type") or "").lower().endswith(".googlesheets")
                and str(p.get("resource")) == "spreadsheet"):
            t = str(p.get("title") or "")
            if t and "{{" not in t:
                return t
    return ""


def fix_drive_queryless_search(wf: dict) -> int:
    """Recherche Drive fileFolder SANS queryString (vu build GLM : returnAll sur tout le
    Drive -> le IF teste le premier fichier venu). On construit la requête depuis le
    titre du Sheet cible du graphe, on borne à 1, searchMethod=query, alwaysOutputData.
    Déterministe, idempotent (ne touche pas une recherche déjà requêtée)."""
    title = _sheet_title_in_graph(wf)
    nfix = 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not t.endswith(".googledrive"):
            continue
        p = n.setdefault("parameters", {})
        op = str(p.get("operation") or "").lower()
        if op in ("create", "upload", "createfromtext", "share", "delete", "move",
                  "copy", "download"):
            continue    # ce n'est PAS une recherche (vu FP : create dossier fileFolder)
        is_search = ((str(p.get("resource")).lower() == "filefolder"
                      and op in ("", "search", "list"))
                     or "searchMethod" in p)
        if not is_search or str(p.get("queryString") or "").strip():
            continue
        if not title:
            continue    # pas de cible connue : on ne devine pas
        p["searchMethod"] = "query"
        p["queryString"] = (f"name = '{title}' and mimeType = "
                            "'application/vnd.google-apps.spreadsheet' and trashed = false")
        p["returnAll"] = False
        p["limit"] = 1
        n["alwaysOutputData"] = True
        nfix += 1
    return nfix


def fix_hubspot_v3_props(wf: dict) -> int:
    """Le générateur lit `.properties.CHAMP.value` (forme API HubSpot v1) alors que la
    v3 renvoie `.properties.CHAMP` plat -> valeurs vides silencieuses (vu build GLM).
    Corrigé dans les nœuds Code quand un nœud HubSpot est présent. Déterministe :
    le suffixe `.value` sur `properties.X` est TOUJOURS la vieille forme. Idempotent."""
    if not any((n.get("type") or "").lower().endswith(".hubspot")
               for n in wf.get("nodes") or []):
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        p = n.get("parameters") or {}
        for key in ("jsCode", "code"):
            c = p.get(key)
            if not isinstance(c, str) or "properties" not in c:
                continue
            c2 = re.sub(r"(\.properties(?:\?\.|\.)[A-Za-z_][A-Za-z0-9_]*)"
                        r"(?:\?\.|\.)value\b", r"\1", c)
            if c2 != c:
                p[key] = c2
                nfix += 1
    return nfix


def fix_sheet_named_tab(wf: dict) -> int:
    """googleSheets qui lit/écrit un onglet PAR NOM (sheetName mode 'name') alors que le
    graphe CRÉE un classeur neuf (l'onglet nommé n'existe pas -> « sheet not found »).
    On rabat sur gid=0 (le 1er onglet existe toujours) — la forme des squelettes prouvés.
    Déclenché seulement si un create spreadsheet est présent. Déterministe, idempotent."""
    if not any(((n.get("type") or "").lower().endswith(".googlesheets")
                and str((n.get("parameters") or {}).get("resource")) == "spreadsheet")
               for n in wf.get("nodes") or []):
        return 0
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".googlesheets"):
            continue
        p = n.get("parameters") or {}
        if str(p.get("resource")) == "spreadsheet":
            continue
        sh = p.get("sheetName")
        if isinstance(sh, dict) and sh.get("mode") == "name" \
                and "{{" not in str(sh.get("value") or ""):
            sh["mode"] = "id"
            sh["value"] = "gid=0"
            nfix += 1
    return nfix


def fix_slack_empty_target(wf: dict) -> int:
    """Slack avec sélecteur 'user' VIDE (vu build GLM) -> n8n refuse l'activation de
    TOUT le workflow. On bascule sur 'channel' (cible naturelle d'un message d'alerte)
    que la réconciliation/le client remplit. Déterministe, idempotent."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".slack"):
            continue
        p = n.setdefault("parameters", {})
        if str(p.get("select")) != "user":
            continue
        u = p.get("user")
        empty = (not u) or (isinstance(u, dict) and not str(u.get("value") or "").strip())
        if not empty:
            continue
        p.pop("user", None)
        p["select"] = "channel"
        p["channelId"] = {"__rl": True, "mode": "id", "value": ""}
        nfix += 1
    return nfix


def fix_drive_search_method(wf: dict) -> int:
    """Recherche Drive où queryString contient une REQUÊTE (name = ... and mimeType ...)
    mais searchMethod='name' -> n8n attend un simple nom, « Bad request » (vu 4x au banc).
    Le contenu gagne : requête détectée => searchMethod='query'. Retire aussi le '='
    de tête si la chaîne ne contient aucune expression {{ }} (sinon n8n l'évalue).
    Déterministe, idempotent."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".googledrive"):
            continue
        p = n.get("parameters") or {}
        q = p.get("queryString")
        if not isinstance(q, str) or not q.strip():
            continue
        body = q[1:] if q.startswith("=") else q
        is_query = ("mimeType" in body) or re.search(r"\bname\s*=\s*'", body)
        # N'AGIR que si searchMethod vaut EXPLICITEMENT 'name' (le cas cassé au banc).
        # Absent = défaut query (des squelettes verts l'omettent) ; '=' de tête toléré
        # (prouvé inoffensif sur squelettes certifiés) — 3 FP attrapés par la validation.
        if not is_query or p.get("searchMethod") != "name":
            continue
        p["searchMethod"] = "query"
        nfix += 1
    return nfix


def fix_drive_folder_pdf_listing(wf: dict) -> int:
    """Replace a broken HTTP Drive listing with its native n8n equivalent.

    A generated document workflow used a folder id (={{ $json.id }}) as the
    HTTP URL, while its query clearly asked for PDF children of that folder. n8n
    therefore fails before extraction with "URL parameter must be a string".
    Google Drive's native search returns one file per item, so a following
    Split Out(files) becomes a pass-through Code node. The signature is
    deliberately narrow and the transform is idempotent.
    """
    nodes = wf.get("nodes") or []
    by_name = {node.get("name"): node for node in nodes}
    conns = wf.get("connections") or {}
    nfix = 0
    for node in nodes:
        if not (node.get("type") or "").lower().endswith(".httprequest"):
            continue
        p = node.get("parameters") or {}
        url = str(p.get("url") or "").replace(" ", "")
        blob = json.dumps(p.get("options") or {}, ensure_ascii=False).lower().replace(" ", "")
        is_folder_id_as_url = "$json.id" in url and not re.search(r"https?://", url)
        lists_pdf_children = "inparents" in blob and "application/pdf" in blob
        if not (is_folder_id_as_url and lists_pdf_children):
            continue
        node["type"] = "n8n-nodes-base.googleDrive"
        node["typeVersion"] = 3
        node["parameters"] = {
            "resource": "fileFolder", "operation": "search",
            "searchMethod": "query",
            "queryString": (
                '={{ "\'" + $json.id + "\' in parents and mimeType = '
                '\'application/pdf\' and trashed = false" }}'
            ),
            "returnAll": True, "filter": {}, "options": {},
        }
        nfix += 1
        # Native Drive search emits each PDF directly. Preserve the graph shape while
        # changing the old API response splitter into an explicit pass-through.
        for branch in conns.get(node.get("name"), {}).get("main") or []:
            for link in branch or []:
                child = by_name.get(link.get("node")) or {}
                cp = child.get("parameters") or {}
                if ((child.get("type") or "").lower().endswith(".splitout")
                        and str(cp.get("fieldToSplitOut")) == "files"):
                    child["type"] = "n8n-nodes-base.code"
                    child["typeVersion"] = 2
                    child["parameters"] = {"jsCode": "return $input.all();"}
                    child.pop("credentials", None)
                    nfix += 1
    return nfix


def fix_hubspot_search_method(wf: dict) -> int:
    """HubSpot CRM v3 search endpoints only accept POST, never GET.

    The generated document reconciliation sent a JSON search body to
    /crm/v3/objects/deals/search with GET, producing a live 405 before the
    comparison node. This is an API invariant, so rewriting the method is safe,
    general, and idempotent.
    """
    nfix = 0
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".httprequest"):
            continue
        p = node.get("parameters") or {}
        url = str(p.get("url") or "").lower()
        if ("api.hubapi.com/crm/v3/objects/" in url
                and "/search" in url
                and str(p.get("method") or "GET").upper() != "POST"):
            p["method"] = "POST"
            nfix += 1
    return nfix


def fix_schedule_interval(wf: dict) -> int:
    """scheduleTrigger avec combinaison illégale -> « Invalid interval », le workflow ne
    démarre jamais (vu 2x au banc) : field='hours' + hoursInterval multiple de 24, ou
    triggerAtMinute/Hour avec le mode horaire => réécrit en mode QUOTIDIEN équivalent.
    Déterministe (la combinaison est toujours invalide), idempotent."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".scheduletrigger"):
            continue
        rule = (n.get("parameters") or {}).get("rule") or {}
        for iv in rule.get("interval") or []:
            if not isinstance(iv, dict) or iv.get("field") != "hours":
                continue
            hi = iv.get("hoursInterval")
            has_at = "triggerAtMinute" in iv or "triggerAtHour" in iv
            if (isinstance(hi, (int, float)) and hi % 24 == 0) or has_at:
                new = {"field": "days", "daysInterval": max(1, int(hi // 24)) if
                       isinstance(hi, (int, float)) and hi >= 24 else 1}
                if "triggerAtHour" in iv:
                    new["triggerAtHour"] = iv["triggerAtHour"]
                if "triggerAtMinute" in iv:
                    new["triggerAtMinute"] = iv["triggerAtMinute"]
                iv.clear()
                iv.update(new)
                nfix += 1
    return nfix


_RECUR_MARKERS = ("chaque", "tous les", "toutes les", "quotidien", "hebdomadaire",
                  "matin", "soir", "lundi", "mardi", "mercredi", "jeudi", "vendredi",
                  "samedi", "dimanche", "à 7h", "à 8h", "à 9h", "daily", "every day",
                  "each morning", "toutes les heures", "par jour", "par semaine")


def fix_trigger_intent(wf: dict, ask: str) -> int:
    """Demande RÉCURRENTE (« chaque matin », « tous les lundis »...) mais déclencheur
    MANUEL (héritage des squelettes de démo du marketplace : 69/174 sont manuels) ->
    le workflow livré ne se déclencherait JAMAIS seul. Converti en scheduleTrigger
    quotidien 8h (le client ajuste l'heure au déploiement). Ne touche à rien si un
    déclencheur réel (schedule/webhook/polling) existe déjà. Déterministe, idempotent."""
    a = (ask or "").lower()
    if not any(m in a for m in _RECUR_MARKERS):
        return 0
    nodes = wf.get("nodes") or []
    types = [(n.get("type") or "").lower() for n in nodes]
    has_real = any(("trigger" in t and not t.endswith(".manualtrigger"))
                   or t.endswith(".cron") or t.endswith(".webhook") for t in types)
    if has_real:
        return 0
    nfix = 0
    for n in nodes:
        if (n.get("type") or "").lower().endswith(".manualtrigger"):
            n["type"] = "n8n-nodes-base.scheduleTrigger"
            n["typeVersion"] = 1.2
            n["parameters"] = {"rule": {"interval": [
                {"field": "days", "daysInterval": 1, "triggerAtHour": 8}]}}
            nfix += 1
    return nfix


def _resource_titles(text: str, markers: tuple[str, ...]) -> list[str]:
    """Extract user-facing resource titles only from the relevant answer segment."""
    found = []
    for segment in re.split(r"[|\n]", text or ""):
        low = segment.lower()
        if not any(marker in low for marker in markers):
            continue
        quoted = [v.strip() for v in re.findall(r"«\s*([^»]{2,60})\s*»", segment)]
        if quoted:
            found.extend(quoted)
            continue
        if ":" not in segment:
            continue
        value = segment.rsplit(":", 1)[1].strip(" .")
        generic = ("j'écris son nom", "je donne son nom", "utiliser une base existante",
                   "utiliser un tableau existant")
        if 2 <= len(value) <= 60 and not any(x in value.lower() for x in generic):
            found.append(value)
    return list(dict.fromkeys(found))


def fix_sheet_by_title(wf: dict, ask: str) -> int:
    """La demande NOMME un classeur (« Ventes », « Prospects ») mais le nœud Sheets
    part avec documentId VIDE -> bloqué en statique, et le client devrait pointer la
    feuille à la main. Réparation : recherche Drive par TITRE CITÉ -> résolution
    d'id -> le nœud lit/écrit ce classeur. Au banc, classeur absent => « à
    connecter » (déclassifié) ; chez le client, SA feuille est trouvée. Classe qui
    bloquait 2/3 archétypes du go/no-go (19/07). Déterministe, idempotent."""
    titres = _resource_titles(ask, ("google sheet", "tableau", "feuille"))
    titres += [t.strip() for t in
               re.findall(r"[Gg]oogle [Ss]heets? ([A-ZÀ-Ý][\w-]{2,25})", ask or "")]
    titres = [t for t in titres if t]
    if not titres:
        return 0
    conns = wf.setdefault("connections", {})
    noms = {n.get("name") for n in wf.get("nodes") or []}
    nfix = 0
    for n in list(wf.get("nodes") or []):
        _t = (n.get("type") or "").lower()
        if not _t.endswith((".googlesheets", ".googledocs")):
            continue
        p = n.setdefault("parameters", {})
        if str(p.get("resource")) == "spreadsheet" \
                or str(p.get("operation")) == "create":
            continue
        d = p.get("documentId") if _t.endswith(".googlesheets") \
            else (p.get("documentURL") or p.get("documentId"))
        vide = (d in (None, "") or (isinstance(d, dict)
                and not str(d.get("value") or "").strip()))
        if not vide:
            continue
        titre = titres[0]
        s_name = f"Trouver « {titre} »"
        r_name = f"Id « {titre} »"
        if s_name in noms:          # déjà posé (idempotence) : réutiliser
            p["documentId"] = {"__rl": True, "mode": "id",
                               "value": f"={{{{ $('{r_name}').first().json.spreadsheetId }}}}"}
            nfix += 1
            continue
        noms.update({s_name, r_name})
        pos = n.get("position") or [0, 0]
        wf["nodes"] += [
            {"id": f"sbt-s-{nfix}", "name": s_name,
             "type": "n8n-nodes-base.googleDrive", "typeVersion": 3,
             "position": [pos[0] - 420, pos[1]], "alwaysOutputData": True,
             "parameters": {"resource": "fileFolder", "operation": "search",
                            "searchMethod": "query",
                            "queryString": f"name = '{titre}' and mimeType = "
                            "'application/vnd.google-apps.spreadsheet' and trashed = false",
                            "returnAll": False, "limit": 1, "filter": {}, "options": {}}},
            {"id": f"sbt-r-{nfix}", "name": r_name,
             "type": "n8n-nodes-base.code", "typeVersion": 2,
             "position": [pos[0] - 220, pos[1]],
             "parameters": {"jsCode":
                 "const f = $input.all().map(i => i.json).find(j => j && j.id);\n"
                 "return [{json: {spreadsheetId: f ? f.id : ''}}];"}},
        ]
        # câblage : prédécesseurs de n -> recherche -> résolution -> n
        for src_n, cc in conns.items():
            for arr in (cc.get("main") or []):
                for l in (arr or []):
                    if l and l.get("node") == n.get("name"):
                        l["node"] = s_name
        conns[s_name] = {"main": [[{"node": r_name, "type": "main", "index": 0}]]}
        conns[r_name] = {"main": [[{"node": n["name"], "type": "main", "index": 0}]]}
        _champ = "documentId" if _t.endswith(".googlesheets") else "documentURL"
        p[_champ] = {"__rl": True, "mode": "id",
                     "value": f"={{{{ $('{r_name}').first().json.spreadsheetId }}}}"} \
            if _t.endswith(".googlesheets") else \
            f"={{{{ $('{r_name}').first().json.spreadsheetId }}}}"
        nfix += 1
    return nfix


def fix_notion_by_title(wf: dict, ask: str) -> int:
    """La demande NOMME une base/page Notion (« Tâches », « CRM ») mais le nœud Notion
    part avec databaseId/pageId VIDE, ou avec le TITRE humain de la ressource placé dans
    un sélecteur ``id`` -> n8n refuse à l'activation (« champ requis vide : pageId » ou
    id inexistant). C'est la classe n°1 des agents (ag014 « Créer tâche Notion », ag008
    « Envoyer vers Notion » : pageId/databaseId vides, 40 % client-prêt). Jumeau exact de
    fix_sheet_by_title, côté Notion : recherche par TITRE CITÉ (database:search si le champ
    vide, ou rempli par erreur avec le titre, est databaseId ; page:search s'il est pageId)
    -> résolution d'id -> le nœud écrit
    dans CETTE base/page. Au banc, ressource introuvable => id vide => déclassé « à
    connecter » (comme le twin quand le classeur est absent) ; chez le client, SA base est
    trouvée au déploiement. Ne se déclenche QUE sur un champ présent-et-vide avec un titre
    cité entre « » -> zéro faux positif. Déterministe, idempotent.

    Ordre : passe APRÈS fix_notion_database_page (qui a déjà remis la forme et enveloppé un
    databaseId nu en resourceLocator ; une valeur vide « » y survit et est remplie ici)."""
    # Une même demande peut citer un Typeform puis une base Notion. La fonction
    # générique voit les deux titres dans la même phrase ; privilégier explicitement
    # celui placé après « Notion » évite de chercher le formulaire dans Notion.
    titres_notions = re.findall(
        r"\bnotion\b[^«»]{0,80}«\s*([^»]{2,60})\s*»", ask or "", flags=re.I
    )
    titres = titres_notions + _resource_titles(ask, ("notion", "page"))
    titres = list(dict.fromkeys(t.strip() for t in titres if t.strip()))
    if not titres:
        return 0
    conns = wf.setdefault("connections", {})
    noms = {n.get("name") for n in wf.get("nodes") or []}
    nfix = 0
    for n in list(wf.get("nodes") or []):
        _t = (n.get("type") or "").lower()
        if not _t.endswith(".notion"):
            continue
        p = n.setdefault("parameters", {})
        if str(p.get("operation") or "") == "search":   # une recherche n'a pas de parent
            continue
        field = search_res = None
        for _f, _sr in (("databaseId", "database"), ("pageId", "page")):
            if _f not in p:
                continue
            d = p.get(_f)
            vide = (d in (None, "") or (isinstance(d, dict)
                    and not str(d.get("value") or "").strip()))
            # Le modèle pose parfois ``value: "Requêtes"`` sous ``mode: id``.
            # Ce n'est pas un identifiant Notion, mais le titre de ressource déjà
            # cité par le client. Le reconnaître uniquement lorsqu'il correspond
            # exactement à un titre demandé évite d'écraser un id réel.
            value = str(d.get("value") or "").strip() if isinstance(d, dict) else ""
            title_as_id = (
                bool(value)
                and any(value.casefold() == titre.casefold() for titre in titres)
                and not value.startswith("=")
                and not re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value)
            )
            if vide or title_as_id:
                field, search_res = _f, _sr
                break
        if not field:
            continue
        titre = titres[0]
        s_name = f"Trouver Notion « {titre} »"
        r_name = f"Id Notion « {titre} »"
        expr = f"={{{{ $('{r_name}').first().json.notionId }}}}"
        if s_name in noms:              # déjà posé (idempotence) : réutiliser
            p[field] = {"__rl": True, "mode": "id", "value": expr}
            nfix += 1
            continue
        noms.update({s_name, r_name})
        pos = n.get("position") or [0, 0]
        wf["nodes"] += [
            {"id": f"nbt-s-{nfix}", "name": s_name,
             "type": "n8n-nodes-base.notion", "typeVersion": 2.2,
             "position": [pos[0] - 420, pos[1]], "alwaysOutputData": True,
             "parameters": {"resource": search_res, "operation": "search",
                            "text": titre, "returnAll": False, "limit": 1,
                            "options": {}}},
            {"id": f"nbt-r-{nfix}", "name": r_name,
             "type": "n8n-nodes-base.code", "typeVersion": 2,
             "position": [pos[0] - 220, pos[1]],
             "parameters": {"jsCode":
                 "const f = $input.all().map(i => i.json).find(j => j && j.id);\n"
                 "return [{json: {notionId: f ? f.id : ''}}];"}},
        ]
        # câblage : prédécesseurs de n -> recherche -> résolution -> n
        for src_n, cc in conns.items():
            for arr in (cc.get("main") or []):
                for l in (arr or []):
                    if l and l.get("node") == n.get("name"):
                        l["node"] = s_name
        conns[s_name] = {"main": [[{"node": r_name, "type": "main", "index": 0}]]}
        conns[r_name] = {"main": [[{"node": n["name"], "type": "main", "index": 0}]]}
        p[field] = {"__rl": True, "mode": "id", "value": expr}
        nfix += 1
    return nfix


def fix_unconfigured_exception_alert(wf: dict) -> int:
    """Neutralise une alerte d'exception optionnelle sans destinataire.

    Un modèle ajoute parfois une notification Gmail de sécurité alors que le client n'a
    demandé aucun canal d'alerte. Avec ``sendTo`` vide, n8n bloque tout le workflow à
    l'activation. On ne touche qu'à cette branche très précisément identifiable (alerte
    d'exception + destinataire vide) et on la remplace par un passe-plat. Un e-mail métier
    normal, même encore incomplet, reste donc disponible pour la question au client.
    """
    nfix = 0
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".gmail"):
            continue
        p = node.get("parameters") or {}
        # Gmail v2 utilise ``send`` par défaut lorsque le champ operation est
        # absent : les deux représentations doivent donc être réparées.
        if str(p.get("operation") or "send").lower() != "send":
            continue
        recipient = p.get("sendTo")
        recipient_empty = recipient in (None, "") or (
            isinstance(recipient, dict) and not str(recipient.get("value") or "").strip()
        )
        text = " ".join(str(p.get(k) or "") for k in ("subject", "message"))
        text = f"{node.get('name') or ''} {text}".casefold()
        is_exception_alert = (
            any(term in text for term in ("exception", "erreur", "error"))
            and any(term in text for term in ("alerte", "alert", "notif"))
        )
        if not recipient_empty or not is_exception_alert:
            continue
        node["type"] = "n8n-nodes-base.noOp"
        node["typeVersion"] = 1
        node["parameters"] = {}
        node.pop("credentials", None)
        node["notesInFlow"] = (
            "Fluxo : alerte d'exception optionnelle neutralisée (aucun destinataire fourni)."
        )
        nfix += 1
    return nfix


def fix_safe_stop_as_noop(wf: dict) -> int:
    """Convertit un arrêt de sûreté terminal en sortie n8n réussie.

    Les workflows comptables/documents doivent refuser une donnée incomplète sans
    exécuter l'action sensible. Un ``stopAndError`` après l'alerte satisfait la sûreté,
    mais laisse au client une exécution rouge alors que le comportement attendu a bien eu
    lieu. Seuls les arrêts dont le message prouve ce cas (donnée incomplète + aucune
    écriture sensible) deviennent un passe-plat terminal.
    """
    nfix = 0
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".stopanderror"):
            continue
        p = node.get("parameters") or {}
        text = f"{node.get('name') or ''} {p.get('errorMessage') or ''}".casefold()
        has_incomplete = any(term in text for term in (
            "incompl", "manquant", "incertain", "invalid", "invalide",
        ))
        has_safe_non_write = any(term in text for term in (
            "aucun brouillon", "sans comptabilis", "non comptabilis", "sans écriture",
        ))
        if not (has_incomplete and has_safe_non_write):
            continue
        node["type"] = "n8n-nodes-base.noOp"
        node["typeVersion"] = 1
        node["parameters"] = {}
        node["notesInFlow"] = (
            "Fluxo : arrêt de sûreté confirmé ; aucune action sensible n'a été exécutée."
        )
        nfix += 1
    return nfix


def fix_splitout_source(wf: dict) -> int:
    """splitOut branché sur une source qui ne PRODUIT PAS son champ (workflow Léo
    19/07 : « Séparer les news » sur le déclencheur alors qu'allNews naît dans le
    nœud Normaliser) -> branche entière à vide. Réparation : quand UN SEUL nœud
    produit le champ (littéral `champ:` dans son code), on rebranche le splitOut
    dessus. Déterministe (producteur unique exigé), idempotent."""
    conns = wf.setdefault("connections", {})
    nodes = {n.get("name"): n for n in wf.get("nodes") or []}
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".splitout"):
            continue
        champ = str((n.get("parameters") or {}).get("fieldToSplitOut") or "").strip()
        if not champ or "{{" in champ:
            continue
        # producteurs du champ : nœuds Code dont le code écrit `champ:` ou "champ"
        producteurs = [m.get("name") for m in wf.get("nodes") or []
                       if (m.get("type") or "").lower().endswith(".code")
                       and (f"{champ}:" in str((m.get("parameters") or {}).get("jsCode") or "")
                            or f'"{champ}"' in str((m.get("parameters") or {}).get("jsCode") or ""))]
        if not producteurs:
            continue
        if len(producteurs) > 1:
            # plusieurs producteurs (ex: Normaliser crée allNews, Extraire le RE-porte) :
            # on choisit celui qui est ANCÊTRE des autres (la source racine du champ).
            def _ancetres(nom, vus=None):
                vus = vus or set()
                for s, cc in conns.items():
                    for arr in (cc.get("main") or []):
                        for l in (arr or []):
                            if l and l.get("node") == nom and s not in vus:
                                vus.add(s)
                                _ancetres(s, vus)
                return vus
            racines = [p for p in producteurs
                       if all(p == q or p in _ancetres(q) for q in producteurs)]
            if len(racines) != 1:
                continue
            producteurs = racines
        prod = producteurs[0]
        # parents actuels du splitOut
        parents = [s for s, cc in conns.items()
                   for arr in (cc.get("main") or []) for l in (arr or [])
                   if l and l.get("node") == n.get("name")]
        if prod in parents:
            continue    # déjà bien branché
        # le parent actuel produit-il le champ ? (nœud Code contenant le champ) — si
        # oui on ne touche pas ; sinon on REBRANCHE sur le producteur
        ok_parent = any(p in producteurs for p in parents)
        if ok_parent:
            continue
        for s in parents:
            for arr in (conns.get(s, {}).get("main") or []):
                arr[:] = [l for l in arr if not (l and l.get("node") == n.get("name"))]
        conns.setdefault(prod, {}).setdefault("main", [[]])
        if not conns[prod]["main"]:
            conns[prod]["main"] = [[]]
        conns[prod]["main"][0].append({"node": n.get("name"), "type": "main", "index": 0})
        nfix += 1
    return nfix


def fix_folder_find_or_create(wf: dict) -> int:
    """Dossier Drive CRÉÉ à chaque run d'un workflow récurrent (classe détectée mais
    jusqu'ici non réparable -> livrée avec avertissement, vu fichier Léo 19/07).
    Réparation : recherche du dossier par NOM -> création seulement s'il est absent
    -> les références aval $('Créer X') sont RETARGÉTÉES vers le nœud d'id fusionné.
    Déterministe (nom littéral exigé), idempotent (marqueur idemf-)."""
    types = [(n.get("type") or "").lower() for n in wf.get("nodes") or []]
    if not _is_recurring(types):
        return 0
    if any(str(n.get("id", "")).startswith("idemf-") for n in wf.get("nodes") or []):
        return 0
    conns = wf.setdefault("connections", {})
    nfix = 0
    for C in list(wf.get("nodes") or []):
        t = (C.get("type") or "").lower()
        p = C.get("parameters") or {}
        if not (t.endswith(".googledrive") and str(p.get("resource")) == "folder"
                and str(p.get("operation") or "create") == "create"):
            continue
        nom = str(p.get("name") or "")
        if not nom or "{{" in nom:
            continue    # nom dynamique : on ne devine pas
        cname = C["name"]
        pos = C.get("position") or [0, 0]
        s_name, r_name, if_name, m_name = (f"Trouver dossier {nfix+1}",
                                           f"Id dossier {nfix+1}",
                                           f"Dossier {nfix+1} existe ?",
                                           f"Dossier (id) {nfix+1}")
        cred = json.loads(json.dumps(C.get("credentials") or {}))
        wf["nodes"] += [
            {"id": f"idemf-s-{nfix}", "name": s_name,
             "type": "n8n-nodes-base.googleDrive", "typeVersion": 3,
             "position": [pos[0] - 480, pos[1]], "alwaysOutputData": True,
             "credentials": cred,
             "parameters": {"resource": "fileFolder", "operation": "search",
                            "searchMethod": "query",
                            "queryString": f"name = '{nom}' and mimeType = "
                            "'application/vnd.google-apps.folder' and trashed = false",
                            "returnAll": False, "limit": 1, "filter": {}, "options": {}}},
            {"id": f"idemf-r-{nfix}", "name": r_name,
             "type": "n8n-nodes-base.code", "typeVersion": 2,
             "position": [pos[0] - 300, pos[1]],
             "parameters": {"jsCode":
                 "const f = $input.all().map(i => i.json).find(j => j && j.id);\n"
                 "return [{json: {id: f ? f.id : '', name: " + json.dumps(nom) + "}}];"}},
            {"id": f"idemf-i-{nfix}", "name": if_name,
             "type": "n8n-nodes-base.if", "typeVersion": 2.3,
             "position": [pos[0] - 140, pos[1]],
             "parameters": {"conditions": {"combinator": "and", "conditions": [
                 {"leftValue": "={{ $json.id }}", "rightValue": "",
                  "operator": {"type": "string", "operation": "notEmpty"}}],
                 "options": {"caseSensitive": True, "leftValue": "",
                             "typeValidation": "loose", "version": 2}}, "options": {}}},
            {"id": f"idemf-m-{nfix}", "name": m_name,
             "type": "n8n-nodes-base.merge", "typeVersion": 3,
             "position": [pos[0] + 220, pos[1]], "parameters": {"mode": "append"}},
        ]
        # prédécesseurs de C -> recherche ; C ne garde que la branche « absent »
        for src_n, cc in conns.items():
            for arr in (cc.get("main") or []):
                for l in (arr or []):
                    if l and l.get("node") == cname:
                        l["node"] = s_name
        conns[s_name] = {"main": [[{"node": r_name, "type": "main", "index": 0}]]}
        conns[r_name] = {"main": [[{"node": if_name, "type": "main", "index": 0}]]}
        conns[if_name] = {"main": [
            [{"node": m_name, "type": "main", "index": 0}],
            [{"node": cname, "type": "main", "index": 0}]]}
        succ = conns.pop(cname, {}).get("main") or [[]]
        conns[cname] = {"main": [[{"node": m_name, "type": "main", "index": 1}]]}
        conns[m_name] = {"main": [list(succ[0]) if succ else []]}
        # retarget des expressions aval $('Créer X') -> $('Dossier (id) N')
        old_ref = f"$('{cname}')"
        new_ref = f"$('{m_name}')"
        for n2 in wf.get("nodes") or []:
            if n2.get("name") in (cname, s_name, r_name, if_name, m_name):
                continue
            blob = json.dumps(n2.get("parameters") or {}, ensure_ascii=False)
            if old_ref in blob:
                n2["parameters"] = json.loads(blob.replace(old_ref, new_ref))
        nfix += 1
    return nfix


# Verbes d'INTENTION DE SORTIE — un canal n'est exigé que si un de ces verbes précède sa
# mention. Leçon du scan 171 builds réels (21/07) : la préposition nue faisait 50 % de FP
# (« déduplication sur l'adresse email » = champ ; « chercher les infos dans notion » =
# source ; « chercher le client par email » = critère de recherche). Verbe obligatoire.
_OUT_VERBS = (r"(?:envoie[sz]?|envoyer|envoi|transmet[s]?|transmettre|notifi\w+|alerte[rz]?"
              r"|pr[ée]viens|pr[ée]venir|poste[rz]?|publie[rz]?|partage[rz]?|r[ée]pond\w*"
              r"|re[cç]ois|re[cç]evoir|cr[ée]\w+|ajout\w+|enregistr\w+|consign\w+"
              r"|maintien\w+|r[ée]dige\w*|[ée]cri[svt]\w*|aliment\w+|mets?\s+[àa]\s+jour)")
# La fenêtre verbe->canal ne doit JAMAIS contenir un AUTRE canal : sinon le verbe d'une
# vraie sortie enjambe une mention source (« réponds sur slack en allant chercher les
# infos dans notion » validait notion via « réponds » — vu au test, et ag005 n'y avait
# échappé qu'à 4 caractères près). Fenêtre « tempérée » : tout sauf . \n et noms de canaux.
_GAP = r"(?:(?!slack|telegram|notion|e-?mail|courriel|gmail)[^.\n]){0,55}"
_OUT_CHANNEL_PATTERNS = (
    ("email", _OUT_VERBS + _GAP + r"par\s+(?:e-?)?mail\b"
              r"|" + _OUT_VERBS + _GAP + r"par\s+courriel"
              r"|" + _OUT_VERBS + _GAP + r"\bun\s+(?:e-?)?mail\b"
              r"|" + _OUT_VERBS + _GAP
              + r"\b(?:rappel|message|notification)\s+(?:e-?)?mail\b"
              r"|envoie-(?:moi|nous)" + _GAP + r"\b(?:e-?)?mail\b"),
    ("telegram", _OUT_VERBS + _GAP + r"(?:sur|vers|par|via)\s+telegram"),
    ("slack", _OUT_VERBS + _GAP + r"(?:sur|dans|vers|par|via)\s+(?:le\s+canal\s+)?slack"),
    ("notion", _OUT_VERBS + _GAP + r"(?:dans|sur|vers)\s+notion"),
)
_OUT_NODE_SPEC = {
    # canal -> (suffixe type existant, type à créer, typeVersion, params par défaut)
    "email": (".gmail", "n8n-nodes-base.gmail", 2.2,
              {"resource": "message", "operation": "send", "sendTo": "",
               "subject": "Résumé automatique", "emailType": "text",
               "message": "={{ $json.resume || $json.summary || $json.message "
                          "|| $json.texte || $json.text || JSON.stringify($json) }}",
               "options": {}}),
    "telegram": (".telegram", "n8n-nodes-base.telegram", 1.2,
                 {"chatId": "",
                  "text": "={{ $json.resume || $json.summary || $json.message "
                          "|| $json.texte || $json.text || JSON.stringify($json) }}",
                  "additionalFields": {}}),
    "slack": (".slack", "n8n-nodes-base.slack", 2.3,
              {"resource": "message", "operation": "post", "select": "channel",
               "channelId": {"__rl": True, "mode": "name", "value": ""},
               "text": "={{ $json.resume || $json.summary || $json.message "
                       "|| $json.texte || $json.text || JSON.stringify($json) }}",
               "otherOptions": {}}),
    "notion": (".notion", "n8n-nodes-base.notion", 2.2,
               {"resource": "databasePage", "operation": "create",
                "databaseId": {"__rl": True, "mode": "list", "value": ""},
                "title": "={{ $json.titre || $json.title || $json.resume "
                         "|| 'Entrée automatique' }}",
                "propertiesUi": {}}),
}


def fix_missing_output(wf: dict, ask: str, answers: str = "") -> int:
    """CANAL DE SORTIE EXIGÉ ABSENT (S1.2, kos OPT-7 « sortie email/telegram/notion ») :
    la demande exige une sortie (« envoie-moi un résumé par email ») mais le workflow
    livré n'a AUCUN nœud de ce canal -> verdict juge « echec » garanti, et l'unique
    recours était une régénération LLM complète. Réparation déterministe : ajout du nœud
    d'envoi câblé sur le PRODUCTEUR TERMINAL (nœud le plus profond sans sortante), avec
    les valeurs du client si présentes dans ask/answers (email unique, chat ID). Posé
    dans _build_once AVANT le banc -> le nœud ajouté est exécuté et PROUVÉ, pas déclaré.
    Détection par motifs STRICTS d'intention de sortie (« par email », « sur telegram »),
    jamais sur une simple mention source (« lis mes emails ») — doctrine 0 FP.
    Idempotent (marqueur « Sortie X (exigée) »)."""
    txt = f"{ask or ''}\n{answers or ''}".lower()
    nodes = wf.get("nodes") or []
    if not nodes:
        return 0
    conns = wf.setdefault("connections", {})

    # producteur terminal : plus profond sans lien sortant (ni trigger ni stickyNote)
    outdeg = {n.get("name"): 0 for n in nodes}
    for s, cc in conns.items():
        if any(l for arr in (cc.get("main") or []) for l in (arr or [])):
            outdeg[s] = 1
    depth = {}
    def _d(name, seen=()):
        if name in depth:
            return depth[name]
        if name in seen:
            return 0
        preds = [s for s, cc in conns.items() for arr in (cc.get("main") or [])
                 for l in (arr or []) if l and l.get("node") == name]
        depth[name] = 1 + max([_d(p, seen + (name,)) for p in preds], default=0)
        return depth[name]
    cands = [n for n in nodes
             if outdeg.get(n.get("name")) == 0
             and "trigger" not in (n.get("type") or "").lower()
             and not (n.get("type") or "").lower().endswith(".stickynote")]
    if not cands:
        return 0
    _PROD = (".code", ".set", ".agent", ".chainllm", ".googlegemini", ".openai")
    term = sorted(cands, key=lambda n: (
        -_d(n.get("name")),
        0 if (n.get("type") or "").lower().endswith(_PROD) else 1,
        n.get("name") or ""))[0]
    # terminal = nœud de SERVICE (httpRequest sans compte, envoi...) : au banc il peut
    # être désactivé « à connecter » -> tout ce qui pend derrière meurt (vu ag008 : la
    # sortie ajoutée derrière un httpRequest Notion sans creds n'a jamais tourné). On
    # remonte au producteur code/set DIRECT : même donnée, branche vivante.
    if not (term.get("type") or "").lower().endswith(_PROD):
        _tpreds = [s for s, cc in conns.items() for arr in (cc.get("main") or [])
                   for l in (arr or []) if l and l.get("node") == term.get("name")]
        _prod_preds = [next(n for n in nodes if n.get("name") == pr)
                       for pr in _tpreds
                       if any(n.get("name") == pr and (n.get("type") or "").lower()
                              .endswith(_PROD) for n in nodes)]
        if len(_prod_preds) == 1:
            term = _prod_preds[0]

    emails = list(dict.fromkeys(re.findall(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", f"{ask}\n{answers}")))
    m_chat = re.search(r"chat[\s_]*id[^:\n]*[:=]\s*([-@\w]+)", (answers or ""), re.I)
    m_chan = re.search(r"(#[\w-]{2,30})", f"{ask}\n{answers}")

    nfix = 0
    noms = {n.get("name") for n in nodes}
    pos = term.get("position") or [0, 0]
    for canal, pat in _OUT_CHANNEL_PATTERNS:
        if not re.search(pat, txt):
            continue
        sufx, ntype, tv, params = _OUT_NODE_SPEC[canal]
        if any((n.get("type") or "").lower().endswith(sufx) for n in nodes):
            continue                        # le canal existe déjà -> rien à faire
        nname = f"Sortie {canal} (exigée)"
        if nname in noms:
            continue                        # idempotence
        p = json.loads(json.dumps(params))  # copie profonde
        if canal == "email" and len(emails) == 1:
            p["sendTo"] = emails[0]
        if canal == "telegram" and m_chat:
            p["chatId"] = m_chat.group(1)
        if canal == "slack" and m_chan:
            p["channelId"]["value"] = m_chan.group(1)
        wf["nodes"].append({"id": f"fmo-{canal}", "name": nname, "type": ntype,
                            "typeVersion": tv,
                            "position": [pos[0] + 240, pos[1] + 120 * nfix],
                            "parameters": p})
        noms.add(nname)
        tgt = conns.setdefault(term.get("name"), {}).setdefault("main", [[]])
        if not tgt:
            conns[term.get("name")]["main"] = [[]]
        conns[term.get("name")]["main"][0].append(
            {"node": nname, "type": "main", "index": 0})
        nfix += 1
    return nfix


def fix_append_data_source(wf: dict) -> int:
    """Append Sheets nourri d'IDENTIFIANTS techniques (spreadsheetId...) au lieu des
    DONNÉES (classe du fichier Léo : le Sheet reçoit des ids, les news n'y arrivent
    jamais). Réparation CONTRAINTE (0 FP) : si (a) l'amont direct de l'append ne
    produit que des clés techniques, (b) il existe EXACTEMENT UN splitOut de liste
    dans le graphe, (c) le documentId de l'append est déjà une EXPRESSION (donc
    indépendant de son entrée) — alors l'append est rebranché sur le splitOut :
    les items de données y passent, l'id du classeur continue de se résoudre par
    expression. Déterministe, idempotent."""
    _TECH = {"spreadsheetid", "spreadsheeturl", "id", "name", "kind", "mimetype",
             "url", "webviewlink", "json"}
    conns = wf.setdefault("connections", {})
    nodes = {n.get("name"): n for n in wf.get("nodes") or []}
    splitouts = [n for n in wf.get("nodes") or []
                 if (n.get("type") or "").lower().endswith(".splitout")]
    if len(splitouts) != 1:
        return 0
    so_name = splitouts[0].get("name")
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".googlesheets"):
            continue
        p = n.get("parameters") or {}
        if str(p.get("operation")) != "append" \
                or (p.get("columns") or {}).get("mappingMode") != "autoMapInputData":
            continue
        doc = p.get("documentId")
        docval = doc.get("value") if isinstance(doc, dict) else doc
        if not (isinstance(docval, str) and docval.startswith("=")):
            continue    # documentId dépend de l'entrée : rebrancher casserait
        preds = [s for s, cc in conns.items()
                 for arr in (cc.get("main") or []) for l in (arr or [])
                 if l and l.get("node") == n.get("name")]
        if not preds or so_name in preds:
            continue
        tech_only = False
        for pr in preds:
            code = str(((nodes.get(pr) or {}).get("parameters") or {})
                       .get("jsCode") or "")
            if code:
                # spread (`{...s, spreadsheetId: sid}`) = la donnée voyage même si les
                # clés littérales sont techniques (motif recombine doré) -> abstention,
                # rebrancher casserait un flux CORRECT (même garde que prod_lint).
                if re.search(r"\.\.\.\s*[A-Za-z_$]", code):
                    tech_only = False
                    break
                keys = {k.lower() for k in
                        re.findall(r"[{,]\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", code)}
                keys = {k for k in keys - {"json"} if len(k) > 1}
                if keys and keys <= _TECH:
                    tech_only = True
        if not tech_only:
            continue
        for pr in preds:
            for arr in (conns.get(pr, {}).get("main") or []):
                arr[:] = [l for l in arr if not (l and l.get("node") == n.get("name"))]
        conns.setdefault(so_name, {}).setdefault("main", [[]])
        if not conns[so_name]["main"]:
            conns[so_name]["main"] = [[]]
        conns[so_name]["main"][0].append({"node": n.get("name"), "type": "main",
                                          "index": 0})
        nfix += 1
    return nfix
