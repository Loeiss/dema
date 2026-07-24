"""Campagne de durcissement de masse — corpus de prompts réels contre Fluxo.

Usage :
    python3 eval/campaign.py --budget 5          # lance, s'arrête à ~5 € de jetons
    python3 eval/campaign.py --budget 20 --resume  # reprend où on en était
    python3 eval/campaign.py --report             # bilan du dernier passage

Principe : chaque prompt du corpus (eval/corpus_market.jsonl, demandes réelles
récoltées sur Upwork/Fiverr/Codeur/communauté n8n) est construit par le serveur
local. Chaque build alimente déjà l'auto-apprentissage (recette si tout-vert,
leçon sinon). La campagne ajoute : le PLAFOND EN EUROS (décompte sur les crédits
réels, 1 cr ≈ 0,0005 $ de COGS interne ; on convertit prudemment à 0,001 €/cr
pour couvrir les retries), la reprise, et le rapport par classe.

Après une campagne : python3 eval/selftest.py --lessons  -> propositions de
règles générales depuis les échecs groupés, à valider par la batterie.
"""
from __future__ import annotations

import argparse
import threading
from concurrent.futures import ThreadPoolExecutor
import json
import pathlib
import time
import urllib.request

HERE = pathlib.Path(__file__).parent
B = "http://127.0.0.1:8800"
CORPUS = HERE / "corpus_market.jsonl"
STATE = HERE / "campaign_state.json"
RESULTS = HERE / "campaign_results.jsonl"
BADS = ("crash", "empty", "undefined", "empty_field", "error")
EUR_PER_CREDIT = 0.001   # conversion prudente crédits -> euros de COGS OpenRouter


def post(path: str, obj: dict, timeout: int = 60) -> dict:
    r = urllib.request.Request(B + path, data=json.dumps(obj).encode(),
                               headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=timeout).read())

def _answers_for(ask: str, use_model: bool = False) -> str:
    """CLIENT FICTIF : répond aux questions du build avec les ressources de TEST.
    Sans ça, toute demande exigeant une donnée client (URL du site, compte...) est
    condamnée au rouge (vu run impact 19/07 : 'page tarifs de MON site' -> URL vide).
    En usage réel, c'est le client qui répond — la campagne doit faire pareil."""
    try:
        qs = post("/api/questions", {"ask": ask}).get("questions") or []
    except Exception:  # noqa: BLE001
        return ""
    if not qs:
        return ""
    try:
        import json as _j
        res = _j.load(open(HERE / "golden_creds.json")).get("resources") or {}
        # Par défaut, la campagne est déterministe : les questions ne doivent pas
        # consommer un second appel LLM avant même de mesurer le générateur. Les
        # options proposées par l'intake donnent une réponse client réaliste et
        # reproductible ; les questions libres reçoivent une ressource de banc.
        if not use_model:
            answers = []
            fallback = ("Utiliser les ressources de test : canal Slack #general, "
                        "classeur Google Sheets « Fluxo Test », dossier Drive « Fluxo Test ».")
            for q in qs[:6]:
                label = str(q.get("q") or "Question")[:180]
                options = q.get("opts") or []
                choice = str(options[0]) if options else fallback
                answers.append(f"{label} : {choice}")
            return " | ".join(answers)[:1200]

        import sys
        sys.path.insert(0, str(HERE))
        from harness import gen_openrouter
        persona = (
            "Tu es le CLIENT (PME française). Réponds à chaque question en UNE ligne "
            "concrète, avec ces ressources réelles de test quand c'est pertinent :\n"
            f"- URL de mon site / page tarifs : https://72-60-88-134.sslip.io/credits.html\n"
            f"- mon email : {res.get('testEmail', 'test@example.com')}\n"
            "- canal Slack : #general ; classeur Google Sheets : « Fluxo Test » ; "
            "dossier Drive : « Fluxo Test »\n"
            "- si on te demande un compte/outil que tu n'as pas : réponds « pas encore, "
            "propose une alternative simple ».\n\nQUESTIONS :\n"
            + "\n".join(f"{k+1}. {_j.dumps(q, ensure_ascii=False)[:200]}"
                         for k, q in enumerate(qs[:6]))
            + "\n\nRéponds au format : 1. ... 2. ... (rien d'autre)")
        txt, _ = gen_openrouter(persona, "deepseek/deepseek-v4-flash")
        return (txt or "").strip()[:1200]
    except Exception:  # noqa: BLE001
        return ""



def load_corpus(path: pathlib.Path = CORPUS, split: str | None = None) -> list[dict]:
    """Load a curriculum slice without ever mixing dev and holdout prompts."""
    if not path.exists():
        raise SystemExit(f"Corpus absent : {path} (lancer d'abord la récolte).")
    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    if split:
        rows = [row for row in rows if row.get("split") == split]
    if not rows:
        raise SystemExit(f"Aucun prompt pour split={split!r} dans {path}.")
    return rows


