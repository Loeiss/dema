"""DÉCOUPE AUTOMATIQUE de fragments — le vocabulaire du composeur grossit tout seul.

Chaque squelette PROUVÉ de la bibliothèque est découpé le long de sa COLONNE
VERTÉBRALE (le chemin main principal) en segments de même catégorie
(DECLENCHEUR / SOURCE / TRANSFORM / MEMOIRE / IA / ENVOI / STOCKAGE / REPONSE).
Les nœuds hors-colonne (branche rejet d'un IF, sous-nœud modèle d'un agent,
branche create du motif trouver-ou-créer) voyagent avec le fragment de leur
ancêtre sur la colonne. Le motif trouver-ou-créer est reconnu par ses noms/ids
et groupé en UN fragment STOCKAGE, jamais coupé en deux.

La bibliothèque de squelettes grossit toute seule (promotion des tout-verts) ->
le vocabulaire du composeur suit, sans découpe manuelle.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))

from atlas import cat  # noqa: E402

# nœuds du motif trouver-ou-créer : toujours groupés en STOCKAGE
_MOTIF_NAME = re.compile(
    r"^(Trouver feuille|Id feuille|Feuille .*existe|Feuille \(id\)|Recombiner items|"
    r"Créer (Google )?Sheet|Écrire|Ajouter lignes|Create Log Spreadsheet|"
    r"Write to Log Sheet)", re.I)
_GLUE = {"AIGUILLAGE", "FUSION", "BOUCLE", "PLOMBERIE"}

# Une partie du catalogue n8n utilise HTTP Request avec un credential préconfiguré
# plutôt qu'un type de nœud ``shopify`` ou ``zendesk``. Le type seul ne suffit donc
# pas à indexer la capacité métier d'un fragment : le domaine, le credential et les
# paramètres font aussi partie de la preuve.
_SERVICE_MARKERS: dict[str, tuple[str, ...]] = {
    "shopify": ("shopify", "myshopify.com"),
    "woocommerce": ("woocommerce", "wc-api", "wc/v3"),
    "zendesk": ("zendesk", "zendesk.com/api"),
    "slack": ("slack", "slack.com/api"),
    "hubspot": ("hubspot", "hubapi.com"),
    "salesforce": ("salesforce", "salesforce.com"),
    "pipedrive": ("pipedrive", "api.pipedrive.com"),
    "airtable": ("airtable", "api.airtable.com"),
}


def service_tags(value: object) -> tuple[str, ...]:
    """Return explicit service tags evidenced by a workflow fragment.

    ``value`` may be raw user text or a list of n8n nodes.  Matching the full
    serialised node catches a Shopify HTTP Request authenticated with
    ``shopifyApi`` as well as native app nodes.  Tags are deliberately conservative:
    an unknown generic URL receives no integration label.
    """
    if isinstance(value, str):
        blob = value.lower()
    else:
        blob = json.dumps(value, ensure_ascii=False).lower()
    return tuple(name for name, markers in _SERVICE_MARKERS.items()
                 if any(marker in blob for marker in markers))


def _macro(n: dict, first_work: bool) -> str:
    """Catégorie macro d'un nœud pour la découpe."""
    if str(n.get("id", "")).startswith(("idem-", "read-")) or \
            _MOTIF_NAME.match(n.get("name") or ""):
        return "STOCKAGE"
    c = cat(n.get("type") or "")[0]
    if c == "SERVICE":                      # app non classée : source si en tête
        return "SOURCE" if first_work else "ENVOI"
    return c


def _spine(wf: dict) -> list:
    """Colonne vertébrale : depuis le déclencheur, suivre main[0] (1er lien)."""
    nodes = {n.get("name"): n for n in wf.get("nodes") or []}
    conns = wf.get("connections") or {}
    trig = None
    for n in wf.get("nodes") or []:
        if cat(n.get("type") or "")[0] == "DECLENCHEUR":
            trig = n.get("name")
            break
    if not trig:
        return []
    spine, cur, seen = [], trig, set()
    while cur and cur not in seen:
        seen.add(cur)
        spine.append(cur)
        outs = (conns.get(cur, {}).get("main") or [[]])
        nxt = None
        for l in (outs[0] or []):
            if l and l.get("node") in nodes:
                nxt = l["node"]
                break
        cur = nxt
    return spine


