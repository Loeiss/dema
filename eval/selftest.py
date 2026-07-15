"""Auto-amélioration Fluxo — batterie autonome + boucle de leçons.

Usage :
    python3 eval/selftest.py            # un passage complet (batterie + scoreboard)
    python3 eval/selftest.py --lessons  # analyse la file de leçons -> propositions de règles

Principe (la méthode appliquée à la main les 13 juillet, automatisée) :
1. BATTERIE : construit une série de cas variés (couvrant les classes connues :
   sans clé, comptes Google, hors-Google, seuils/IF, années, multi-sources,
   gros process) contre le serveur local, et note chaque build : durée, crédits,
   configs manquantes, échecs data.
2. SCOREBOARD : compare au passage précédent (eval/selftest_scoreboard.jsonl).
   Toute RÉGRESSION (plus de manques qu'avant sur un même cas) sort en code
   retour 1 -> visible en cron, mail, CI.
3. LEÇONS (--lessons) : regroupe les échecs récurrents de lessons_queue.jsonl
   (alimentée par CHAQUE build utilisateur imparfait) et rédige, via le modèle,
   des PROPOSITIONS de règles générales — écrites dans rules_proposals.md,
   JAMAIS appliquées seules : une règle n'entre dans _BUILD_SYS qu'après avoir
   re-passé la batterie sans régression (le garde-fou qui évite d'apprendre
   n'importe quoi).

À planifier : crontab -e ->
    0 3 * * * cd /Users/loeismaire/Desktop/n8n-verified && /usr/bin/python3 eval/selftest.py >> /tmp/fluxo_selftest.log 2>&1
"""
from __future__ import annotations

import json
import pathlib
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).parent
B = "http://127.0.0.1:8800"
SCOREBOARD = HERE / "selftest_scoreboard.jsonl"
LESSONS = HERE / "lessons_queue.jsonl"
PROPOSALS = HERE / "rules_proposals.md"
BADS = ("crash", "empty", "undefined", "empty_field", "error")

# Un cas par CLASSE de risque connue. En ajouter une à chaque nouvelle classe.
BATTERY = [
    ("sans-cle", "Chaque soir à 19h, récupère la météo de demain à Lyon (open-meteo) "
     "et envoie-la par email à test@example.invalid."),
    ("comptes-google", "Chaque lundi à 8h, lis mes rendez-vous de la semaine dans "
     "Google Calendar, mets-les en forme et ajoute une ligne par rendez-vous dans un "
     "nouveau Google Sheets « Semaine »."),
    ("hors-google", "Chaque matin, lis le flux RSS Le Monde, résume les 5 derniers "
     "titres et poste le résumé dans le canal Slack #veille."),
    ("seuil-si", "Toutes les 30 minutes, vérifie le cours de l'Ethereum en euros "
     "(CoinGecko) ; sous 2000 euros envoie une alerte email à test@example.invalid "
     "avec le prix, sinon rien."),
    ("annee-historique", "Chaque vendredi à 17h, récupère les dépenses 2023 de la "
     "commune de Chartres sur l'API OFGL et envoie le total par habitant par email "
     "à test@example.invalid."),
    ("multi-sources", "Chaque matin à 7h30 : prix Bitcoin et Ethereum (CoinGecko), "
     "météo à Marseille (open-meteo), 5 derniers titres France Info (RSS) ; assemble "
     "en un email clair envoyé à test@example.invalid."),
    ("gros-process", "Process complet déclenché par webhook avec l'identifiant d'un "
     "dossier : 1) lire la fiche via l'API Podio (app token au déploiement), 2) copier "
     "un modèle Google Sheets depuis Drive, 3) récupérer 3 années de données OFGL de "
     "la commune (nom dans la fiche), 4) écrire chaque année dans son onglet, "
     "5) calculer un score et si >= 80 envoyer un email de synthèse, sinon un email "
     "« à revoir », 6) mettre à jour la fiche Podio."),
]


def post(path: str, obj: dict, timeout: int = 60) -> dict:
    r = urllib.request.Request(B + path, data=json.dumps(obj).encode(),
                               headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=timeout).read())