def run(budget_eur: float, resume: bool, live: bool = False, workers: int = 1,
        corpus_path: pathlib.Path = CORPUS, state_path: pathlib.Path = STATE,
        results_path: pathlib.Path = RESULTS, split: str | None = None,
        ai_answers: bool = False) -> None:
    # Les campagnes de curriculum s'isolent dans eval/results/<nom>. Créer les
    # parents avant le premier résultat évite qu'un build terminé reste bloqué au
    # moment même où il devrait devenir une leçon persistante.
    state_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    corpus = load_corpus(corpus_path, split)
    progress_path = state_path.with_name(state_path.stem + "_progress.json")
    progress_lock = threading.Lock()

    def _progress(**values) -> None:
        """Persist campaign liveness independently from completed results."""
        values.setdefault("ts", int(time.time()))
        with progress_lock:
            progress_path.write_text(json.dumps(values, ensure_ascii=False) + "\n")
    done: set[str] = set()
    spent = 0.0
    if resume and state_path.exists():
        st = json.loads(state_path.read_text())
        done, spent = set(st.get("done", [])), st.get("spent_eur", 0.0)
        print(f"Reprise : {len(done)} déjà faits, {spent:.2f} € déjà dépensés.")
    todo = [c for c in corpus if c["id"] not in done]
    _progress(status="starting", total=len(corpus), remaining=len(todo),
              split=split, corpus=str(corpus_path))
    print(f"{len(todo)} prompt(s) à passer, plafond {budget_eur:.2f} €, "
          f"{workers} en parallèle.")
    lock = threading.Lock()
    live_lock = threading.Lock()   # le petit VPS n8n encaisse UNE exécution à la fois
    state = {"spent": spent, "done": done}

    def _one(c):
        with lock:
            if state["spent"] >= budget_eur:
                return
        t0 = time.time()
        try:
            _progress(status="answering", id=c["id"], elapsed=0)
            _ans = _answers_for(c["prompt"], use_model=ai_answers)
            job = post("/api/build", {"ask": c["prompt"], "answers": _ans,
                                       "plan": "", "sources": []})["job"]
            _progress(status="building", id=c["id"], job=job, elapsed=0)
            d = {}
            while time.time() - t0 < 720:
                d = post("/api/status", {"job": job})
                _progress(status="verifying", id=c["id"], job=job,
                          elapsed=int(time.time() - t0), done=bool(d.get("done")),
                          log_tail=str(d.get("log") or "")[-500:])
                if d.get("done"):
                    break
                time.sleep(4)
        except Exception as e:  # noqa: BLE001
            _progress(status="failed", id=c["id"], elapsed=int(time.time() - t0),
                      error=str(e)[:200])
            print(f"[{c['id']}] ERREUR RÉSEAU {e}", flush=True)
            return
        ex = d.get("exec") or []
        cost = d.get("costs") or {}
        credits = cost.get("total") or 0
        row = {
            "id": c["id"], "domain": c.get("domain"),
            "complexity": c.get("complexity"), "source": c.get("source"),
            "secs": int(time.time() - t0), "credits": credits,
            "model": cost.get("model"),
            "nodes": len((d.get("workflow") or {}).get("nodes") or []),
            "cfg": len([e for e in ex if e.get("status") == "config"]),
            "bad": len([e for e in ex if e.get("status") in BADS]),
            "issues": [f"{e.get('node')}: {str(e.get('msg'))[:80]}"
                       for e in ex if e.get("status") in BADS
                       or e.get("status") == "config"][:6],
        }
        # traçabilité : une erreur serveur (build interrompu par un redémarrage...)
        # doit être LISIBLE dans la ligne, pas seulement déduite de nodes=0 (vu p03)
        if d.get("error"):
            row["error"] = str(d["error"])[:120]
        # VALIDATEUR CLIENT v1 (juge FIGÉ — décision du 18/07) : le verdict
        # représentatif de la réalité livrée, versionné pour comparabilité.
        try:
            from validator_client import VALIDATOR_VERSION, validate
            _DELIV = (".gmail", ".slack", ".telegram", ".googlesheets", ".notion",
                      ".googledocs", ".googledrive", ".googlecalendar",
                      ".respondtowebhook", ".httprequest")
            _types = {n.get("name"): (n.get("type") or "").lower()
                      for n in (d.get("workflow") or {}).get("nodes") or []}
            _out = " | ".join(e.get("sample", "") for e in ex
                              if e.get("sample")
                              and _types.get(e.get("node"), "").endswith(_DELIV))[:2500]
            _v = validate(c["prompt"], d.get("workflow") or {}, ex, _out)
            row["client"] = _v["verdict"]
            row["validator"] = VALIDATOR_VERSION
            row["exigences_ko"] = [e["exigence"] for e in _v["exigences"]
                                   if e["verdict"] == "echec"][:4]
            # TOUTES les exigences avec verdict+preuve (le 1er run de référence n'a
            # pas su dire POURQUOI 19 conditionnels — l'instrument doit tout garder)
            row["exigences"] = [{"e": e["exigence"][:60], "v": e["verdict"],
                                 "p": e["preuve"][:80]} for e in _v["exigences"]][:8]
        except Exception:  # noqa: BLE001
            pass
        # CONTRÔLE PRÊT-POUR-PROD (statique) : les classes que le test dynamique ne
        # peut pas voir (idempotence, retry, credential complet, merge, refs gardées).
        try:
            import sys as _sys2
            _sys2.path.insert(0, str(HERE))
            from prod_lint import lint as _plint
            _pd = _plint(d.get("workflow") or {})
        except Exception:  # noqa: BLE001
            _pd = []
        row["prod"] = sum(1 for x in _pd if x.get("sev") == "haut")
        row["prod_issues"] = [f"{x['node']}: [{x['cls']}] {x['msg'][:70]}"
                              for x in _pd if x.get("sev") == "haut"][:5]
        # STOCKAGE du workflow construit -> re-notable à volonté avec n'importe quelle
        # version du contrôleur, SANS reconstruire (c'est ce qui rend le test définitif).
        try:
            wfdir = HERE / "campaign_wf"
            wfdir.mkdir(exist_ok=True)
            (wfdir / f"{c['id']}.json").write_text(
                json.dumps(d.get("workflow") or {}, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass
        if live and (d.get("workflow") or {}).get("nodes"):
            try:
                import sys as _sys
                _sys.path.insert(0, str(HERE))
                from live_verify import live_verify
                if isinstance(d.get("live"), dict):   # la barrière serveur a déjà exécuté
                    lv = d["live"]
                else:
                    with live_lock:
                        lv = live_verify(d["workflow"])
                        time.sleep(3)
                lnodes = lv.get("nodes") or []
                row["live"] = {
                    "ran": lv.get("ran"),
                    "activation_refused": bool(lv.get("activation_refused")),
                    "ok": sum(1 for x in lnodes if x["status"] == "ok"),
                    "accounts": sum(1 for x in lnodes
                                    if x["status"] == "needs_account"),
                    "errors": ([f"{x['node']}: {x['msg'][:70]}" for x in lnodes
                                if x["status"] in ("error", "config")][:5]
                               or ([lv["msg"][:150]] if lv.get("msg") else [])),
                }
            except Exception as e:  # noqa: BLE001
                row["live"] = {"ran": False, "msg": str(e)[:120]}
            try:
                lerrs = (row.get("live") or {}).get("errors") or []
                if lerrs:
                    with lock, open(HERE / "lessons_queue.jsonl", "a") as lf:
                        lf.write(json.dumps({
                            "ts": int(time.time()), "ask": c["prompt"][:400],
                            "model": "live", "issues": [
                                {"node": x.split(":")[0], "status": "live",
                                 "msg": x.split(":", 1)[-1][:140]} for x in lerrs],
                        }, ensure_ascii=False) + "\n")
            except Exception:  # noqa: BLE001
                pass
        with lock:
            state["spent"] += credits * EUR_PER_CREDIT
            state["done"].add(c["id"])
            with open(results_path, "a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            state_path.write_text(json.dumps({"done": sorted(state["done"]),
                                              "spent_eur": state["spent"]}))
            # un livrable SANS workflow (0 nœud) n'a rien à se reprocher mais n'a rien
            # livré non plus : c'est un échec, jamais un VERT (vu en réel : p03 « VERT »
            # avec 0 nœud gonflait le taux).
            if not row["nodes"]:
                verdict = "VIDE"
            elif (row["cfg"] + row["bad"] + row.get("prod", 0)) == 0:
                verdict = "VERT"
            else:
                verdict = f"{row['cfg']}cfg/{row['bad']}err/{row.get('prod', 0)}prod"
            print(f"[{c['id']}] {row['secs']}s {credits}cr {row['nodes']}n -> "
                  f"{verdict} (cumul {state['spent']:.2f} €)", flush=True)
            _progress(status="case_done", id=c["id"], job=job,
                      elapsed=row["secs"], verdict=verdict,
                      remaining=len(corpus) - len(state["done"]))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(_one, todo))
    _progress(status="completed", total=len(corpus), completed=len(state["done"]),
              spent_eur=round(state["spent"], 4))
    # JUGE DE SUBSTANCE : les vrais livrables (emails reçus) sont relus et notés —
    # « tout vert » inclut désormais un output final NON CREUX.
    if live:
        try:
            import sys as _sys
            _sys.path.insert(0, str(HERE))
            from output_judge import judge as _judge
            print("\n===== JUGE DE SUBSTANCE (livrables réels) =====")
            _judge(limit=12, semantic=True)
        except Exception as e:  # noqa: BLE001
            print("juge de substance indisponible:", str(e)[:100])
        report(results_path)


