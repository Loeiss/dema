"""CARTE DU TERRITOIRE — extraire de CHAQUE template « ce qu'il veut faire + le câblage
qui marche », puis dédupliquer. (Directive Loeis, 16/07 : ne pas fabriquer les patterns
à la main — mapper tout ce qui marche sur chacun des 9 000 workflows ; les répétitions
se dédupliquent ; on couvre beaucoup plus de territoire.)

Deux actifs extraits par template :
1. CONFIGS DE SERVICE : (service, resource/operation) + forme des paramètres -> une
   config d'app QUI MARCHE (avec un exemple concret), dédupliquée, comptée.
2. CÂBLAGES : appA --[colle: séquence de catégories TRANSFORM/AIGUILLAGE/FUSION]--> appB
   -> « comment les gens branchent HubSpot sur Sheets », signature dédupliquée, avec UNE
   instance concrète réutilisable (les vrais nœuds de colle) + les intentions (noms des
   templates qui l'utilisent) + la popularité (views).

La preuve d'exécution vient À L'USAGE : la première fois qu'un fragment sert dans un
build, la barrière réelle le certifie (et il est marqué). Territoire d'abord, preuve au
contact.
"""
from __future__ import annotations

import collections
import glob
import hashlib
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
TPL = HERE.parent / "data" / "templates"
LIB = HERE.parent / "data" / "recipe_library.json"
OUT = HERE.parent / "data" / "fragment_map.json"

_GLUE = {"TRANSFORM", "AIGUILLAGE", "FUSION", "BOUCLE", "PLOMBERIE"}


def _cat(t: str) -> tuple:
    sys.path.insert(0, str(HERE))
    from atlas import cat
    return cat(t)


def _shape(params, depth=0):
    """Forme structurelle des paramètres (clés, pas valeurs) -> hash de config."""
    if depth > 4 or not isinstance(params, dict):
        return ""
    return "{" + ",".join(sorted(f"{k}:{_shape(v, depth+1)}" if isinstance(v, dict)
                                 else str(k) for k, v in params.items())) + "}"


def mine() -> dict:
    lib = {e["id"]: e for e in json.load(open(LIB))}
    svc_cfgs: dict = {}
    wirings: dict = {}
    n_ok = 0
    for f in glob.glob(str(TPL / "*.json")):
        try:
            d = json.load(open(f))
            wf = d.get("workflow") if isinstance(d, dict) and "nodes" not in d else d
            if not isinstance(wf, dict) or not wf.get("nodes"):
                continue
        except Exception:  # noqa: BLE001
            continue
        tid = pathlib.Path(f).stem
        meta = lib.get(tid, {})
        views = int(str(meta.get("views") or 0).replace(",", "") or 0)
        intent = (meta.get("name") or "")[:90]
        nodes = {n.get("name"): n for n in wf["nodes"]}
        conns = wf.get("connections") or {}
        succ = collections.defaultdict(list)
        for s, cc in conns.items():
            if not isinstance(cc, dict):
                continue
            for o in (cc.get("main") or []):
                for l in (o or []):
                    if l:
                        succ[s].append(l.get("node"))
        n_ok += 1
        cats = {nm: _cat(n.get("type", "")) for nm, n in nodes.items()}
        apps = {nm for nm, (c, _s) in cats.items() if c not in _GLUE}
        # 1) configs de service qui marchent
        for nm in apps:
            n = nodes[nm]
            c, svc = cats[nm]
            p = n.get("parameters") or {}
            key = (svc, str(p.get("resource") or ""), str(p.get("operation") or ""),
                   hashlib.md5(_shape(p).encode()).hexdigest()[:8])
            e = svc_cfgs.setdefault("|".join(key), {
                "service": svc, "categorie": c,
                "resource": key[1], "operation": key[2],
                "count": 0, "views": 0, "exemple": None, "intents": []})
            e["count"] += 1
            e["views"] += views
            if e["exemple"] is None:
                e["exemple"] = {"type": n.get("type"),
                                "typeVersion": n.get("typeVersion"), "parameters": p}
            if len(e["intents"]) < 4 and intent and intent not in e["intents"]:
                e["intents"].append(intent)
        # 2) câblages app -> colle -> app
        for a in apps:
            stack = [(x, [], 0) for x in succ.get(a, [])]
            seen = set()
            while stack:
                cur, glue, depth = stack.pop()
                if cur in seen or depth > 8 or cur not in nodes:
                    continue
                seen.add(cur)
                c, svc = cats.get(cur, ("?", "?"))
                if cur in apps:
                    ca, sa = cats[a]
                    sig = (f"{sa}", "→".join(g[0] for g in glue) or "direct", f"{svc}")
                    w = wirings.setdefault("|".join(sig), {
                        "de": sa, "colle": sig[1], "vers": svc,
                        "count": 0, "views": 0, "intents": [], "instance": None})
                    w["count"] += 1
                    w["views"] += views
                    if len(w["intents"]) < 4 and intent and intent not in w["intents"]:
                        w["intents"].append(intent)
                    if w["instance"] is None and glue:
                        w["instance"] = [
                            {"type": nodes[g[1]].get("type"),
                             "typeVersion": nodes[g[1]].get("typeVersion"),
                             "parameters": nodes[g[1]].get("parameters") or {}}
                            for g in glue]
                else:
                    stack.extend((x, glue + [(c, cur)], depth + 1)
                                 for x in succ.get(cur, []))
    return {"n_templates": n_ok,
            "service_configs": sorted(svc_cfgs.values(), key=lambda e: -e["count"]),
            "wirings": sorted(wirings.values(), key=lambda w: -w["count"])}


if __name__ == "__main__":
    m = mine()
    OUT.write_text(json.dumps(m, ensure_ascii=False))
    print(f"{m['n_templates']} templates minés")
    print(f"configs de service UNIQUES (dédupliquées) : {len(m['service_configs'])}")
    print(f"câblages app→app UNIQUES (dédupliqués)    : {len(m['wirings'])}")
    print("\nTop 15 configs de service :")
    for e in m["service_configs"][:15]:
        print(f"  {e['count']:4}x  {e['service']}"
              + (f" {e['resource']}/{e['operation']}" if e['resource'] or e['operation'] else ""))
    print("\nTop 15 câblages (comment les gens branchent A sur B) :")
    for w in m["wirings"][:15]:
        print(f"  {w['count']:4}x  {w['de']} --[{w['colle'][:40]}]--> {w['vers']}")
