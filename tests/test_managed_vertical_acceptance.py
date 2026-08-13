from __future__ import annotations

import importlib
import json
import pathlib
import shutil
import sys
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import managed_vertical_acceptance as acceptance  # noqa: E402


class Catalog:
    def contracts(self, provider):
        return ()


class HealthyProvider:
    def list_accounts(self, workspace_id, app):
        return [{"id": f"account-{app}", "healthy": True}]


def test_acceptance_requires_both_provider_boundaries():
    for providers in ({}, {"composio": object()}, {"isolated_code": object()}):
        try:
            acceptance.run_acceptance("workspace-a", Catalog(), providers)
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("frontière provider incomplète acceptée")


def test_private_report_is_aggregate_and_mode_0600(tmp_path):
    report = {
        "schema_version": 1, "cases": 1, "passed": 0,
        "customer_outputs_persisted": False, "results": [],
    }
    target = tmp_path / "report.json"
    acceptance.write_private(target, report)
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.read_text().count("customer_outputs") == 1


def test_acceptance_plan_boundary_is_phase_only_and_secret_free(monkeypatch):
    secret = "private-customer-plan-value"

    def fail_plan(_catalog):
        raise RuntimeError(secret)

    monkeypatch.setattr(acceptance, "_cases", lambda: (
        acceptance.AcceptanceCase("safe-case", fail_plan),
    ))
    report = acceptance.run_acceptance(
        "workspace-a", Catalog(),
        {"composio": HealthyProvider(), "isolated_code": object()},
    )
    assert report["results"][0]["failure_categories"] == [
        "acceptance_plan_boundary",
    ]
    assert report["results"][0]["failed_steps"] == [{
        "step_id": "plan", "error_category": "acceptance_plan_boundary",
    }]
    assert secret not in json.dumps(report)


def test_acceptance_compile_boundary_is_phase_only_and_secret_free(monkeypatch):
    secret = "private-customer-compile-value"
    planned = SimpleNamespace(logical=SimpleNamespace(steps=()), trigger=None)

    class BrokenCompiler:
        def __init__(self, *_args, **_kwargs):
            pass

        def compile(self, *_args, **_kwargs):
            raise RuntimeError(secret)

    monkeypatch.setattr(acceptance, "ManagedProviderCompiler", BrokenCompiler)
    monkeypatch.setattr(acceptance, "_cases", lambda: (
        acceptance.AcceptanceCase("safe-case", lambda _catalog: planned),
    ))
    report = acceptance.run_acceptance(
        "workspace-a", Catalog(),
        {"composio": HealthyProvider(), "isolated_code": object()},
    )
    assert report["results"][0]["failure_categories"] == [
        "acceptance_compile_boundary",
    ]
    assert report["results"][0]["failed_steps"] == [{
        "step_id": "compile", "error_category": "acceptance_compile_boundary",
    }]
    assert secret not in json.dumps(report)


def test_acceptance_execution_boundary_is_phase_only_and_secret_free(monkeypatch):
    secret = "private-customer-execution-value"
    planned = SimpleNamespace(logical=SimpleNamespace(steps=()), trigger=None)

    class Compiler:
        def __init__(self, *_args, **_kwargs):
            pass

        def compile(self, *_args, **_kwargs):
            return SimpleNamespace(steps=())

    class BrokenExecutor:
        def __init__(self, *_args, **_kwargs):
            pass

        def execute(self, *_args, **_kwargs):
            raise RuntimeError(secret)

    monkeypatch.setattr(acceptance, "ManagedProviderCompiler", Compiler)
    monkeypatch.setattr(acceptance, "ManagedGraphExecutor", BrokenExecutor)
    monkeypatch.setattr(acceptance, "_cases", lambda: (
        acceptance.AcceptanceCase("safe-case", lambda _catalog: planned),
    ))
    report = acceptance.run_acceptance(
        "workspace-a", Catalog(),
        {"composio": HealthyProvider(), "isolated_code": object()},
    )
    assert report["results"][0]["failure_categories"] == [
        "acceptance_execution_boundary",
    ]
    assert report["results"][0]["failed_steps"] == [{
        "step_id": "execution", "error_category": "acceptance_execution_boundary",
    }]
    assert secret not in json.dumps(report)


def test_package_harness_accepts_server_flat_import_catalog(tmp_path):
    """The server's flat catalog remains compatible with the package harness."""
    packaged = importlib.import_module("eval.managed_vertical_acceptance")
    packaged_ir = importlib.import_module("eval.automation_ir")
    flat_catalog_module = importlib.import_module("managed_action_catalog")
    assert flat_catalog_module.Effect is not packaged_ir.Effect

    target = tmp_path / "managed-actions.json"
    shutil.copyfile(
        ROOT / "config" / "managed-actions.composio.pilot.json.example", target,
    )
    target.chmod(0o600)
    catalog = flat_catalog_module.ManagedActionCatalog.from_file(target)

    class ServerProvider(HealthyProvider):
        def effect_for_action(self, component_key, component_version):
            matches = [
                contract for contract in catalog.contracts("composio")
                if contract.component_key == component_key
                and contract.component_version == component_version
            ]
            return matches[0].effect.value if len(matches) == 1 else None

        def action_is_idempotent(self, component_key, component_version):
            return False

        def action_delivery_semantics(self, component_key, component_version):
            return None

        def execute_action(self, *_args, **_kwargs):
            return {"results": []}

    class ServerCodeProvider:
        def effect_for_code(self, runtime, runtime_version):
            return "read"

        def execute_code(self, *_args, **_kwargs):
            return {"rows": [], "company_count": 0, "contact_count": 0}

    report = packaged.run_acceptance(
        "workspace-a", catalog,
        {"composio": ServerProvider(), "isolated_code": ServerCodeProvider()},
        case_ids=frozenset({"hubspot_report"}),
    )
    assert report["passed"] == report["cases"] == 1
    assert report["results"][0]["reads_succeeded"] == 3