def report(results_path: pathlib.Path = RESULTS) -> None:
    if not results_path.exists():
        print("Aucun résultat.")
        return
    rows = [json.loads(l) for l in results_path.read_text().splitlines() if l.strip()]
    if not rows:
        return
    latest: dict[str, dict] = {}
    for r in rows:                       # dernier passage de chaque prompt
        latest[r["id"]] = r
    rs = list(latest.values())
    # 0 nœud = rien livré -> jamais tout-vert (même règle que le verdict par prompt)
    green = [r for r in rs if r.get("nodes") and r["cfg"] + r["bad"] + r.get("prod", 0) == 0]
    green_old = [r for r in rs if r.get("nodes") and r["cfg"] + r["bad"] == 0]
    spent = sum(r.get("credits") or 0 for r in rs) * EUR_PER_CREDIT
    cp = [r for r in rs if r.get("client") == "client_pret"]
    cc = [r for r in rs if r.get("client") == "conditionnel"]
    mesurables = [r for r in rs if r.get("client") in ("client_pret", "echec")]
    print(f"\n===== CAMPAGNE : {len(rs)} prompts, {len(green)} tout-vert "
          f"({100 * len(green) // max(1, len(rs))} %), ~{spent:.2f} € =====")
    if cp or cc or mesurables:
        print(f"  VALIDATEUR v1 — CLIENT-PRÊT : {len(cp)}/{len(mesurables)} mesurables "
          f"({100 * len(cp) // max(1, len(mesurables))} %), "
          f"{len(cc)} conditionnel(s) (compte client à connecter)")
    print(f"  (barre PRÊT-POUR-PROD ci-dessus ; ancienne barre 's'allume' : "
          f"{len(green_old)}/{len(rs)} = {100 * len(green_old) // max(1, len(rs))} %)")
    nprod = sum(r.get("prod", 0) for r in rs)
    if nprod:
        print(f"  {nprod} défaut(s) prêt-pour-prod détecté(s) que l'ancienne barre ignorait.")
    by_cx: dict[str, list] = {}
    for r in rs:
        by_cx.setdefault(r.get("complexity") or "?", []).append(r)
    for cx, lst in sorted(by_cx.items()):
        g = sum(1 for r in lst if r["cfg"] + r["bad"] + r.get("prod", 0) == 0)
        print(f"  {cx:<9} {g}/{len(lst)} verts")
    worst = sorted(rs, key=lambda r: -(r["cfg"] + r["bad"] + r.get("prod", 0)))[:8]
    print("  Pires cas :")
    for r in worst:
        if r["cfg"] + r["bad"] + r.get("prod", 0) == 0:
            break
        allissues = (r.get("issues", []) + r.get("prod_issues", []))[:2]
        print(f"   - {r['id']} ({r.get('domain')}) : {r['cfg']}cfg/{r['bad']}err/"
              f"{r.get('prod', 0)}prod -> {'; '.join(allissues)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=5.0,
                    help="plafond de dépense en euros (jetons réels)")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--base-url", default=B,
                    help="serveur Fluxo à entraîner (défaut : %(default)s)")
    ap.add_argument("--corpus", type=pathlib.Path, default=CORPUS,
                    help="corpus JSONL, par défaut le corpus marché")
    ap.add_argument("--split", choices=("dev", "holdout"),
                    help="entraîner sur une seule partition ; holdout réservé à l'évaluation")
    ap.add_argument("--state", type=pathlib.Path, default=STATE,
                    help="état de reprise isolé pour cette campagne")
    ap.add_argument("--results", type=pathlib.Path, default=RESULTS,
                    help="résultats JSONL isolés pour cette campagne")
    ap.add_argument("--ai-answers", action="store_true",
                    help="utilise un second LLM pour simuler les réponses client (plus lent et coûteux)")
    ap.add_argument("--live", action="store_true",
                    help="exécution réelle dans le n8n de test (comptes dorés)")
    ap.add_argument("--workers", type=int, default=1,
                    help="builds en parallèle (4 recommandé)")
    a = ap.parse_args()
    B = a.base_url.rstrip("/")
    if a.report:
        report(a.results)
    else:
        run(a.budget, a.resume, live=a.live, workers=a.workers,
            corpus_path=a.corpus, state_path=a.state, results_path=a.results,
            split=a.split, ai_answers=a.ai_answers)
