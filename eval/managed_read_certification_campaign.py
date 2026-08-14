"""Bounded, real-read certification campaign for connected Composio apps.

This is deliberately not a bulk runner over the provider catalogue.  It only
tries read candidates for applications with exactly one healthy tenant account,
uses bounded discovery cascades for missing identifiers, and persists only the
same metadata-only contract created by :func:`certify_read`.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from contextlib import contextmanager
import fcntl
import json
import os
import pathlib
import sys
import tempfile
from typing import Any

try:
    from .action_candidate_planner import CandidateAction, CandidateActionCatalog
    from .action_certification import (ActionCertificationError,
                                       automatic_read_probe_inputs,
                                       automatic_operation,
                                       cascade_discovery_values, certify_read)
    from .managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateAction, CandidateActionCatalog
    from action_certification import (ActionCertificationError, automatic_read_probe_inputs,
                                      automatic_operation, cascade_discovery_values, certify_read)
    from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError


ROOT = pathlib.Path(__file__).resolve().parent.parent


class ManagedReadCampaignError(ValueError):
    """The campaign configuration crosses a bounded safety contract."""


def _already_certified(catalog: ManagedActionCatalog, candidate: CandidateAction) -> bool:
    return any(
        row.provider == candidate.provider
        and row.app == candidate.app
        and row.provider_action == candidate.action
        and row.provider_version == candidate.version
        for row in catalog.contracts(candidate.provider)
    )


def _candidates(
    catalog: CandidateActionCatalog, managed: ManagedActionCatalog,
    healthy_apps: frozenset[str],
) -> tuple[CandidateAction, ...]:
    """Return deterministic, safe candidates, preferring low-input discovery."""
    rows = [
        row for row in catalog._rows  # private only inside this evaluator
        if row.provider == "composio" and row.effect == "read"
        and row.sandbox_read_eligible and row.managed_auth_available
        and row.app in healthy_apps
        and not _already_certified(managed, row)
    ]
    rows.sort(key=lambda row: (len(row.required_inputs), row.app, row.action, row.version))
    return tuple(rows)


def _write_progress(
    path: pathlib.Path | None, *, certified: int, provider_reads: int,
    skipped: int, attempts: list[dict[str, str]],
) -> None:
    """Atomically persist aggregate, secret-free campaign progress when asked."""
    if path is None:
        return
    target = pathlib.Path(path)
    if target.is_symlink() or not target.parent.is_dir():
        raise ManagedReadCampaignError("chemin de progression invalide")
    status = str(attempts[-1].get("status") if attempts else "starting")
    payload = json.dumps({
        "certified": certified,
        "provider_reads": provider_reads,
        "skipped": skipped,
        "attempts": len(attempts),
        "last_status": status,
    }, ensure_ascii=False, sort_keys=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(temporary, target)
        target.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def _exclusive_campaign_lock(managed_path: pathlib.Path):
    """Prevent concurrent promotion campaigns from racing on one manifest."""
    path = pathlib.Path(f"{managed_path}.campaign.lock")
    if path.is_symlink():
        raise ManagedReadCampaignError("verrou de campagne invalide")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ManagedReadCampaignError("verrou de campagne indisponible") from exc
    try:
        os.fchmod(descriptor, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ManagedReadCampaignError("une campagne de certification est déjà active") from exc
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def run_campaign(
    *, workspace_id: str, candidates_path: pathlib.Path, managed_path: pathlib.Path,
    provider_factory: Callable[[ManagedActionCatalog], Any],
    max_certifications: int = 30, max_provider_reads: int = 90,
    progress_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Promote safe reads, returning only secret-free campaign telemetry.

    ``max_provider_reads`` counts actual tool reads, including resource
    discovery.  Account inventory lookups do not count as workflow reads.  A
    provider response, account id and discovered resource id never enter the
    returned result.
    """
    workspace = str(workspace_id or "").strip()
    if not workspace or len(workspace) > 240:
        raise ManagedReadCampaignError("workspace de campagne invalide")
    if not 1 <= int(max_certifications) <= 100:
        raise ManagedReadCampaignError("limite de certifications invalide")
    if not int(max_certifications) <= int(max_provider_reads) <= 300:
        raise ManagedReadCampaignError("budget de lectures invalide")
    with _exclusive_campaign_lock(managed_path):
        candidate_catalog = CandidateActionCatalog.from_file(candidates_path)
        initial = ManagedActionCatalog.from_file(managed_path)
        # One tenant-owned inventory call bounds the campaign to applications the
        # customer actually connected. It avoids making one remote call for every
        # catalogue app before even reaching a plausible action.
        try:
            inventory_provider = provider_factory(initial)
            inventory = inventory_provider.list_accounts(workspace)
        except Exception as exc:  # noqa: BLE001 - no provider detail is public
            raise ManagedReadCampaignError("inventaire des comptes indisponible") from exc
        healthy_count: dict[str, int] = {}
        for account in inventory:
            if isinstance(account, Mapping) and account.get("healthy") is True:
                app = str(account.get("app") or "").strip()
                if app:
                    healthy_count[app] = healthy_count.get(app, 0) + 1
        healthy_apps = frozenset(app for app, count in healthy_count.items() if count == 1)
        selected = _candidates(candidate_catalog, initial, healthy_apps)
        attempts: list[dict[str, str]] = []
        certified = 0
        provider_reads = 0
        skipped = 0
        _write_progress(progress_path, certified=certified, provider_reads=provider_reads,
                        skipped=skipped, attempts=attempts)

        for candidate in selected:
            if certified >= int(max_certifications) or provider_reads >= int(max_provider_reads):
                break
            try:
                inputs = automatic_read_probe_inputs(
                    candidate_id=candidate.key, candidates_path=candidates_path,
                )
            except (ActionCertificationError, ValueError):
                inputs = None
            if inputs is None:
                remaining = int(max_provider_reads) - provider_reads
                if remaining < 2:
                    break
                try:
                    cascade = cascade_discovery_values(
                        workspace_id=workspace, target_candidates=(candidate,),
                        candidates_path=candidates_path, managed_path=managed_path,
                        provider_factory=provider_factory,
                        maximum_depth=4, maximum_calls=min(12, remaining - 1),
                    )
                    provider_reads += int(cascade["attempted"])
                    inputs = automatic_read_probe_inputs(
                        candidate_id=candidate.key, candidates_path=candidates_path,
                        resolved_values=(cascade.get("values") or {}).get(candidate.app, {}),
                    )
                except (ActionCertificationError, ManagedCatalogError, OSError, RuntimeError, ValueError):
                    inputs = None
            if inputs is None:
                skipped += 1
                attempts.append({"candidate": candidate.key, "status": "needs_resource"})
                _write_progress(progress_path, certified=certified, provider_reads=provider_reads,
                                skipped=skipped, attempts=attempts)
                continue
            if provider_reads >= int(max_provider_reads):
                break
            try:
                # The function performs one actual, schema-revalidated read and
                # atomically promotes only metadata if it succeeds.
                # Reload after an earlier promotion: the name must never collide
                # with a contract added during this same campaign.
                operation = automatic_operation(
                    candidate_id=candidate.key,
                    candidates_path=candidates_path,
                    managed=ManagedActionCatalog.from_file(managed_path),
                )
                result = certify_read(
                    workspace_id=workspace, candidate_id=candidate.key,
                    operation=operation, inputs=inputs, candidates_path=candidates_path,
                    managed_path=managed_path, provider_factory=provider_factory,
                )
                provider_reads += 1
                certified += 1
                attempts.append({
                    "candidate": candidate.key, "status": "certified",
                    "operation": str(result["operation"]),
                })
            except (ActionCertificationError, ManagedCatalogError, OSError, RuntimeError, ValueError):
                provider_reads += 1
                attempts.append({"candidate": candidate.key, "status": "rejected"})
            _write_progress(progress_path, certified=certified, provider_reads=provider_reads,
                            skipped=skipped, attempts=attempts)
        return {
            "certified": certified,
            "provider_reads": provider_reads,
            "skipped": skipped,
            "healthy_apps": len(healthy_apps),
            "stopped": (
                "certification_limit" if certified >= int(max_certifications)
                else "read_budget" if provider_reads >= int(max_provider_reads)
                else "candidates_exhausted"
            ),
            "attempts": attempts,
        }


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--max-certifications", type=int, default=30)
    parser.add_argument("--max-provider-reads", type=int, default=90)
    parser.add_argument("--candidates", type=pathlib.Path,
                        default=ROOT / "data/managed_action_candidates.json")
    parser.add_argument("--managed", type=pathlib.Path,
                        default=ROOT / "data/managed_actions.local.json")
    parser.add_argument("--progress-file", type=pathlib.Path,
                        help="fichier local 0600 de suivi agrégé, sans données client")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "site"))
    from integrations.composio import ComposioProvider
    result = run_campaign(
        workspace_id=args.workspace_id, candidates_path=args.candidates,
        managed_path=args.managed, provider_factory=lambda catalog: ComposioProvider.from_env(catalog=catalog),
        max_certifications=args.max_certifications,
        max_provider_reads=args.max_provider_reads,
        progress_path=args.progress_file,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":  # pragma: no cover
    _main()
