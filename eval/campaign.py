"""Campagne de durcissement de masse — corpus de prompts réels contre Fluxo.

Usage :
    python3 eval/campaign.py --budget 5          # lance, annule au seuil observé
    python3 eval/campaign.py --budget 20 --resume  # reprend où on en était
    python3 eval/campaign.py --report             # bilan du dernier passage

Principe : chaque prompt du corpus (eval/corpus_market.jsonl, demandes réelles
récoltées sur Upwork/Fiverr/Codeur/communauté n8n) est construit par le serveur
local. Chaque build produit ses résultats et sa télémétrie privée agrégée. La
campagne ajoute : le PLAFOND EN EUROS calculé depuis les jetons et le tarif live
allow-listé du fournisseur (avec repli conservateur sur les crédits Fluxo), la
reprise, et le rapport par classe. Le plafond est
coopératif : un appel modèle déjà en vol finit avant que le serveur voie l'annulation.

Après une campagne : python3 eval/selftest.py --lessons  -> propositions de
règles générales depuis les échecs groupés, à valider par la batterie.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import threading
from concurrent.futures import ThreadPoolExecutor
import json
import pathlib
import re
import time
import urllib.error
import urllib.request

try:
    from .benchmark_session import (
        DEFAULT_SESSION_FILE, BenchmarkSessionError, authenticated_account,
        ensure_local_session, is_loopback_base_url, load_cookie_header,
    )
except ImportError:  # pragma: no cover - direct script execution
    from benchmark_session import (
        DEFAULT_SESSION_FILE, BenchmarkSessionError, authenticated_account,
        ensure_local_session, is_loopback_base_url, load_cookie_header,
    )

try:
    from .runtime_identity import (
        BENCHMARK_TELEMETRY_FIELDS, BENCHMARK_TELEMETRY_SCHEMA_VERSION,
        runtime_source_identity,
    )
except ImportError:  # pragma: no cover - direct script execution
    from runtime_identity import (
        BENCHMARK_TELEMETRY_FIELDS, BENCHMARK_TELEMETRY_SCHEMA_VERSION,
        runtime_source_identity,
    )

HERE = pathlib.Path(__file__).parent
B = "http://127.0.0.1:8800"
CORPUS = HERE / "corpus_market.jsonl"
STATE = HERE / "campaign_state.json"
RESULTS = HERE / "campaign_results.jsonl"
BADS = ("crash", "empty", "undefined", "empty_field", "error")
EUR_PER_CREDIT = 0.001   # repli conservateur si le fournisseur n'a pas chiffré l'appel
USD_TO_EUR_SAFETY = 1.10 # marge change, arrondis, retries et hausse entre deux refreshs
JOB_TIMEOUT_S = 960      # le serveur campagne peut utiliser jusqu'à 900 s
CANCEL_GRACE_S = 70      # fermeture d'une socket LLM en vol (timeout lecture 60 s)
SESSION_FILE: pathlib.Path | None = None


@contextmanager
def local_campaign_guard(enabled: bool, *, path: pathlib.Path | None = None):
    """Activate the server's documented loopback-only campaign exemption.

    The euro budget remains authoritative.  The marker exists only while the
    local campaign process is alive, is private to the operator, and never
    weakens the production/global daily cap for remote clients.
    """
    marker = path or (HERE.parent / ".campaign_on")
    if not enabled:
        yield
        return
    marker.write_text(str(int(time.time())) + "\n")
    marker.chmod(0o600)
    try:
        yield
    finally:
        try:
            marker.unlink()
        except FileNotFoundError:
            pass


class CampaignHTTPError(RuntimeError):
    """HTTP failure with a safe, machine-actionable category."""

    def __init__(self, status: int, path: str, code: str, message: str = "") -> None:
        self.status = int(status)
        self.path = str(path)
        self.code = str(code or "http_error")
        self.safe_message = str(message or "")[:160]
        detail = f"HTTP {self.status} {self.code}"
        if self.safe_message:
            detail += f": {self.safe_message}"
        super().__init__(detail)


def _session_headers() -> dict[str, str]:
    """Attach a private benchmark cookie only to an explicit loopback server."""
    if SESSION_FILE is None:
        return {}
    return {"Cookie": load_cookie_header(SESSION_FILE, base_url=B)}


def preflight_auth() -> dict:
    """Fail before paid work when the protected Fluxo API is not authenticated."""
    if not is_loopback_base_url(B):
        if SESSION_FILE is not None:
            raise BenchmarkSessionError("la session benchmark locale ne peut cibler un serveur distant")
        return {"authenticated": None, "remote": True}
    if SESSION_FILE is None:
        raise BenchmarkSessionError(
            "session Fluxo requise: utilisez --local-session ou --session-file"
        )
    return authenticated_account(base_url=B, session_file=SESSION_FILE)


def preflight_runtime() -> dict:
    """Require complete direct-runtime diagnostics before any paid campaign."""
    status = post("/api/runtime-status", {})
    if status.get("direct_build_enabled") is not True:
        raise BenchmarkSessionError("runtime Fluxo direct indisponible")
    if status.get("candidate_catalog_ready") is not True:
        code = str(status.get("diagnostic_code") or "candidate_catalog_unavailable")
        raise BenchmarkSessionError(f"préflight runtime incomplet: {code}")
    if not isinstance(status.get("candidate_actions_count"), int):
        raise BenchmarkSessionError("préflight runtime incomplet: diagnostic_catalogue_absent")
    telemetry_fields = status.get("benchmark_telemetry_fields")
    if (
        status.get("benchmark_telemetry_schema_version")
        != BENCHMARK_TELEMETRY_SCHEMA_VERSION
        or not isinstance(telemetry_fields, list)
        or not set(BENCHMARK_TELEMETRY_FIELDS) <= set(telemetry_fields)
    ):
        raise BenchmarkSessionError("serveur benchmark obsolète: télémétrie incompatible")
    if is_loopback_base_url(B):
        local_identity = runtime_source_identity(HERE.parent)
        if status.get("runtime_commit") != local_identity["commit"]:
            raise BenchmarkSessionError("serveur local obsolète: commit différent")
        if (
            status.get("runtime_source_bundle_sha256")
            != local_identity["source_bundle_sha256"]
        ):
            raise BenchmarkSessionError("serveur local obsolète: code chargé différent")
    return status


def _observed_eur(costs: object) -> float:
    """Return provider spend with safety margin, falling back to Fluxo credits."""
    if not isinstance(costs, dict):
        return 0.0
    try:
        provider_usd = max(0.0, float(costs.get("provider_usd_estimate") or 0))
    except (TypeError, ValueError):
        provider_usd = 0.0
    if provider_usd:
        return provider_usd * USD_TO_EUR_SAFETY
    try:
        return max(0.0, float(costs.get("total") or 0)) * EUR_PER_CREDIT
    except (TypeError, ValueError):
        return 0.0


def _row_spend_eur(row: object) -> float:
    """Return campaign-row spend without trusting legacy numeric fields."""
    if not isinstance(row, dict):
        return 0.0
    return _observed_eur({
        "provider_usd_estimate": row.get("provider_usd_estimate"),
        "total": row.get("credits"),
    })


def post(path: str, obj: dict, timeout: int = 60) -> dict:
    headers = {"Content-Type": "application/json", **_session_headers()}
    r = urllib.request.Request(B + path, data=json.dumps(obj).encode(), headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        # The server's API errors are intentionally safe. Parse a very small JSON
        # envelope and never reflect arbitrary HTML/provider bodies into campaign logs.
        code = "http_error"
        message = ""
        try:
            raw = exc.read(4096)
            payload = json.loads(raw.decode("utf-8")) if raw else {}
            if isinstance(payload, dict):
                code = str(payload.get("code") or payload.get("error") or code)[:80]
                message = str(payload.get("message") or "")[:160]
        except Exception:  # noqa: BLE001 - safe fallback to status only
            pass
        raise CampaignHTTPError(exc.code, path, code, message) from exc


def _test_resources() -> dict:
    """Return the non-secret resources provisioned for the live test tenant.

    The campaign is a synthetic client.  It must describe the actual Slack
    channel available in that tenant, otherwise a successful workflow is
    incorrectly graded as an account failure.  Credentials remain unused here:
    only the public ``resources`` section is read, with safe defaults for
    offline unit tests.
    """
    try:
        payload = json.loads((HERE / "golden_creds.json").read_text())
        return payload.get("resources") or {}
    except (OSError, ValueError, TypeError):
        return {}


def _answers_for(ask: str, use_model: bool = False) -> str:
    """CLIENT FICTIF : répond aux questions du build avec les ressources de TEST.
    Sans ça, toute demande exigeant une donnée client (URL du site, compte...) est
    condamnée au rouge (vu run impact 19/07 : 'page tarifs de MON site' -> URL vide).
    En usage réel, c'est le client qui répond — la campagne doit faire pareil."""
    # Le chemin déterministe ne doit pas appeler /api/questions : cet endpoint utilise
    # lui-même un LLM et son coût n'appartient pas au compteur du job de construction.
    # Une fiche de ressources complète joue le client fictif sans dépense cachée.
    res = _test_resources()
    slack_channel = res.get("slackChannelName") or "#general"
    if not use_model:
        # Une liste générique « Slack + Sheets + Drive » était interprétée par le
        # moteur comme une EXIGENCE de sortie, même si le client ne les avait jamais
        # demandés (p13 : Shopify -> Sheets s'est vu imposer Slack). Le client fictif
        # ne fournit donc une valeur que pour les services explicitement cités ; la
        # disponibilité des comptes est déjà injectée séparément par le serveur.
        text = ask or ""
        low = text.lower()

        def named(pattern: str, fallback: str) -> str:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            return match.group(1).strip() if match else fallback

        answers = [
            "Ressources de test : n'utiliser que les services explicitement demandés "
            "dans cette automatisation.",
        ]
        if "slack" in low:
            channel = named(r"(#[-\w]+)", slack_channel)
            answers.append(f"Canal Slack : {channel}")
        if "google sheet" in low or "google sheets" in low or "tableur" in low:
            sheet = named(
                r"(?:google\s+sheets?|tableur|feuille)\s*(?:nomm[ée]e?\s*)?[«\"']([^»\"']+)[»\"']",
                "Fluxo Test",
            )
            answers.append(f"Classeur Google Sheets : {sheet}")
        if "google drive" in low or "drive" in low or "dossier" in low:
            folder = named(
                r"(?:google\s+drive|drive|dossier)\s*(?:nomm[ée]e?\s*)?[«\"']([^»\"']+)[»\"']",
                "Fluxo Test",
            )
            answers.append(f"Dossier Google Drive : {folder}")
        if "notion" in low:
            name = named(
                r"(?:base|database|tableau)\s+notion\s*(?:nomm[ée]e?\s*)?[«\"']([^»\"']+)[»\"']",
                res.get("notionDatabaseName") or "Fluxo Test",
            )
            answers.append(f"Base Notion : {name}")
        if "airtable" in low:
            base = named(
                r"base\s+airtable\s*(?:nomm[ée]e?\s*)?[«\"']([^»\"']+)[»\"']",
                res.get("airtableBaseName") or "Fluxo Test",
            )
            table = named(
                r"(?:table|tableau)\s*(?:airtable\s*)?(?:nomm[ée]e?\s*)?[«\"']([^»\"']+)[»\"']",
                res.get("airtableTableName") or "Automatisations",
            )
            answers.append(f"Base Airtable : {base} ; table Airtable : {table}")
        if any(word in low for word in ("gmail", "email", "e-mail")):
            answers.append(f"Email de test : {res.get('testEmail', 'test@example.com')}")
        if any(word in low for word in ("url", "site", "page", "scrape", "concurrent")):
            # Fixture publique à certificat TLS valide. Elle prouve la chaîne HTTP →
            # traitement → sortie sans apprendre au moteur à contourner un certificat
            # invalide ; l'URL réelle du client reste demandée au déploiement.
            answers.append("URL de test : https://example.com/")
        answers.append(
            "Ne pas inventer d'identifiant ni d'action irréversible : utiliser une "
            "exception sûre si une valeur indispensable manque."
        )
        return " ; ".join(answers)
    try:
        qs = post("/api/questions", {"ask": ask}).get("questions") or []
    except Exception:  # noqa: BLE001
        return ""
    if not qs:
        return ""
    try:
        import json as _j
        import sys
        sys.path.insert(0, str(HERE))
        from harness import gen_openrouter
        persona = (
            "Tu es le CLIENT (PME française). Réponds à chaque question en UNE ligne "
            "concrète, avec ces ressources réelles de test quand c'est pertinent :\n"
            "- URL de mon site / page tarifs : https://example.com/\n"
            f"- mon email : {res.get('testEmail', 'test@example.com')}\n"
            f"- canal Slack : {slack_channel} ; classeur Google Sheets : « Fluxo Test » ; "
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


def select_cases(corpus: list[dict], case_ids: set[str] | None = None) -> list[dict]:
    """Return an exact, validated corpus slice for a targeted replay.

    This is deliberately separate from ``split``: a regression replay must not
    silently broaden to neighbouring prompts, nor accept a typo that turns a
    five-case measurement into a zero-case "success".
    """
    if not case_ids:
        return corpus
    available = {str(row.get("id")) for row in corpus}
    missing = case_ids - available
    if missing:
        raise ValueError("Identifiant(s) absent(s) du corpus : " + ", ".join(sorted(missing)))
    return [row for row in corpus if str(row.get("id")) in case_ids]


def load_app_familiarity_manifest(path: pathlib.Path | None) -> set[str] | None:
    """Load the pre-frozen known-app set used for benchmark stratification."""
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    apps = payload.get("known_apps") if isinstance(payload, dict) else None
    if not isinstance(apps, list) or not all(isinstance(app, str) for app in apps):
        raise ValueError("manifeste de familiarité invalide")
    return {app.strip().casefold() for app in apps if app.strip()}


def app_familiarity(tools: object, known_apps: set[str] | None) -> str:
    """Classify a case without learning from its outcome.

    A case is ``known`` only when every named app was present in the frozen
    development surface. Any new named app makes the case ``little_known``.
    """
    if known_apps is None or not isinstance(tools, (list, tuple)) or not tools:
        return "unknown"
    requested = {str(app).strip().casefold() for app in tools if str(app).strip()}
    if not requested:
        return "unknown"
    return "known" if requested <= known_apps else "little_known"


def family_contract_grade(case: dict, workflow: dict, build: dict,
                          catalog: set[str] | None = None) -> dict | None:
    """Apply the strict family contract when the corpus row defines one.

    The generic client validator only checks requirements it can infer from the
    prose. Curriculum cases additionally impose explicit capabilities, minimum
    complexity and real execution. Keeping both verdicts prevents a generic
    ``client_pret`` from silently overriding the benchmark contract.
    """
    if not case.get("required_capabilities") or "min_nodes" not in case:
        return None
    from family_benchmark import grade_case
    if catalog is None:
        catalog = set(json.loads((HERE / "nodes_catalog.json").read_text()))
    live = build.get("live") or {}
    live_nodes = live.get("nodes") or []
    statuses = {n.get("status") for n in live_nodes}
    coverage = live.get("coverage") or {}
    total_covered = int(coverage.get("total") or 0)
    exercised = int(coverage.get("exercised") or 0)
    never_run = set(coverage.get("never_run") or [])
    by_name = {
        node.get("name"): (node.get("type") or "").lower()
        for node in workflow.get("nodes") or []
    }
    allowed_unrun = bool(never_run) and all(
        "trigger" in by_name.get(name, "")
        or by_name.get(name, "").endswith(".webhook")
        for name in never_run
    )
    branches_proven = (
        "not_run" not in statuses
        or (
            total_covered > 0
            and exercised + len(never_run) >= total_covered
            and allowed_unrun
        )
    )
    live_clean = bool(
        live.get("ran")
        and live_nodes
        and any(n.get("status") == "ok" for n in live_nodes)
        and statuses <= {"ok", "not_run"}
        and branches_proven
    )
    server_verdict = (build.get("verdict_client") or {}).get("verdict")
    execution = (
        {"verdict": "RUNS-CLEAN"}
        if live_clean and server_verdict == "client_pret"
        else None
    )
    return grade_case(case, workflow, catalog, execution)


def family_contract_verdict(strict: dict, prod_high: int) -> str:
    """Map the strict evidence to a campaign verdict without hiding static failures."""
    if strict["client_ready"] and prod_high == 0:
        return "client_pret"
    if (
        not strict["technical_ok"]
        or not strict["business_ok"]
        or not strict["safety_ok"]
        or prod_high > 0
    ):
        return "echec"
    return "conditionnel"


def run(budget_eur: float, resume: bool, live: bool = False, workers: int = 1,
        corpus_path: pathlib.Path = CORPUS, state_path: pathlib.Path = STATE,
        results_path: pathlib.Path = RESULTS, split: str | None = None,
        ai_answers: bool = False, policy: str = "current",
        case_ids: set[str] | None = None, require_auth: bool = False,
        synthetic_benchmark: bool = False,
        app_familiarity_manifest: pathlib.Path | None = None) -> None:
    if budget_eur < 0:
        raise ValueError("Le budget doit être positif ou nul.")
    # CLI/operator runs set ``require_auth`` so authentication is proved before any
    # paid build. Library tests and legacy in-process harnesses may leave it false;
    # their mocked ``post`` boundary remains testable without a live server.
    if require_auth and budget_eur > 0:
        preflight_auth()
        preflight_runtime()
    # Plusieurs appels modèle en vol rendraient le dépassement proportionnel au nombre
    # de workers. Le budget contrôlé borne donc l'exposition à UN appel non interruptible.
    if workers != 1:
        print("Budget contrôlé : --workers ramené à 1 pour borner le dépassement.")
        workers = 1
    if ai_answers:
        print("Attention : --ai-answers utilise un LLM d'intake hors compteur du build.")
    # Les campagnes de curriculum s'isolent dans eval/results/<nom>. Créer les
    # parents avant le premier résultat évite qu'un build terminé reste bloqué au
    # moment même où il devrait devenir une leçon persistante.
    state_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    corpus = select_cases(load_corpus(corpus_path, split), case_ids)
    known_apps = load_app_familiarity_manifest(app_familiarity_manifest)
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
    state = {"spent": spent, "done": done, "stop_reason": None}
    active_costs: dict[str, float] = {}
    cancelled_jobs: set[str] = set()
    cancelling_jobs: set[str] = set()
    if todo and spent >= budget_eur:
        state["stop_reason"] = "budget_exhausted"

    def _cancel_once(jobs: list[str]) -> None:
        """Request cooperative cancellation once per active job."""
        for job_id in jobs:
            with lock:
                if job_id in cancelled_jobs or job_id in cancelling_jobs:
                    continue
                cancelling_jobs.add(job_id)
            try:
                response = post("/api/cancel", {"job": job_id})
                if not response.get("ok"):
                    raise RuntimeError(response.get("error") or "annulation refusée")
                with lock:
                    cancelled_jobs.add(job_id)
            except Exception as exc:  # noqa: BLE001
                print(f"[{job_id}] annulation non confirmée : {exc}", flush=True)
            finally:
                with lock:
                    cancelling_jobs.discard(job_id)

    def _observe_budget(job_id: str, status: dict) -> tuple[float, bool]:
        """Replace the active cost snapshot and stop at the observed threshold."""
        current_eur = _observed_eur(status.get("costs") or {})
        with lock:
            active_costs[job_id] = current_eur
            observed = state["spent"] + sum(active_costs.values())
            exhausted = observed >= budget_eur
            if exhausted:
                state["stop_reason"] = "budget_exhausted"
            # Un job déjà terminé n'a plus besoin d'être annulé. Les autres jobs actifs,
            # s'il y en avait, sont arrêtés dans le même passage.
            targets = [
                active_job
                for active_job in active_costs
                if not (active_job == job_id and status.get("done"))
            ] if exhausted else []
        _cancel_once(targets)
        return observed, exhausted

    def _one(c):
        with lock:
            if state["stop_reason"] or state["spent"] >= budget_eur:
                state["stop_reason"] = state["stop_reason"] or "budget_exhausted"
                return
        t0 = time.time()
        job: str | None = None
        timed_out = False
        try:
            _progress(status="answering", id=c["id"], elapsed=0)
            _ans = _answers_for(c["prompt"], use_model=ai_answers)
            with lock:
                if state["stop_reason"]:
                    return
            build_request = {"ask": c["prompt"], "answers": _ans,
                             "plan": "", "sources": [], "policy": policy}
            if synthetic_benchmark:
                build_request["benchmark_mode"] = "synthetic"
            job = post("/api/build", build_request)["job"]
            with lock:
                active_costs[job] = 0.0
                cancel_now = bool(state["stop_reason"])
            if cancel_now:
                _cancel_once([job])
            _progress(status="building", id=c["id"], job=job, elapsed=0)
            d = {}
            while time.time() - t0 < JOB_TIMEOUT_S:
                d = post("/api/status", {"job": job})
                observed, exhausted = _observe_budget(job, d)
                _progress(status=("budget_exhausted" if exhausted and not d.get("done")
                                  else "verifying"),
                          id=c["id"], job=job,
                          elapsed=int(time.time() - t0), done=bool(d.get("done")),
                          spent_eur_observed=round(observed, 4),
                          budget_eur=budget_eur,
                          log_tail=str(d.get("log") or "")[-500:])
                if d.get("done"):
                    break
                time.sleep(4)
            timed_out = not d.get("done")
            if timed_out:
                _cancel_once([job])
                cancel_deadline = time.time() + CANCEL_GRACE_S
                while time.time() < cancel_deadline and not d.get("done"):
                    d = post("/api/status", {"job": job})
                    observed, _ = _observe_budget(job, d)
                    _progress(
                        status="cancelling",
                        id=c["id"],
                        job=job,
                        elapsed=int(time.time() - t0),
                        done=bool(d.get("done")),
                        spent_eur_observed=round(observed, 4),
                        budget_eur=budget_eur,
                        log_tail=str(d.get("log") or "")[-500:],
                    )
                    if not d.get("done"):
                        _cancel_once([job])
                        time.sleep(2)
        except Exception as e:  # noqa: BLE001
            fatal_reason = None
            if isinstance(e, CampaignHTTPError):
                if e.status == 401:
                    fatal_reason = "harness_auth_failed"
                elif e.status == 402:
                    fatal_reason = "workspace_credits_exhausted"
                elif e.status == 403:
                    fatal_reason = "harness_forbidden"
            if job or fatal_reason:
                with lock:
                    state["stop_reason"] = fatal_reason or "failed"
                    targets = list(active_costs)
                    if job:
                        state["spent"] += active_costs.pop(job, 0.0)
                    state_path.write_text(json.dumps({
                        "done": sorted(state["done"]),
                        "spent_eur": state["spent"],
                        "stop_reason": state["stop_reason"],
                    }))
                _cancel_once(targets)
            safe_error = str(e)[:200]
            _progress(status=fatal_reason or "failed", id=c["id"],
                      elapsed=int(time.time() - t0), error=safe_error)
            print(f"[{c['id']}] INCIDENT HARNESS {safe_error}", flush=True)
            return
        with lock:
            budget_cancelled = (
                job in cancelled_jobs and state["stop_reason"] == "budget_exhausted"
            )
        termination: str | None = "budget" if budget_cancelled else None
        # Un brouillon quarantiné est un RÉSULTAT de benchmark (échec mesuré), pas une
        # panne du serveur. Il doit être enregistré puis la campagne doit continuer.
        # Seules les erreurs sans artefact téléchargeable arrêtent tout le lot.
        measurable_draft = bool(
            d.get("draft_available")
            and (d.get("workflow") or {}).get("nodes")
        )
        case_failure: str | None = None
        if termination is None and timed_out:
            case_failure = "timeout"
        elif termination is None and d.get("error") and not measurable_draft:
            case_failure = "server"
        ex = d.get("exec") or []
        cost = d.get("costs") or {}
        credits = cost.get("total") or 0
        row = {
            "id": c["id"], "domain": c.get("domain"),
            "complexity": c.get("complexity"), "source": c.get("source"),
            "apps": list(c.get("tools") or []),
            "app_familiarity": app_familiarity(c.get("tools"), known_apps),
            "policy": policy,
            "job_id": job,
            # Preserve the server's terminal product state. A zero-node result can
            # be an explicit capability outcome rather than an opaque engine crash.
            "status": d.get("quality_status") or case_failure,
            "runtime_kind": d.get("runtime_kind"),
            "deliverable": d.get("deliverable"),
            "draft_available": d.get("draft_available"),
            "requires_user_input": bool(d.get("needs_input")),
            "failure_category": d.get("managed_failure_category"),
            "managed_stage": d.get("managed_stage"),
            "planning_attempts": d.get("planning_attempts"),
            "repair_count": d.get("repair_count"),
            "managed_plan_fallback": d.get("managed_plan_fallback"),
            "managed_plan_path": d.get("managed_plan_path"),
            "benchmark_sandbox_complete": bool(d.get("benchmark_sandbox_complete")),
            "candidate_catalog_ready": d.get("candidate_catalog_ready"),
            "capability_diagnostic_code": d.get("capability_diagnostic_code"),
            "required_apps": list(d.get("required_apps") or []),
            "certified_operations": list(d.get("certified_operations") or []),
            "candidate_actions": list(d.get("candidate_actions") or []),
            "missing_capabilities": list(d.get("missing_capabilities") or []),
            "missing_connections": list(d.get("missing_connections") or []),
            "secs": int(time.time() - t0), "credits": credits,
            "model": cost.get("model"),
            "model_trace": cost.get("model_trace") or [],
            "provider_usd_estimate": cost.get("provider_usd_estimate") or 0,
            "nodes": len((d.get("workflow") or {}).get("nodes") or []),
            "cfg": len([e for e in ex if e.get("status") == "config"]),
            "bad": len([e for e in ex if e.get("status") in BADS]),
            "issues": [f"{e.get('node')}: {str(e.get('msg'))[:80]}"
                       for e in ex if e.get("status") in BADS
                       or e.get("status") == "config"][:6],
        }
        if termination:
            row["aborted"] = termination
        if case_failure:
            row["case_failure"] = case_failure
        # traçabilité : une erreur serveur (build interrompu par un redémarrage...)
        # doit être LISIBLE dans la ligne, pas seulement déduite de nodes=0 (vu p03)
        if d.get("error"):
            row["error"] = str(d["error"])[:120]
        elif case_failure == "timeout":
            row["error"] = "temps maximal du cas dépassé"
        # Le serveur a déjà jugé le candidat dans sa boucle de construction. Relancer
        # validate() ici doublait le coût LLM hors compteur et pouvait même produire
        # un verdict différent. La campagne ne fait qu'enregistrer ce verdict versionné.
        _v = d.get("verdict_client") or {}
        if _v:
            row["client"] = _v.get("verdict") or "conditionnel"
            row["validator"] = _v.get("validator_version") or "v1"
            row["exigences_ko"] = [
                e.get("exigence", "")
                for e in (_v.get("exigences") or [])
                if e.get("verdict") == "echec"
            ][:4]
            # TOUTES les exigences avec verdict+preuve (le 1er run de référence n'a
            # pas su dire POURQUOI 19 conditionnels — l'instrument doit tout garder)
            row["exigences"] = [
                {
                    "e": str(e.get("exigence") or "")[:60],
                    "v": e.get("verdict"),
                    "p": str(e.get("preuve") or "")[:80],
                }
                for e in (_v.get("exigences") or [])
            ][:8]
        else:
            row["client"] = "conditionnel"
            row["validator"] = "server_verdict_absent"
            row["exigences_ko"] = ["verdict serveur absent"]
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
        if live and not row.get("aborted") and (d.get("workflow") or {}).get("nodes"):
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
                d["live"] = lv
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
        # Le contrat famille est le DERNIER juge : il voit aussi le live_verify local
        # éventuel et empêche le validateur général de déclarer prêt un graphe trop
        # petit, incomplet ou sans garde-fou de sûreté adapté au cas.
        strict = family_contract_grade(c, d.get("workflow") or {}, d)
        if strict is not None:
            row["client_general"] = row.get("client")
            row["family_contract"] = {
                "client_ready": strict["client_ready"],
                "technical_ok": strict["technical_ok"],
                "business_ok": strict["business_ok"],
                "safety_ok": strict["safety_ok"],
                "safety_mode": strict["safety_mode"],
                "execution": strict["execution"],
                "missing_capabilities": strict["missing_capabilities"],
                "missing_safety_capabilities": strict["missing_safety_capabilities"],
                "n_nodes": strict["n_nodes"],
                "min_nodes": strict["min_nodes"],
            }
            row["client"] = family_contract_verdict(strict, row["prod"])
        if row.get("status") in {
            "direct_runtime_unsupported", "certification_required",
            "managed_validation_failed",
        }:
            row["client"] = "echec"
            row["exigences_ko"] = [
                "capacité directe certifiée indisponible"
            ]
        elif row.get("status") == "client_resource_required":
            row["client"] = "conditionnel"
            row["requires_user_input"] = True
        with lock:
            active_costs.pop(job, None)
            state["spent"] += _observed_eur(cost)
            if not row.get("aborted"):
                state["done"].add(c["id"])
            with open(results_path, "a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            state_path.write_text(json.dumps({
                "done": sorted(state["done"]),
                "spent_eur": state["spent"],
                "stop_reason": state["stop_reason"],
            }))
            # un livrable SANS workflow (0 nœud) n'a rien à se reprocher mais n'a rien
            # livré non plus : c'est un échec, jamais un VERT (vu en réel : p03 « VERT »
            # avec 0 nœud gonflait le taux).
            if not row["nodes"]:
                verdict = "VIDE"
            elif (row["cfg"] + row["bad"] + row.get("prod", 0)) == 0:
                verdict = "VERT"
            else:
                verdict = f"{row['cfg']}cfg/{row['bad']}err/{row.get('prod', 0)}prod"
            if row.get("aborted") == "budget":
                verdict = "ANNULÉ-BUDGET"
            elif row.get("aborted"):
                verdict = "ABANDONNÉ-" + str(row["aborted"]).upper()
            print(f"[{c['id']}] {row['secs']}s {credits}cr {row['nodes']}n -> "
                  f"{verdict} (cumul {state['spent']:.2f} €)", flush=True)
            _progress(status=("budget_exhausted" if row.get("aborted") else "case_done"),
                      id=c["id"], job=job,
                      elapsed=row["secs"], verdict=verdict,
                      remaining=len(corpus) - len(state["done"]))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_one, todo))
    if len(state["done"]) == len(corpus):
        final_status = "completed"
    else:
        final_status = state["stop_reason"] or "failed"
    _progress(status=final_status, total=len(corpus), completed=len(state["done"]),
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
    aborted = [r for r in rows if r.get("aborted")]
    for r in rows:                       # dernier passage mesurable de chaque prompt
        if not r.get("aborted"):
            latest[r["id"]] = r
    rs = list(latest.values())
    # 0 nœud = rien livré -> jamais tout-vert (même règle que le verdict par prompt)
    green = [r for r in rs if r.get("nodes") and r["cfg"] + r["bad"] + r.get("prod", 0) == 0]
    green_old = [r for r in rs if r.get("nodes") and r["cfg"] + r["bad"] == 0]
    benchmark_complete = [r for r in rs if r.get("benchmark_sandbox_complete")]
    # Le coût est une dépense réelle, y compris pour les tentatives interrompues et
    # les reprises. Les scores, eux, excluent tout livrable annulé.
    spent = sum(_row_spend_eur(r) for r in rows)
    cp = [r for r in rs if r.get("client") == "client_pret"]
    cc = [r for r in rs if r.get("client") == "conditionnel"]
    mesurables = [r for r in rs if r.get("client") in ("client_pret", "echec")]
    print(f"\n===== CAMPAGNE : {len(rs)} prompts mesurés, {len(green)} tout-vert "
          f"({100 * len(green) // max(1, len(rs))} %), ~{spent:.2f} € =====")
    if aborted:
        print(f"  {len(aborted)} tentative(s) annulée(s), exclue(s) des scores.")
    if benchmark_complete:
        print(f"  LOGIQUE BENCHMARK VALIDÉE : {len(benchmark_complete)}/{len(rs)} "
              "(sans appel aux comptes ni aux fournisseurs)")
    if cp or cc or mesurables:
        print(f"  VALIDATEUR v1 — CLIENT-PRÊT : {len(cp)}/{len(mesurables)} mesurables "
          f"({100 * len(cp) // max(1, len(mesurables))} %), "
              f"{len(cc)} conditionnel(s) (compte client à connecter)")
    diagnostic_counts: dict[str, int] = {}
    missing_app_counts: dict[str, int] = {}
    missing_capability_counts: dict[str, int] = {}
    missing_connection_counts: dict[str, int] = {}
    for row in rs:
        diagnostic = str(row.get("capability_diagnostic_code") or row.get("status") or "")
        if diagnostic:
            diagnostic_counts[diagnostic] = diagnostic_counts.get(diagnostic, 0) + 1
        for app in row.get("required_apps") or []:
            missing_app_counts[str(app)] = missing_app_counts.get(str(app), 0) + 1
        for capability in row.get("missing_capabilities") or []:
            key = str(capability)[:160]
            missing_capability_counts[key] = missing_capability_counts.get(key, 0) + 1
        for app in row.get("missing_connections") or []:
            missing_connection_counts[str(app)] = missing_connection_counts.get(str(app), 0) + 1
    if diagnostic_counts:
        print("  Diagnostics runtime : " + ", ".join(
            f"{key}={value}" for key, value in sorted(diagnostic_counts.items())
        ))
    if missing_app_counts:
        print("  Applications détectées : " + ", ".join(
            f"{key}={value}" for key, value in sorted(missing_app_counts.items())
        ))
    if missing_capability_counts:
        print("  Capacités absentes : " + ", ".join(
            f"{key}={value}" for key, value in sorted(missing_capability_counts.items())
        ))
    if missing_connection_counts:
        print("  Connexions absentes : " + ", ".join(
            f"{key}={value}" for key, value in sorted(missing_connection_counts.items())
        ))
    print(f"  (barre PRÊT-POUR-PROD ci-dessus ; ancienne barre 's'allume' : "
          f"{len(green_old)}/{len(rs)} = {100 * len(green_old) // max(1, len(rs))} %)")
    nprod = sum(r.get("prod", 0) for r in rs)
    if nprod:
        print(f"  {nprod} défaut(s) prêt-pour-prod détecté(s) que l'ancienne barre ignorait.")
    by_cx: dict[str, list] = {}
    for r in rs:
        by_cx.setdefault(r.get("complexity") or "?", []).append(r)
    for cx, lst in sorted(by_cx.items()):
        g = sum(1 for r in lst if r.get("nodes")
                and r["cfg"] + r["bad"] + r.get("prod", 0) == 0)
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
                    help="seuil d'annulation en euros (un appel en vol peut dépasser)")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--base-url", default=B,
                    help="serveur Fluxo à entraîner (défaut : %(default)s)")
    ap.add_argument("--session-file", type=pathlib.Path,
                    help="cookie Fluxo privé mode 0600 pour les routes protégées")
    ap.add_argument("--local-session", action="store_true",
                    help="crée/réutilise automatiquement une session du workspace local")
    ap.add_argument("--dedicated-local-session", action="store_true",
                    help="utilise un workspace benchmark local dédié, sans crédits client")
    ap.add_argument("--preflight", action="store_true",
                    help="vérifie serveur + auth sans lancer de build payant")
    ap.add_argument("--corpus", type=pathlib.Path, default=CORPUS,
                    help="corpus JSONL, par défaut le corpus marché")
    ap.add_argument("--split", choices=("dev", "holdout"),
                    help="entraîner sur une seule partition ; holdout réservé à l'évaluation")
    ap.add_argument("--ids",
                    help="identifiants séparés par des virgules pour un replay ciblé")
    ap.add_argument("--state", type=pathlib.Path, default=STATE,
                    help="état de reprise isolé pour cette campagne")
    ap.add_argument("--results", type=pathlib.Path, default=RESULTS,
                    help="résultats JSONL isolés pour cette campagne")
    ap.add_argument("--ai-answers", action="store_true",
                    help="utilise un second LLM pour simuler les réponses client (plus lent et coûteux)")
    ap.add_argument("--live", action="store_true",
                    help="exécution réelle dans le n8n de test (comptes dorés)")
    ap.add_argument("--workers", type=int, default=1,
                    help="builds en parallèle (forcé à 1 avec budget contrôlé)")
    ap.add_argument("--policy", default="current",
                    help=("politique serveur : current, adaptive_v1, adaptive_v2, "
                          "efficient_v1, efficient_v2, efficient_v3 ou muse_roles_v1"))
    ap.add_argument("--app-familiarity-manifest", type=pathlib.Path,
                    help="liste figée des apps connues avant l'évaluation")
    a = ap.parse_args()
    B = a.base_url.rstrip("/")
    SESSION_FILE = a.session_file
    local_benchmark = a.local_session or a.dedicated_local_session
    if a.local_session and a.dedicated_local_session:
        ap.error("choisissez une seule forme de session locale")
    if local_benchmark:
        if not is_loopback_base_url(B):
            ap.error("la session locale est réservée à http://127.0.0.1/localhost")
        SESSION_FILE = SESSION_FILE or DEFAULT_SESSION_FILE
        ensure_local_session(
            base_url=B, session_file=SESSION_FILE,
            prefer_existing_identity=not a.dedicated_local_session,
        )
    if a.preflight:
        account = preflight_auth()
        runtime = preflight_runtime()
        print(json.dumps({
            "preflight": "ok",
            "authenticated": account.get("authenticated", True),
            "workspace_id": account.get("workspace_id"),
            "direct_build_enabled": runtime.get("direct_build_enabled"),
            "candidate_catalog_ready": runtime.get("candidate_catalog_ready"),
            "candidate_actions_count": runtime.get("candidate_actions_count"),
        }, sort_keys=True))
    elif a.report:
        report(a.results)
    else:
        case_ids = {value.strip() for value in (a.ids or "").split(",") if value.strip()}
        with local_campaign_guard(local_benchmark):
            run(a.budget, a.resume, live=a.live, workers=a.workers,
                corpus_path=a.corpus, state_path=a.state, results_path=a.results,
                split=a.split, ai_answers=a.ai_answers, policy=a.policy,
                case_ids=case_ids or None, require_auth=True,
                synthetic_benchmark=local_benchmark,
                app_familiarity_manifest=a.app_familiarity_manifest)
