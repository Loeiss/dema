#!/usr/bin/env python3
"""One-command local operator for Fluxo reliability development.

This wrapper exists so reliability work does not require a page of shell commands.
It never prints secret values.  Paid work is only reachable through an explicit
``pilot`` command and remains bounded by ``eval/campaign.py``'s cooperative budget.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
SITE = ROOT / "site"
RESULTS = EVAL / "results"
PID_FILE = RESULTS / "fluxo-dev-server.pid"
LOG_FILE = RESULTS / "fluxo-dev-server.log"
DEFAULT_BASE = "http://127.0.0.1:8800"
PILOT_IDS = (
    "dev30_s01_p01", "dev30_s03_p05", "dev30_s05_p08", "dev30_s07_p13",
    "dev30_m11_p02", "dev30_m14_p25", "dev30_m17_p48", "dev30_m18_p56",
    "dev30_h21_p40", "dev30_h22_p42", "dev30_h28_doc_dev_01_adaptive",
    "dev30_h30_eco_dev_01_adaptive",
)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(EVAL) not in sys.path:
    sys.path.insert(0, str(EVAL))
if str(SITE) not in sys.path:
    sys.path.insert(0, str(SITE))

from benchmark_session import (  # noqa: E402
    DEFAULT_SESSION_FILE, BenchmarkSessionError, authenticated_account,
    ensure_local_session,
)


class DevError(RuntimeError):
    pass


def _env_values() -> dict[str, str]:
    values = dict(os.environ)
    path = ROOT / ".env"
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values.setdefault(key.strip(), value.strip().strip("'\""))
    return values


def _json_get(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # nosec B310: fixed loopback caller
            value = json.loads(response.read().decode("utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, urllib.error.HTTPError):
        return None


def server_is_fluxo(base_url: str = DEFAULT_BASE) -> bool:
    payload = _json_get(base_url.rstrip("/") + "/api/auth/config")
    return isinstance(payload, dict) and "google_client_id" in payload


def _read_pid() -> int | None:
    try:
        value = int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(value, 0)
    except OSError:
        try:
            PID_FILE.unlink()
        except OSError:
            pass
        return None
    return value


def start_server(*, base_url: str = DEFAULT_BASE, wait_seconds: float = 12.0) -> dict[str, Any]:
    if server_is_fluxo(base_url):
        return {"started": False, "already_running": True, "pid": _read_pid()}
    # Refuse to blindly kill/reuse a port occupied by an unknown process.
    host, port = "127.0.0.1", 8800
    try:
        with socket.create_connection((host, port), timeout=0.25):
            raise DevError("le port 8800 est occupé par un service qui n'est pas Fluxo")
    except ConnectionRefusedError:
        pass
    except OSError:
        pass

    RESULTS.mkdir(parents=True, exist_ok=True)
    log = LOG_FILE.open("ab")
    proc = subprocess.Popen(  # noqa: S603 - fixed local Python entrypoint
        [sys.executable, str(SITE / "server.py")],
        cwd=ROOT,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    PID_FILE.write_text(str(proc.pid) + "\n", encoding="utf-8")
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            raise DevError(f"Fluxo n'a pas démarré; voir {LOG_FILE.relative_to(ROOT)}")
        if server_is_fluxo(base_url):
            return {"started": True, "already_running": False, "pid": proc.pid}
        time.sleep(0.25)
    raise DevError(f"Fluxo ne répond pas après {wait_seconds:.0f}s; voir {LOG_FILE.relative_to(ROOT)}")


def stop_server() -> dict[str, Any]:
    pid = _read_pid()
    if pid is None:
        return {"stopped": False, "reason": "no_managed_server_pid"}
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        raise DevError("impossible d'arrêter le serveur Fluxo") from exc
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            break
        time.sleep(0.1)
    try:
        PID_FILE.unlink()
    except OSError:
        pass
    return {"stopped": True, "pid": pid}


def doctor() -> dict[str, Any]:
    values = _env_values()
    checks: dict[str, Any] = {
        "env_file": (ROOT / ".env").is_file(),
        "openrouter_key": bool(values.get("OPENROUTER_API_KEY")),
        "composio_key": bool(values.get("COMPOSIO_API_KEY")),
        "modal_configured": bool(values.get("MODAL_TOKEN_ID") and values.get("MODAL_TOKEN_SECRET")),
        "server_running": server_is_fluxo(),
    }
    catalog = str(values.get("FLUXO_MANAGED_ACTION_CATALOG") or "").strip()
    catalog_path = pathlib.Path(catalog).expanduser() if catalog else None
    if catalog_path is not None and not catalog_path.is_absolute():
        catalog_path = ROOT / catalog_path
    checks["managed_catalog_path"] = bool(catalog_path and catalog_path.is_file())
    checks["managed_catalog_valid"] = False
    checks["managed_contracts"] = 0
    checks["managed_schema_bound_contracts"] = 0
    if catalog_path and catalog_path.is_file():
        try:
            from managed_action_catalog import ManagedActionCatalog
            loaded = ManagedActionCatalog.from_file(catalog_path)
            checks["managed_catalog_valid"] = True
            checks["managed_contracts"] = len(loaded)
            checks["managed_schema_bound_contracts"] = sum(
                bool(row.schema_hash) for row in loaded.contracts()
            )
        except Exception:  # noqa: BLE001 - doctor reports boolean only; no secret/provider body
            pass
    candidate = str(values.get("FLUXO_ACTION_CANDIDATE_CATALOG") or "").strip()
    candidate_path = pathlib.Path(candidate).expanduser() if candidate else (
        ROOT / "data" / "managed_action_candidates.json"
    )
    if not candidate_path.is_absolute():
        candidate_path = ROOT / candidate_path
    checks["candidate_catalog_path"] = candidate_path.is_file()
    checks["candidate_catalog_valid"] = False
    checks["candidate_actions"] = 0
    checks["candidate_certified"] = 0
    checks["candidate_version_drift"] = 0
    checks["candidate_catalog_diagnostic_code"] = "candidate_catalog_unavailable"
    if candidate_path.is_file():
        try:
            from action_candidate_planner import CandidateActionCatalog
            candidates = CandidateActionCatalog.from_file(candidate_path)
            checks["candidate_catalog_valid"] = True
            checks["candidate_actions"] = len(candidates)
            checks["candidate_catalog_diagnostic_code"] = None
            raw = json.loads(candidate_path.read_text(encoding="utf-8"))
            statuses = (raw.get("summary") or {}).get("statuses") or {}
            checks["candidate_certified"] = int(statuses.get("certified", 0))
            checks["candidate_version_drift"] = int(statuses.get("version_drift", 0))
        except Exception:  # noqa: BLE001 - never expose provider metadata or paths
            pass
    sandbox_value = str(values.get("FLUXO_CERTIFICATION_SANDBOX_REGISTRY") or "").strip()
    sandbox_path = pathlib.Path(sandbox_value).expanduser() if sandbox_value else (
        ROOT / "data" / "certification_sandboxes.local.json"
    )
    if sandbox_path is not None and not sandbox_path.is_absolute():
        sandbox_path = ROOT / sandbox_path
    checks.update({
        "sandbox_registry_path": bool(sandbox_path and sandbox_path.is_file()),
        "sandbox_registry_valid": False,
        "sandbox_routes": 0,
        "official_sandbox_routes": 0,
        "synthetic_sandbox_routes": 0,
        "destructive_sandbox_routes": 0,
    })
    if sandbox_path is not None and sandbox_path.is_file():
        try:
            from certification_sandbox import CertificationSandboxRegistry
            sandbox_summary = CertificationSandboxRegistry.from_file(sandbox_path).summary()
            checks["sandbox_registry_valid"] = True
            checks["sandbox_routes"] = sandbox_summary["total"]
            checks["official_sandbox_routes"] = sandbox_summary["official_sandbox"]
            checks["synthetic_sandbox_routes"] = sandbox_summary["synthetic"]
            checks["destructive_sandbox_routes"] = sandbox_summary["destructive"]
        except Exception:  # noqa: BLE001 - doctor exposes no registry contents
            pass
    scenario_value = str(values.get("FLUXO_CERTIFICATION_SANDBOX_SCENARIOS") or "").strip()
    scenario_path = pathlib.Path(scenario_value).expanduser() if scenario_value else (
        ROOT / "data" / "certification_sandbox_scenarios.local.json"
    )
    if not scenario_path.is_absolute():
        scenario_path = ROOT / scenario_path
    checks["sandbox_scenarios_path"] = scenario_path.is_file()
    checks["sandbox_scenarios_valid"] = False
    if scenario_path.is_file():
        try:
            from certification_sandbox import BehavioralSandboxCatalog
            BehavioralSandboxCatalog.from_file(scenario_path)
            checks["sandbox_scenarios_valid"] = True
        except Exception:  # noqa: BLE001 - doctor exposes no scenario contents
            pass
    checks["python_compile"] = subprocess.run(  # noqa: S603
        [
            sys.executable, "-m", "py_compile", "site/server.py", "eval/campaign.py",
            "eval/certification_sandbox.py",
        ],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    ).returncode == 0
    checks["ready_for_paid_pilot"] = all((
        checks["env_file"], checks["openrouter_key"], checks["managed_catalog_valid"],
        checks["candidate_catalog_valid"], checks["python_compile"],
        checks["composio_key"] or checks["modal_configured"],
    ))
    return checks


def reconcile_contracts(*, apply: bool = False) -> dict[str, Any]:
    """Reconcile schema-identical provider versions without business effects."""
    values = _env_values()
    managed_value = str(values.get("FLUXO_MANAGED_ACTION_CATALOG") or "").strip()
    candidate_value = str(values.get("FLUXO_ACTION_CANDIDATE_CATALOG") or "").strip()
    managed_path = pathlib.Path(managed_value).expanduser() if managed_value else None
    candidate_path = pathlib.Path(candidate_value).expanduser() if candidate_value else (
        ROOT / "data" / "managed_action_candidates.json"
    )
    if managed_path is None or not managed_path.is_file() or not candidate_path.is_file():
        raise DevError("catalogues managé/candidat absents")
    from action_certification_store import ActionCertificationStore
    from integrations.composio import ComposioProvider
    from managed_contract_reconciliation import reconcile_managed_versions
    return reconcile_managed_versions(
        candidates_path=candidate_path, managed_path=managed_path,
        provider_factory=lambda catalog: ComposioProvider.from_env(
            env=values, catalog=catalog,
        ),
        certification_store=ActionCertificationStore(values) if apply else None,
        apply=apply,
    )


def certify_sandbox_candidate(candidate_id: str) -> dict[str, Any]:
    """Run one exact synthetic scenario and persist metadata-only evidence."""
    values = _env_values()

    def private_path(env_name: str, fallback: pathlib.Path) -> pathlib.Path:
        value = str(values.get(env_name) or "").strip()
        target = pathlib.Path(value).expanduser() if value else fallback
        return target if target.is_absolute() else ROOT / target

    candidates_path = private_path(
        "FLUXO_ACTION_CANDIDATE_CATALOG", ROOT / "data" / "managed_action_candidates.json",
    )
    managed_value = str(values.get("FLUXO_MANAGED_ACTION_CATALOG") or "").strip()
    if not managed_value:
        raise DevError("catalogue managé absent")
    managed_path = pathlib.Path(managed_value).expanduser()
    if not managed_path.is_absolute():
        managed_path = ROOT / managed_path
    registry_path = private_path(
        "FLUXO_CERTIFICATION_SANDBOX_REGISTRY",
        ROOT / "data" / "certification_sandboxes.local.json",
    )
    scenarios_path = private_path(
        "FLUXO_CERTIFICATION_SANDBOX_SCENARIOS",
        ROOT / "data" / "certification_sandbox_scenarios.local.json",
    )
    if not all(path.is_file() for path in (
        candidates_path, managed_path, registry_path, scenarios_path,
    )):
        raise DevError("catalogues de certification sandbox incomplets")
    try:
        from action_certification_store import ActionCertificationStore
        from certification_sandbox import (
            BehavioralSandboxCatalog, CertificationSandboxRegistry,
        )
        from write_certification import certify_sandboxed_action
        registry = CertificationSandboxRegistry.from_file(registry_path)
        scenarios = BehavioralSandboxCatalog.from_file(scenarios_path)
        return certify_sandboxed_action(
            candidate_id=candidate_id, candidates_path=candidates_path,
            managed_path=managed_path, sandbox_registry=registry,
            sandbox_session_factory=scenarios.session,
            certification_store=ActionCertificationStore(values),
        )
    except Exception as exc:  # noqa: BLE001 - normalize without provider/fixture values
        raise DevError("certification sandbox refusée") from exc


def ensure_session(base_url: str = DEFAULT_BASE) -> dict[str, Any]:
    ensure_local_session(base_url=base_url, session_file=DEFAULT_SESSION_FILE)
    account = authenticated_account(base_url=base_url, session_file=DEFAULT_SESSION_FILE)
    return {"authenticated": True, "workspace_id": account.get("workspace_id")}


def run_pilot(*, budget: float = 4.0, resume: bool = False) -> int:
    if not 0 < budget <= 5.0:
        raise DevError("le pilote P0 impose un budget >0 et <=5 €")
    check = doctor()
    if not check["ready_for_paid_pilot"]:
        missing = [key for key in (
            "env_file", "openrouter_key", "managed_catalog_valid",
            "candidate_catalog_valid", "python_compile",
        ) if not check.get(key)]
        if not (check.get("composio_key") or check.get("modal_configured")):
            missing.append("managed_provider")
        raise DevError("préflight incomplet: " + ", ".join(missing))
    start_server()
    ensure_session()
    command = [
        sys.executable, str(EVAL / "campaign.py"),
        "--local-session", "--budget", str(budget),
        "--corpus", str(EVAL / "stratified_dev30.jsonl"),
        "--split", "dev", "--ids", ",".join(PILOT_IDS),
        "--state", str(RESULTS / "baseline_pilot_v1_state.json"),
        "--results", str(RESULTS / "baseline_pilot_v1.jsonl"),
        "--policy", "current",
    ]
    if resume:
        command.append("--resume")
    return subprocess.run(command, cwd=ROOT, check=False).returncode  # noqa: S603


def report_pilot() -> int:
    return subprocess.run([  # noqa: S603
        sys.executable, str(EVAL / "campaign.py"), "--report",
        "--results", str(RESULTS / "baseline_pilot_v1.jsonl"),
    ], cwd=ROOT, check=False).returncode


def reliability_tests() -> int:
    tests = [
        "tests/test_reliability_taxonomy.py", "tests/test_reliability_benchmark.py",
        "tests/test_benchmark_session.py", "tests/test_campaign_auth.py",
        "tests/test_unseen_app_benchmark.py", "tests/test_ml_core_reliability.py",
        "tests/test_client_ready_verifier.py", "tests/test_learned_routing.py",
        "tests/test_active_learning.py", "tests/test_distillation_pilot.py",
        "tests/test_reliability_program.py", "tests/test_model_routing.py",
        "tests/test_hidden_holdout.py", "tests/test_managed_dev30_campaign.py",
    ]
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-q", *tests], cwd=ROOT, check=False,
    ).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("session")
    pilot = sub.add_parser("pilot")
    pilot.add_argument("--budget", type=float, default=4.0)
    pilot.add_argument("--resume", action="store_true")
    sub.add_parser("report")
    sub.add_parser("test-reliability")
    reconcile = sub.add_parser("reconcile-contracts")
    reconcile.add_argument("--apply", action="store_true")
    certify = sub.add_parser("certify-sandbox")
    certify.add_argument("--candidate-id", required=True)
    args = parser.parse_args()
    try:
        if args.command == "doctor":
            print(json.dumps(doctor(), sort_keys=True))
            return 0
        if args.command == "start":
            print(json.dumps(start_server(), sort_keys=True))
            return 0
        if args.command == "stop":
            print(json.dumps(stop_server(), sort_keys=True))
            return 0
        if args.command == "session":
            if not server_is_fluxo():
                start_server()
            print(json.dumps(ensure_session(), sort_keys=True))
            return 0
        if args.command == "pilot":
            return run_pilot(budget=args.budget, resume=args.resume)
        if args.command == "report":
            return report_pilot()
        if args.command == "test-reliability":
            return reliability_tests()
        if args.command == "reconcile-contracts":
            print(json.dumps(reconcile_contracts(apply=args.apply), sort_keys=True))
            return 0
        if args.command == "certify-sandbox":
            print(json.dumps(certify_sandbox_candidate(args.candidate_id), sort_keys=True))
            return 0
    except (DevError, BenchmarkSessionError) as exc:
        print(f"fluxo-dev: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
