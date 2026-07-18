"""Différenciation du catalogue : signature structurelle + groupes de variantes.
Chaque template reste UNE entrée ; les quasi-doublons sont groupés et chacun
porte ce qui le DISTINGUE de ses frères. Déterministe, 0 LLM."""
import json, collections, hashlib, pathlib

CAT = "/opt/fluxo/data/catalogue_templates.jsonl"
root = pathlib.Path("/opt/fluxo/data/templates")
entries = [json.loads(l) for l in open(CAT) if l.strip()]
sigs = {}
for e in entries:
    try:
        d = json.load(open(root / e["fichier"]))
        wf = d.get("workflow") or d
        types = [(x.get("type") or "").split(".")[-1]
                 for x in wf.get("nodes", []) if isinstance(x, dict)
                 and "stickyNote" not in str(x.get("type"))]
        sig = ">".join(types)
    except Exception:
        sig = "?"
    e["signature"] = hashlib.sha1(sig.encode()).hexdigest()[:10]
    e["chaine"] = sig[:200]
    sigs.setdefault(e["signature"], []).append(e)
n_groups = 0
for sig, group in sigs.items():
    if len(group) < 2:
        continue
    n_groups += 1
    # ce qui distingue chaque frère : mots-clés propres (absents chez les autres)
    for e in group:
        autres = set()
        for o in group:
            if o is not e:
                autres |= set(o["mots_cles"])
        propres = [m for m in e["mots_cles"] if m not in autres][:6]
        e["variante_de"] = f"groupe-{sig}({len(group)})"
        e["distinction"] = propres or [f"vues:{e['vues']}"]
with open(CAT, "w") as f:
    for e in entries:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
uniq = sum(1 for g in sigs.values() if len(g) == 1)
print(f"{len(entries)} entrées | {uniq} structurellement uniques | "
      f"{n_groups} groupes de variantes (chaque frère porte sa distinction)")