def run_battery() -> int:
    rows = []
    for tag, ask in BATTERY:
        t0 = time.time()
        try:
            job = post("/api/build", {"ask": ask, "answers": "", "plan": "",
                                      "sources": []})["job"]
            d: dict = {}
            while time.time() - t0 < 720:
                d = post("/api/status", {"job": job})
                if d.get("done"):
                    break
                time.sleep(4)
        except Exception as e:  # noqa: BLE001
            rows.append({"tag": tag, "error": str(e)[:120], "cfg": 99, "bad": 99})
            continue
        ex = d.get("exec") or []
        c = d.get("costs") or {}
        rows.append({
            "tag": tag, "secs": int(time.time() - t0), "credits": c.get("total"),
            "nodes": len((d.get("workflow") or {}).get("nodes") or []),
            "cfg": len([e for e in ex if e.get("status") == "config"]),
            "bad": len([e for e in ex if e.get("status") in BADS]),
            "model": c.get("model"),
        })
        print(f"[{tag}] {rows[-1]}", flush=True)
    entry = {"ts": int(time.time()), "rows": rows}

    # comparaison au passage précédent : régression = sortie non-zéro
    prev = None
    if SCOREBOARD.exists():
        lines = SCOREBOARD.read_text().splitlines()
        if lines:
            prev = json.loads(lines[-1])
    with open(SCOREBOARD, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    regressions = []
    if prev:
        prev_by = {r["tag"]: r for r in prev["rows"]}
        for r in rows:
            p = prev_by.get(r["tag"])
            if p and (r["cfg"] + r["bad"]) > (p.get("cfg", 0) + p.get("bad", 0)):
                regressions.append(f"{r['tag']}: {p.get('cfg', 0) + p.get('bad', 0)} "
                                   f"-> {r['cfg'] + r['bad']} problèmes")
    total_bad = sum(r["cfg"] + r["bad"] for r in rows)
    print(f"\nTOTAL: {total_bad} problème(s) sur {len(rows)} cas."
          + (f"\nRÉGRESSIONS: {regressions}" if regressions else " Aucune régression."))
    return 1 if regressions else 0


def analyze_lessons() -> int:
    """Regroupe les échecs récurrents des builds utilisateurs -> propositions de
    règles générales (écrites, PAS appliquées : validation par batterie d'abord)."""
    if not LESSONS.exists():
        print("File de leçons vide : rien à analyser.")
        return 0
    cases = [json.loads(l) for l in LESSONS.read_text().splitlines() if l.strip()]
    if not cases:
        print("File de leçons vide.")
        return 0
    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(HERE.parent / "site"))
    import server  # noqa: E402
    # CARTE COMPLÈTE d'abord (déterministe, toutes les leçons) : les propositions ciblent
    # les vraies LACUNES classées par fréquence, plus une fenêtre arbitraire des 40 dernières.
    cov_map = ""
    try:
        import coverage as _cov  # noqa: E402
        res = _cov.analyze()
        gaps = [r for r in res["classes"] if r["gap"] and r["count"] >= 5]
        cov_map = ("=== CARTE DE COUVERTURE (toutes les leçons) ===\n"
                   + _cov.report_md(res) + "\n\nLACUNES à combler en priorité : "
                   + ", ".join(f"{g['label']} ({g['count']})" for g in gaps) + "\n\n")
    except Exception:  # noqa: BLE001
        cov_map = ""
    corpus = json.dumps(cases[-40:], ensure_ascii=False)[:9000]
    prompt = (
        "Voici la CARTE des échecs récurrents d'un générateur de workflows n8n, puis un "
        "échantillon détaillé. Concentre-toi sur les LACUNES signalées (classes fréquentes "
        "SANS mécanisme de convergence). Pour chacune, propose UNE règle de génération "
        "courte et générale (consigne système) OU UNE vérification déterministe. N'invente "
        "pas de classe absente des données. Réponds en français, markdown : "
        "## Classe -> cause -> règle/vérif proposée.\n\n"
        f"{cov_map}=== ÉCHANTILLON DÉTAILLÉ ===\n{corpus}")
    out = server._gen_capped(prompt, server.SONNET, cap=120)
    if not out:
        print("Analyse indisponible (modèle muet).")
        return 1
    stamp = time.strftime("%Y-%m-%d %H:%M")
    with open(PROPOSALS, "a") as f:
        f.write(f"\n\n# Propositions du {stamp} ({len(cases)} cas en file)\n{out}\n")
    print(f"Propositions écrites dans {PROPOSALS} — à valider par la batterie "
          "AVANT toute entrée dans _BUILD_SYS.")
    return 0


if __name__ == "__main__":
    if "--lessons" in sys.argv:
        raise SystemExit(analyze_lessons())
    raise SystemExit(run_battery())
