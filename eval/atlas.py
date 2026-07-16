"""ATLAS — cartographie de l'espace RÉEL des workflows n8n (9 156 templates marketplace).

Directive Loeis (16/07) : « regarde les 9 000 templates et établis des liens entre eux —
là tu maps quasiment tout ce qui est possible. » Chaque template est réduit à sa CHAÎNE
de catégories de modules (le long du chemin principal, topologie réelle), puis on
agrège : quelles chaînes existent, à quelle fréquence (brute et pondérée popularité),
quels services occupent chaque catégorie, et quelles transitions catégorie->catégorie
sont légales/fréquentes (la grammaire du câblage).

Sorties :
  data/chain_atlas.json  — l'atlas complet (chaînes, exemples, services, transitions)
  stdout                 — la synthèse (couverture top-K, services dominants)
"""
from __future__ import annotations

import collections
import glob
import json
import pathlib
import re

HERE = pathlib.Path(__file__).parent
TPL = HERE.parent / "data" / "templates"
LIB = HERE.parent / "data" / "recipe_library.json"
OUT = HERE.parent / "data" / "chain_atlas.json"

_SEND = ("gmail", "slack", "telegram", "emailsend", "discord", "whatsapp", "twilio",
         "mattermost", "pushover", "sendgrid", "mailjet", "emailsendsmtp")
_STORE = ("googlesheets", "googledrive", "googledocs", "airtable", "notion", "postgres",
          "mysql", "mongodb", "supabase", "redis", "s3", "awss3", "nocodb", "baserow")
_SRC_HINT = ("httprequest", "rssfeedread", "hubspot", "graphql", "spreadsheetfile",
             "readbinaryfile", "ftp", "imap", "shopify", "stripe", "woocommerce",
             "salesforce", "pipedrive", "jira", "github", "gitlab", "clickup",
             "trello", "asana", "calendly", "typeform", "googlecalendar", "youtube",
             "twitter", "linkedin", "openweathermap", "coingecko")
_IA = ("googlegemini", "openai", "anthropic", "mistral", "ollama", "cohere",
       "huggingface", "lmchat", "chainllm", "agent", "chattrigger")


def cat(t: str) -> tuple:
    """(catégorie, service) d'un type de nœud."""
    s = (t or "").lower().split(".")[-1]
    if s == "cron" or s == "scheduletrigger" or s == "intervaltrigger":
        return ("DECLENCHEUR", "cron")
    if s == "webhook":
        return ("DECLENCHEUR", "webhook")
    if s.endswith("trigger"):
        return ("DECLENCHEUR", s[:-7] or "?")
    if s == "respondtowebhook":
        return ("REPONSE", "webhook")
    if any(k in s for k in _IA):
        return ("IA", s)
    if s in ("code", "function", "functionitem", "set", "itemlists", "datetime",
             "splitout", "aggregate", "summarize", "converttofile",
             "extractfromfile", "html", "htmlextract", "xml", "markdown", "crypto",
             "editimage", "renamekeys"):
        return ("TRANSFORM", s)
    if s in ("if", "switch", "filter"):
        return ("AIGUILLAGE", s)
    if s == "merge":
        return ("FUSION", s)
    if s in ("splitinbatches", "wait", "limit"):
        return ("BOUCLE", s)
    if any(s.startswith(k) or s == k for k in _SEND):
        return ("ENVOI", s)
    if any(s.startswith(k) or s == k for k in _STORE):
        return ("STOCKAGE", s)
    if any(s.startswith(k) or s == k for k in _SRC_HINT):
        return ("SOURCE", s)
    if s in ("noop", "stickynote", "stopanderror", "errortrigger", "executeworkflow"):
        return ("PLOMBERIE", s)
    return ("SERVICE", s)   # nœud d'app non classé : source OU action selon position


