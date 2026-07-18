"""CATALOGUE COMPLET des templates — chaque workflow nommé précisément, avec ses
points d'attention, retrouvable depuis une demande exacte. Les 9 155, pas
seulement les certifiés (l'hétérogénéité = couverture). Déterministe, 0 LLM."""
import json, pathlib, re

root = pathlib.Path("/opt/fluxo/data/templates")
root2 = pathlib.Path("/opt/fluxo/data/templates_github")
state = json.load(open("/opt/fluxo/data/certify_state.json"))
certified = set(str(x) for x in state["certified"])
OUT = "/opt/fluxo/data/catalogue_templates.jsonl"

_KEYLESS = ("code", "set", "if", "merge", "noop", "splitout", "aggregate", "limit",
            "html", "markdown", "filter", "sort", "itemlists", "datetime", "crypto",
            "xml", "extractfromfile", "converttofile", "summarize", "removeduplicates")

def points_attention(wf, types):
    pa = []
    if any(t.endswith(".wait") for t in types):
        pa.append("contient une attente (délai réel à l'exécution)")
    if any(t.endswith(".executeworkflow") for t in types):
        pa.append("appelle un sous-workflow (à fournir)")
    if any(t.endswith(".httprequest") for t in types):
        urls = [str((n.get("parameters") or {}).get("url") or "")
                for n in wf["nodes"] if (n.get("type") or "").lower().endswith(".httprequest")]
        hosts = sorted({re.sub(r"^https?://([^/]+).*", r"\1", u)[:40]
                        for u in urls if u.startswith("http")})
        if hosts:
            pa.append("API externe : " + ", ".join(hosts[:4]))
    ncode = sum(1 for t in types if t.endswith(".code"))
    if ncode >= 3:
        pa.append(f"{ncode} nœuds de code (logique dense, à relire)")
    if any("agent" in t for t in types):
        pa.append("agent IA (comportement non déterministe)")
    creds = sorted({ct for n in wf["nodes"]
                    for ct in (n.get("credentials") or {})})
    if creds:
        pa.append("comptes requis : " + ", ".join(c[:22] for c in creds[:6]))
    return pa

def mots_cles(d, wf):
    txt = " ".join([str(d.get("name") or ""), str(d.get("description") or "")[:300],
                    " ".join(n.get("name") or "" for n in wf["nodes"])]).lower()
    mots = set(re.findall(r"[a-zà-ÿ]{4,}", txt))
    stop = {"avec", "pour", "dans", "vers", "chaque", "quand", "your", "with",
            "from", "into", "that", "this", "then", "when", "workflow", "node",
            "automatically", "automation", "data", "using", "template"}
    return sorted(mots - stop)[:30]

n = 0
with open(OUT, "w") as out:
    _all = sorted(root.glob("*.json")) + (sorted(root2.glob("*.json"))
                                          if root2.exists() else [])
    for f in _all:
        try:
            d = json.load(open(f))
        except Exception:
            continue
        if isinstance(d, list):
            continue
        wf = d.get("workflow") or d
        if not isinstance(wf, dict) or not isinstance(wf.get("nodes"), list):
            continue
        nodes = [x for x in wf["nodes"] if isinstance(x, dict)]
        if not nodes:
            continue
        wf = {"nodes": nodes, "connections": wf.get("connections") or {}}
        types = [(x.get("type") or "").lower() for x in nodes]
        tid = str(d.get("id") or f.stem)
        services = sorted({t.split(".")[-1] for t in types
                           if t.split(".")[-1] not in _KEYLESS
                           and not t.endswith("trigger")
                           and "stickynote" not in t})[:12]
        trig = ("planifié" if any(t.endswith((".scheduletrigger", ".cron")) for t in types)
                else "webhook" if any(t.endswith(".webhook") for t in types)
                else "événement" if any("trigger" in t and not t.endswith(".manualtrigger")
                                       for t in types)
                else "manuel")
        entry = {
            "id": tid,
            "nom": str(d.get("name") or "")[:120],
            "description": str(d.get("description") or "")[:280],
            "certifie": tid in certified,
            "declencheur": trig,
            "taille": len(nodes),
            "services": services,
            "points_attention": points_attention(wf, types),
            "mots_cles": mots_cles(d, wf),
            "vues": d.get("totalViews") or d.get("views") or 0,
            "fichier": f.name,
        }
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
        n += 1
print("catalogue écrit:", n, "entrées ->", OUT)
