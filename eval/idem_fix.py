"""Transformation DÉTERMINISTE d'idempotence : 'create spreadsheet à chaque run'
-> motif 'trouver-ou-créer' (Drive search -> IF -> create seulement si absent -> merge).
Testé contre le vrai n8n avant intégration. Aucune IA."""
from __future__ import annotations

import json

_SCHED = (".scheduletrigger", ".cron", ".intervaltrigger")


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
    scheduled = any(t.endswith(_SCHED) for t in types)
    if not scheduled:
        return 0
    nfix = 0
    for C in list(nodes):
        t = (C.get("type") or "").lower()
        p = C.get("parameters") or {}
        if not (t.endswith(".googlesheets") and str(p.get("resource")) == "spreadsheet"):
            continue
        cname = C["name"]
        title = p.get("title") or "Feuille"
        # TITRE DYNAMIQUE (expression / date) : on ne sait pas le mettre proprement dans
        # une requête Drive -> on NE touche PAS (mieux vaut le laisser flagué honnêtement
        # que le casser). On ne traite que le cas clair « même feuille fixe chaque run ».
        if "{{" in str(title) or str(title).startswith("="):
            continue
        pos = C.get("position") or [0, 0]
        # nœuds du motif « trouver-ou-créer »
        s_name = f"Trouver « {title} »"
        r_name = f"Id « {title} » (résolu)"
        if_name = f"« {title} » existe ?"
        merge_name = f"Feuille « {title} » (id)"
        search = {
            "id": f"idem-search-{nfix}", "name": s_name,
            "type": "n8n-nodes-base.googleDrive", "typeVersion": 3,
            "position": [pos[0] - 500, pos[1]], "alwaysOutputData": True,
            "parameters": {"resource": "fileFolder", "operation": "search",
                           "searchMethod": "query",
                           "queryString": f"name = '{title}' and mimeType = "
                                          "'application/vnd.google-apps.spreadsheet' "
                                          "and trashed = false",
                           "returnAll": False, "limit": 1, "filter": {}, "options": {}},
        }
        # RÉDUIT la recherche à UN SEUL item (sinon l'item fantôme d'alwaysOutputData
        # fait passer le IF dans les deux branches -> le create tourne quand même).
        resolve = {
            "id": f"idem-resolve-{nfix}", "name": r_name,
            "type": "n8n-nodes-base.code", "typeVersion": 2,
            "position": [pos[0] - 320, pos[1]],
            "parameters": {"jsCode":
                "const f = $input.all().map(i => i.json).find(j => j && j.id);\n"
                "return [{ json: { spreadsheetId: f ? f.id : '' } }];"},
        }
        ifx = {
            "id": f"idem-if-{nfix}", "name": if_name,
            "type": "n8n-nodes-base.if", "typeVersion": 2.3,
            "position": [pos[0] - 140, pos[1]],
            "parameters": {"conditions": {"combinator": "and", "conditions": [
                {"leftValue": "={{ $json.spreadsheetId }}", "rightValue": "",
                 "operator": {"type": "string", "operation": "notEmpty"}}],
                "options": {"caseSensitive": True, "leftValue": "",
                            "typeValidation": "loose", "version": 2}}, "options": {}},
        }
        merge = {
            "id": f"idem-merge-{nfix}", "name": merge_name,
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


if __name__ == "__main__":
    import sys
    wf = json.load(open(sys.argv[1]))
    n = fix_idempotent_storage(wf)
    json.dump(wf, open(sys.argv[2], "w"), ensure_ascii=False, indent=1)
    print(f"{n} nœud(s) create rendu(s) idempotent(s) -> {sys.argv[2]}")
