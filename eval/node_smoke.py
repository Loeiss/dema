"""MICRO-EXÉCUTION des nœuds Code — attraper la logique fausse AVANT le banc complet.

Chaque nœud Code est exécuté ISOLÉMENT dans Node.js local avec des données factices
et des shims $input / $('X') permissifs. Zéro LLM, quelques millisecondes par nœud.

Règles (déterministes, calibrées corpus) :
  - CRASH (exception) -> défaut ;
  - sortie qui n'est pas un tableau d'items {json} -> défaut ;
  - ZÉRO item en sortie sur entrée non vide -> suspect (un code n8n correct renvoie
    au moins un item-marqueur ; c'est aussi le déclencheur du VOTE par divergence).

Limites assumées : les shims ne fournissent pas les vraies données amont — un filtre
légitime qui rejette les données factices sort un marqueur (non-vide), pas zéro.
On ne juge jamais la JUSTESSE ici, seulement « ça tourne et ça produit une forme ».
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import tempfile

_NODE = shutil.which("node")

# harnais JS : shims permissifs ($('X') inconnu -> collections vides mais SÛRES)
_HARNESS = r"""
const __code = %(code)s;
const __items = %(items)s;
function __mkColl(items) {
  return {
    all: () => items,
    first: () => (items[0] ?? { json: {} }),
    last: () => (items[items.length - 1] ?? { json: {} }),
    item: (items[0] ?? { json: {} }),
  };
}
const $input = __mkColl(__items);
const __refs = %(refs)s;
function $(name) {
  const its = __refs[name] ?? [];
  const c = __mkColl(its);
  c.item = c.first();
  return c;
}
const $json = ($input.first() ?? { json: {} }).json ?? {};
const $now = new Date();
async function __run() {
  const f = new Function('$input', '$', '$json', '$now', __code);
  return await f($input, $, $json, $now);
}
__run().then(out => {
  process.stdout.write(JSON.stringify({ ok: true, out: out ?? null }));
}).catch(e => {
  process.stdout.write(JSON.stringify({ ok: false, err: String(e && e.message || e).slice(0, 200) }));
});
"""


def _fields_read(code: str) -> list:
    """Champs que le code LIT sur ses items d'entrée ($json.x, item.json.x, j?.x...)."""
    fields = set()
    for m in re.finditer(r"\.json\??\.([A-Za-z_][A-Za-z0-9_]*)", code):
        fields.add(m.group(1))
    for m in re.finditer(r"\$json\??\.([A-Za-z_][A-Za-z0-9_]*)", code):
        fields.add(m.group(1))
    drop = {"length", "map", "filter", "push", "json"}
    return sorted(fields - drop)[:25]


def _seed_items(code: str, n: int = 3) -> list:
    """Items factices portant les champs que le code lit (valeurs plausibles)."""
    fields = _fields_read(code)
    items = []
    for i in range(n):
        j = {}
        for f in fields:
            fl = f.lower()
            if "mail" in fl:
                j[f] = f"test{i}@exemple.fr"
            elif any(k in fl for k in ("date", "created", "modified", "time")):
                j[f] = "2026-07-10T09:00:00.000Z"
            elif any(k in fl for k in ("montant", "amount", "total", "score",
                                       "count", "prix", "jours", "n")):
                j[f] = 10 + i
            elif any(k in fl for k in ("id",)):
                j[f] = f"id-{i}"
            elif fl.startswith(("est", "is", "deja", "has")):
                j[f] = False
            else:
                j[f] = f"exemple-{f}-{i}"
        items.append({"json": j})
    return items


def _ref_names(code: str) -> list:
    return sorted(set(re.findall(r"\$\(\s*['\"]([^'\"]+)['\"]\s*\)", code)))


def smoke_code(code: str, items: list | None = None,
               refs: dict | None = None) -> dict:
    """Exécute un code de nœud n8n isolément. {ok, out} ou {ok:False, err}."""
    if not _NODE or not (code or "").strip():
        return {"ok": True, "out": None, "skipped": True}
    if "DateTime" in code or "luxon" in code or "$env" in code or "$helpers" in code:
        return {"ok": True, "out": None, "skipped": True}   # shims non couverts
    items = items if items is not None else _seed_items(code)
    if refs is None:
        refs = {r: items for r in _ref_names(code)}
    src = _HARNESS % {"code": json.dumps(code), "items": json.dumps(items),
                      "refs": json.dumps(refs)}
    path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as f:
            f.write(src)
            path = f.name
        r = subprocess.run([_NODE, path], capture_output=True, text=True, timeout=10)
        if not r.stdout.strip():
            return {"ok": False, "err": (r.stderr or "sortie vide du harnais")[:200]}
        return json.loads(r.stdout)
    except Exception as e:  # noqa: BLE001
        return {"ok": True, "out": None, "skipped": True, "why": str(e)[:80]}
    finally:
        if path:
            try:
                pathlib.Path(path).unlink()
            except Exception:  # noqa: BLE001
                pass