def _attach_sides(wf: dict, spine: list) -> dict:
    """Nœud hors-colonne -> nœud de colonne auquel il se rattache (branche rejet,
    branche create, sous-nœud modèle...). Parcours avant (successeurs) ET arrière
    (les sous-nœuds ai_* pointent VERS leur propriétaire)."""
    conns = wf.get("connections") or {}
    names = {n.get("name") for n in wf.get("nodes") or []}
    succ: dict = {}
    pred_non_main: dict = {}
    for s, cc in conns.items():
        for ctype, outs in cc.items():
            for arr in (outs or []):
                for l in (arr or []):
                    if not l or l.get("node") not in names:
                        continue
                    succ.setdefault(s, []).append(l["node"])
                    if ctype != "main":
                        pred_non_main.setdefault(l["node"], []).append(s)
    owner: dict = {}
    on_spine = set(spine)
    for anchor in spine:
        stack = [anchor]
        while stack:
            x = stack.pop()
            for y in succ.get(x, []) + (pred_non_main.get(x) or []):
                if y in on_spine or y in owner:
                    continue
                owner[y] = anchor
                stack.append(y)
    return owner


def mine_fragments(entries: list) -> dict:
    """Fragments auto depuis les squelettes. entries = lignes de skeletons.jsonl."""
    frags: dict = {}
    seen_sig: set = set()
    for e in entries:
        wf = e.get("workflow") or {}
        intent = e.get("intent") or ""
        spine = _spine(wf)
        if len(spine) < 2:
            continue
        owner = _attach_sides(wf, spine)
        byname = {n.get("name"): n for n in wf.get("nodes") or []}
        conns = wf.get("connections") or {}
        # segments : coupures aux changements de catégorie macro sur la colonne
        # (la glue AIGUILLAGE/FUSION/BOUCLE reste collée au segment COURANT)
        segs: list = []
        cur_cat, cur_nodes = None, []
        first_work = True
        for i, nm in enumerate(spine):
            n = byname[nm]
            c = _macro(n, first_work and i > 0)
            if i > 0:
                first_work = first_work and c in _GLUE
            if c in _GLUE and cur_nodes:
                cur_nodes.append(nm)
                continue
            if c == cur_cat and cur_nodes:
                cur_nodes.append(nm)
            else:
                if cur_nodes:
                    segs.append((cur_cat, cur_nodes))
                cur_cat, cur_nodes = c, [nm]
        if cur_nodes:
            segs.append((cur_cat, cur_nodes))
        # slug lisible du squelette source
        slug = re.sub(r"[^a-z0-9]+", "_", (e.get("name") or intent)[:28].lower()).strip("_")
        trig_name = spine[0]
        for k, (c, seg_nodes) in enumerate(segs):
            all_nodes = list(seg_nodes)
            extra_from_trigger = []
            for side, anc in owner.items():
                if anc in seg_nodes:
                    all_nodes.append(side)
                    # branche parallèle démarrée AU DÉCLENCHEUR (dédup CRM)
                    for arr in (conns.get(trig_name, {}).get("main") or []):
                        if any(l and l.get("node") == side for l in (arr or [])):
                            extra_from_trigger.append(side)
            sig = (c, tuple(sorted((byname[x].get("type") or "") for x in all_nodes)))
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            has_respond = any((byname[x].get("type") or "").endswith(".respondToWebhook")
                              for x in all_nodes)
            key = f"{slug[:20]}_{c.lower()}_{k}"
            frags[key] = {
                "src": intent, "nodes": all_nodes,
                "entry": None if c == "DECLENCHEUR" else seg_nodes[0],
                "exit": seg_nodes[-1], "categorie": c, "auto": True,
                "has_respond": has_respond,
                "extra_from_trigger": extra_from_trigger or None,
                "services": service_tags([byname[x] for x in all_nodes]),
                "desc": c.lower() + " : " + ", ".join(seg_nodes[:3])
                        + ("..." if len(seg_nodes) > 3 else ""),
            }
    return frags


if __name__ == "__main__":
    entries = [json.loads(l) for l in
               (HERE.parent / "data" / "skeletons.jsonl").read_text().splitlines()
               if l.strip()]
    fr = mine_fragments(entries)
    from collections import Counter
    print(f"{len(fr)} fragments minés depuis {len(entries)} squelettes")
    print(Counter(f["categorie"] for f in fr.values()))
    for k, f in list(fr.items())[:12]:
        print(f"  {k:42s} [{f['categorie']:>10s}] {len(f['nodes'])}n  {f['desc'][:60]}")
