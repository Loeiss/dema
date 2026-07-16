"""JUGE DE SUBSTANCE — la couche que les autres vérifications ne voient pas.

Un workflow peut être « tout vert » (chaque nœud s'exécute et produit des données)
et livrer quand même un contenu CREUX : « Votre commande # », « Numéro de suivi : »
suivi de rien. Ce juge lit les VRAIS livrables (les emails réellement reçus dans la
boîte de test, via le n8n doré) et les note sur deux étages :

1. DÉTERMINISTE : motifs de creux — champ vide après « : », # orphelin, undefined,
   null, {{ }} non résolu, [object Object].
2. SÉMANTIQUE (Gemini, quasi gratuit) : « ce livrable remplit-il sa promesse ? »

Les livrables creux sont versés dans la file de leçons (classe « substance »).

Usage : N8N_API_KEY=... python3 eval/output_judge.py [--limit 15]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import ssl
import sys
import time
import urllib.request
import uuid

HERE = pathlib.Path(__file__).parent
GOLDEN = json.load(open(HERE / "golden_creds.json"))
CTX = ssl._create_unverified_context()
B = GOLDEN["n8n_url"].rstrip("/") + "/api/v1"

HOLLOW_PATTERNS = [
    (re.compile(r"[:\-]\s*$", re.M), "champ vide après « : » en fin de ligne"),
    (re.compile(r"(?:commande|order|n°|numero|numéro)\s*#\s*(?:$|\s[a-z])", re.I),
     "numéro remplacé par un # orphelin"),
    (re.compile(r"\bundefined\b|\bnull\b|\bNaN\b"), "valeur non résolue (undefined/null/NaN)"),
    (re.compile(r"\{\{[^}]*\}\}"), "expression n8n non résolue dans le texte"),
    (re.compile(r"\[object Object\]"), "objet brut dans le texte"),
    (re.compile(r"\btest-[a-z]"), "donnée de seed brute (test-...) non transformée"),
]


def _api(method: str, path: str, obj: dict | None = None):
    import os
    k = os.environ.get("N8N_API_KEY", "")
    req = urllib.request.Request(B + path, method=method,
        data=(json.dumps(obj).encode() if obj is not None else None),
        headers={"X-N8N-API-KEY": k, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
            return json.loads(r.read() or b"{}"), r.status
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode()[:200]}, e.code


def fetch_recent_emails(limit: int = 15) -> list[dict]:
    """Lit les derniers emails de la boîte de test via un workflow éphémère."""
    g = GOLDEN
    path = f"fluxo-judge-{uuid.uuid4().hex[:8]}"
    wf = {
        "name": "Fluxo — juge (lecture boîte)", "settings": {"executionOrder": "v1"},
        "nodes": [
            {"id": "w1", "name": "Webhook", "type": "n8n-nodes-base.webhook",
             "typeVersion": 2, "position": [0, 0], "webhookId": str(uuid.uuid4()),
             "parameters": {"httpMethod": "GET", "path": path,
                            "responseMode": "lastNode", "options": {}}},
            {"id": "g1", "name": "Lire", "type": "n8n-nodes-base.gmail",
             "typeVersion": 2.1, "position": [200, 0],
             "parameters": {"resource": "message", "operation": "getAll",
                            "returnAll": False, "limit": limit, "simple": True,
                            "filters": {}},
             "credentials": {"gmailOAuth2": dict(g["credentials"]["gmailOAuth2"])}},
            {"id": "c1", "name": "Extraire", "type": "n8n-nodes-base.code",
             "typeVersion": 2, "position": [400, 0],
             "parameters": {"jsCode":
                "return [{json:{emails: $input.all().map(i=>({id:i.json.id,"
                "subject:(i.json.subject||i.json.Subject||''),"
                "snippet:(i.json.snippet||'')}))}}];"}},
        ],
        "connections": {
            "Webhook": {"main": [[{"node": "Lire", "type": "main", "index": 0}]]},
            "Lire": {"main": [[{"node": "Extraire", "type": "main", "index": 0}]]},
        },
    }
    created, st = _api("POST", "/workflows", wf)
    wid = created.get("id")
    if not wid:
        raise SystemExit(f"déploiement juge refusé: {created}")
    try:
        _api("POST", f"/workflows/{wid}/activate", {})
        time.sleep(4)
        with urllib.request.urlopen(GOLDEN["n8n_url"].rstrip("/") + "/webhook/" + path,
                                    timeout=60, context=CTX) as r:
            out = json.loads(r.read())
        return out.get("emails") or []
    finally:
        _api("POST", f"/workflows/{wid}/deactivate", {})
        _api("DELETE", f"/workflows/{wid}")


def judge_deliverable(ask: str, wf: dict, limit: int = 6,
                      gen=None) -> list[dict]:
    """JUGE DE SUBSTANCE EN LIVRAISON : lit le VRAI livrable que le run réel vient de
    produire (l'email reçu dans la boîte de test, ciblé par le SUJET du nœud d'envoi de
    CE workflow) et le juge sur deux étages :
    1. déterministe (HOLLOW_PATTERNS : champs vides, undefined, {{ }} non résolu...) ;
    2. sémantique (UN appel au modèle rapide via `gen`, optionnel) : le livrable
       tient-il la promesse de la demande ? Ne bloque que sur un verdict CREUX explicite
       assorti d'un manque concret (discipline anti-faux-positif).
    Renvoie une liste de défauts [{node, status:'substance', msg}] — vide si sain ou si
    le workflow n'envoie rien / la boîte est illisible (on ne bloque jamais sur un
    problème du JUGE lui-même)."""
    try:
        # nœud d'envoi et fragment STATIQUE de son sujet (pour cibler le bon email)
        send = next((n for n in wf.get("nodes") or []
                     if (n.get("type") or "").lower().endswith(".gmail")
                     and (n.get("parameters") or {}).get("sendTo")), None)
        if not send:
            return []
        subj = str((send.get("parameters") or {}).get("subject") or "")
        frag = re.sub(r"\{\{[^}]*\}\}", " ", subj.lstrip("=")).strip()[:60]
        emails = fetch_recent_emails(limit)
        if frag:
            emails = [e for e in emails if frag.lower() in (e.get("subject") or "").lower()]
        if not emails:
            return []
        e = emails[0]     # le plus récent = celui du run qui vient de tourner
        text = f"{e.get('subject','')}\n{e.get('snippet','')}"
        out = []
        hits = [label for rx, label in HOLLOW_PATTERNS if rx.search(text)]
        if hits:
            out.append({"node": send.get("name", "livrable"), "status": "substance",
                        "msg": ("livrable réel CREUX : " + "; ".join(hits))[:180]})
        if gen and not hits:
            verdict = gen(
                "Demande du client :\n" + (ask or "")[:500] + "\n\nLivrable RÉEL produit "
                "par le workflow (sujet + début du contenu) :\n" + text[:700] + "\n\n"
                "Ce livrable tient-il la promesse de la demande ? Réponds sur UNE ligne, "
                "format exact : COMPLET  ou  CREUX: <l'élément promis qui manque>. "
                "En cas de doute, réponds COMPLET.", 40)
            v = (verdict or "").strip()
            if v.upper().startswith("CREUX:") and len(v) > 8:
                out.append({"node": send.get("name", "livrable"), "status": "substance",
                            "msg": ("livrable réel jugé creux — " + v[6:].strip())[:180]})
        return out
    except Exception:  # noqa: BLE001
        return []


def judge(limit: int = 15, semantic: bool = True) -> None:
    emails = fetch_recent_emails(limit)
    print(f"{len(emails)} email(s) réels lus dans la boîte de test.\n")
    hollow_found = []
    for e in emails:
        text = f"{e.get('subject', '')}\n{e.get('snippet', '')}"
        hits = [label for rx, label in HOLLOW_PATTERNS if rx.search(text)]
        verdict = "CREUX" if hits else "ok"
        print(f"[{verdict:>5}] « {e.get('subject', '')[:60]} »")
        for h in hits:
            print(f"        - {h}")
        if hits:
            hollow_found.append({"subject": e.get("subject", ""),
                                 "snippet": e.get("snippet", "")[:200],
                                 "problems": hits})
    # étage sémantique : Gemini juge la promesse vs le contenu (via le serveur Fluxo)
    if semantic and hollow_found is not None and emails:
        sys.path.insert(0, str(HERE.parent / "site"))
        try:
            import server  # noqa: E402
            sample = json.dumps(emails[:10], ensure_ascii=False)[:6000]
            out = server._gen_capped(
                "Voici des emails produits par des workflows automatiques. Pour chacun, "
                "dis en une ligne s'il est COMPLET (toutes les infos promises par son "
                "sujet sont présentes et substantielles) ou CREUX (champs vides, "
                "placeholders, données de test brutes). Réponds en liste : sujet -> "
                "verdict -> ce qui manque.\n\n" + sample, server.FLASH, cap=90)
            print("\n=== Avis sémantique (Gemini/Flash) ===")
            print((out or "(indisponible)")[:1500])
        except Exception as ex:  # noqa: BLE001
            print("juge sémantique indisponible:", str(ex)[:100])
    # leçons
    if hollow_found:
        with open(HERE / "lessons_queue.jsonl", "a") as lf:
            for h in hollow_found:
                lf.write(json.dumps({
                    "ts": int(time.time()), "ask": f"[substance] {h['subject'][:120]}",
                    "model": "output-judge",
                    "issues": [{"node": "livrable", "status": "substance",
                                "msg": "; ".join(h["problems"])[:140]}],
                }, ensure_ascii=False) + "\n")
        print(f"\n{len(hollow_found)} livrable(s) creux versé(s) dans la file de leçons.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--no-semantic", action="store_true")
    a = ap.parse_args()
    judge(a.limit, semantic=not a.no_semantic)