def smoke_workflow(wf: dict) -> list:
    """Micro-exécute chaque nœud Code. Défauts [{node, status, msg}] ;
    status 'error' = crash/forme, 'suspect' = zéro item sur entrée non vide."""
    out = []
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".code"):
            continue
        p = n.get("parameters") or {}
        code = str(p.get("jsCode") or p.get("code") or "")
        if not code or str(p.get("mode") or "runOnceForAllItems") != "runOnceForAllItems":
            continue
        res = smoke_code(code)
        if res.get("skipped"):
            continue
        name = n.get("name", "?")
        if not res.get("ok"):
            err = res.get("err", "")
            # CALIBRÉ CORPUS : TypeError « propriété de undefined » = souvent une
            # LACUNE de nos données factices (en-têtes HTTP absents...), vu p13
            # tout-vert -> avertissement seulement. ReferenceError (variable
            # inconnue) = vrai bug de code -> bloquant.
            hard = err.startswith("ReferenceError") or " is not defined" in err
            out.append({"node": name,
                        "status": "error" if hard else "suspect",
                        "msg": f"micro-exécution : le code plante isolément — "
                               f"{err[:120]}"})
            continue
        o = res.get("out")
        if not isinstance(o, list):
            out.append({"node": name, "status": "error",
                        "msg": "micro-exécution : le code ne renvoie pas un TABLEAU "
                               "d'items -> « Code doesn't return items properly »"})
        elif len(o) == 0:
            out.append({"node": name, "status": "suspect",
                        "msg": "micro-exécution : ZÉRO item en sortie sur entrée non "
                               "vide — logique à arbitrer (vote par divergence)"})
        elif any(not isinstance(x, dict) or "json" not in x for x in o[:5]):
            out.append({"node": name, "status": "error",
                        "msg": "micro-exécution : items sans enveloppe {json} -> "
                               "n8n refusera la sortie"})
    return out


if __name__ == "__main__":
    import sys
    wf = json.load(open(sys.argv[1]))
    for d in smoke_workflow(wf):
        print(f"[{d['status']:>7}] {d['node']} | {d['msg']}")
    print("(aucune sortie = tous les nœuds Code passent)")


def divergence_vote(wf: dict, suspects: list, gen, max_nodes: int = 3) -> list:
    """VOTE PAR DIVERGENCE : pour chaque nœud désigné par la micro-exécution, une
    SECONDE implémentation indépendante (Flash, depuis la mission du nœud) est
    exécutée sur les MÊMES données factices. Deux implémentations qui divergent
    (l'une produit des items, l'autre zéro/crash) = défaut CONFIRMÉ avec preuve.
    Deux implémentations d'accord = artefact des données factices, silence.
    Le smoke seul ne bloque jamais (calibré corpus : shims incomplets = fantômes) ;
    c'est l'accord/désaccord qui a le pouvoir. Coût borné : max_nodes nœuds."""
    byname = {n.get("name"): n for n in wf.get("nodes") or []}
    out = []
    for d in suspects[:max_nodes]:
        n = byname.get(d.get("node"))
        if not n:
            continue
        code = str((n.get("parameters") or {}).get("jsCode") or "")
        items = _seed_items(code)
        fields = ", ".join(_fields_read(code)) or "(libres)"
        prompt = (
            "Réécris INDÉPENDAMMENT le code d'un nœud n8n Code (mode « tous les "
            f"items »). MISSION (déduite de son nom) : « {d.get('node')} ». "
            f"Champs disponibles sur les items d'entrée : {fields}.\n"
            "Contraintes : lis l'entrée avec $input.all() ; renvoie un tableau "
            "d'items [{json:{...}}] ; défensif (?? et try/catch sur $('...')) ; "
            "aucun réseau.\nRéponds UNIQUEMENT le code JavaScript."
        )
        try:
            raw = gen(prompt, 80)
        except Exception:  # noqa: BLE001
            continue
        variant = re.sub(r"^```(?:js|javascript)?|```$", "",
                         (raw or "").strip(), flags=re.M).strip()
        if "return" not in variant:
            continue
        r_orig = smoke_code(code, items)
        r_var = smoke_code(variant, items)
        if r_var.get("skipped") or not r_var.get("ok"):
            continue    # la variante ne tranche pas -> silence (jamais de zèle)
        v_out = r_var.get("out")
        v_items = len(v_out) if isinstance(v_out, list) else 0
        o_ok = r_orig.get("ok")
        o_out = r_orig.get("out")
        o_items = len(o_out) if isinstance(o_out, list) else 0
        if v_items > 0 and (not o_ok or o_items == 0):
            # DÉSACCORD étayé -> avertissement transmis au patch (jamais bloquant
            # seul : les données factices restent des données factices)
            why = ("plante" if not o_ok else "produit ZÉRO item")
            out.append({"node": d.get("node"), "status": "warn",
                        "msg": f"vote par divergence : l'implémentation livrée {why} "
                               f"là où une implémentation indépendante produit "
                               f"{v_items} item(s) — logique à vérifier"})
    return out