def main_chain(wf: dict) -> tuple:
    """Chaîne de catégories le long du chemin principal (topologie réelle) + services."""
    nodes = {n.get("name"): n for n in wf.get("nodes") or []}
    conns = wf.get("connections") or {}
    incoming = collections.Counter()
    for _s, cc in conns.items():
        if not isinstance(cc, dict):
            continue
        for o in (cc.get("main") or []):
            for l in (o or []):
                if l:
                    incoming[l.get("node")] += 1
    # départ : déclencheur, sinon nœud sans entrée
    starts = [nm for nm, n in nodes.items()
              if cat(n.get("type", ""))[0] == "DECLENCHEUR"] or \
             [nm for nm in nodes if incoming[nm] == 0]
    if not starts:
        return (), ()
    seq, services, seen = [], [], set()
    cur = starts[0]
    for _ in range(60):
        if cur in seen or cur not in nodes:
            break
        seen.add(cur)
        c, svc = cat(nodes[cur].get("type", ""))
        if c != "PLOMBERIE":
            if not seq or seq[-1] != c:
                seq.append(c)
            if c in ("SOURCE", "ENVOI", "STOCKAGE", "SERVICE", "IA", "DECLENCHEUR"):
                services.append(f"{c}:{svc}")
        _cc = conns.get(cur) or {}
        outs = ([l.get("node") for o in (_cc.get("main") or [])
                 for l in (o or []) if l] if isinstance(_cc, dict) else [])
        if not outs:
            break
        # chemin principal = première branche ; les branches recombinent souvent en aval
        cur = outs[0]
    return tuple(seq), tuple(services)


def build() -> dict:
    lib = {e["id"]: e for e in json.load(open(LIB))}
    chains = collections.Counter()
    chains_views = collections.Counter()
    by_chain_examples = collections.defaultdict(list)
    by_chain_services = collections.defaultdict(collections.Counter)
    by_chain_words = collections.defaultdict(collections.Counter)
    transitions = collections.Counter()
    service_freq = collections.Counter()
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
        seq, services = main_chain(wf)
        if not seq:
            continue
        n_ok += 1
        key = "→".join(seq)
        chains[key] += 1
        chains_views[key] += max(views, 1)
        if len(by_chain_examples[key]) < 5:
            by_chain_examples[key].append(
                {"id": tid, "name": (meta.get("name") or "")[:80], "views": views})
        for s in services:
            by_chain_services[key][s] += 1
            service_freq[s] += 1
        for w in re.findall(r"[a-zà-ÿ]{4,}", (meta.get("name") or "").lower()):
            by_chain_words[key][w] += 1
        for a, b in zip(seq, seq[1:]):
            transitions[(a, b)] += 1
    atlas = {
        "n_templates": n_ok,
        "chains": [
            {"chain": k, "count": chains[k], "views": chains_views[k],
             "examples": by_chain_examples[k],
             "top_services": by_chain_services[k].most_common(8),
             "keywords": [w for w, _ in by_chain_words[k].most_common(10)]}
            for k, _ in chains.most_common()],
        "transitions": [{"from": a, "to": b, "count": c}
                        for (a, b), c in transitions.most_common()],
        "services": service_freq.most_common(),
    }
    OUT.write_text(json.dumps(atlas, ensure_ascii=False))
    return atlas


if __name__ == "__main__":
    a = build()
    n = a["n_templates"]
    print(f"{n} templates cartographiés -> {len(a['chains'])} chaînes distinctes")
    # couverture : combien de chaînes pour couvrir X% (brut et pondéré popularité)
    tot = sum(c["count"] for c in a["chains"])
    totv = sum(c["views"] for c in a["chains"])
    for label, keyf, total in (("brut", "count", tot), ("pondéré popularité", "views", totv)):
        cum = 0
        marks = {}
        for i, c in enumerate(a["chains"] if label == "brut" else
                              sorted(a["chains"], key=lambda x: -x["views"])):
            cum += c[keyf]
            for pct in (50, 80, 90, 95):
                if pct not in marks and cum >= total * pct / 100:
                    marks[pct] = i + 1
        print(f"couverture ({label}) : " + "  ".join(
            f"{p}% avec {marks.get(p, '?')} chaînes" for p in (50, 80, 90, 95)))
    print("\nTop 12 chaînes (brut) :")
    for c in a["chains"][:12]:
        print(f"  {c['count']:4}x  {c['chain'][:90]}")
    print("\nTop 20 services (toutes catégories) :")
    for s, ct in a["services"][:20]:
        print(f"  {ct:5}  {s}")
    print("\nTop 12 transitions (la grammaire du câblage) :")
    for t in a["transitions"][:12]:
        print(f"  {t['count']:5}  {t['from']} -> {t['to']}")
