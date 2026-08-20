#!/usr/bin/env python3
"""Serveur du site n8n verified : sert les pages + branche l'usine (eval/) derrière.

Endpoints (POST JSON):
  /api/questions  {ask}                 -> {text}   (intake.py)
  /api/plan       {ask,answers}         -> {text}
  /api/connectors {ask,answers}         -> {text}
  /api/build      {ask,answers,plan}    -> {job}     (lance mvp_pipeline en fond)
  /api/status     {job}                 -> {log,done,costs,workflow,modules,guide}

Lancer:  python3 site/server.py   puis  http://127.0.0.1:8800
"""

from __future__ import annotations

import copy
import json
import hashlib
import ipaddress
import os
import pathlib
import re
import ssl
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SITE = pathlib.Path(__file__).parent
ROOT = SITE.parent
EVAL = ROOT / "eval"
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(EVAL))
sys.path.insert(0, str(SITE))


def _verified_tls_context() -> ssl.SSLContext:
    """Return a normal certificate-validating TLS context.

    Some macOS Python installations do not use the system CA bundle.  ``certifi``
    is an acceptable CA source, but certificate and hostname verification must
    never be disabled to work around that packaging issue.
    """
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _static_file(request_path: str) -> pathlib.Path | None:
    """Resolve a requested static path without ever escaping :data:`SITE`.

    Resolution is deliberately performed after URL decoding and follows symlinks;
    the final path must still be contained by the canonical site root.  Malformed
    encodings, NUL bytes and missing files fail closed.
    """
    import urllib.parse

    try:
        decoded = urllib.parse.unquote(str(request_path or ""), errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None
    if "\x00" in decoded:
        return None
    root = SITE.resolve()
    try:
        candidate = (root / decoded.lstrip("/")).resolve()
        candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def _trusted_proxy_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse explicitly configured reverse-proxy IPs/CIDRs, ignoring bad entries."""
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in str(os.environ.get("FLUXO_TRUSTED_PROXIES") or "").split(","):
        value = raw.strip()
        if not value:
            continue
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _safe_client_ip(peer_ip: str, forwarded_for: str | None = None) -> str:
    """Return the rate-limit identity without trusting arbitrary proxy headers.

    ``X-Forwarded-For`` is considered only when the TCP peer is loopback or belongs
    to ``FLUXO_TRUSTED_PROXIES``.  From an accepted header, the last syntactically
    valid address is used.  Otherwise the normalized socket peer is authoritative.
    """
    try:
        peer = ipaddress.ip_address(str(peer_ip or "").split("%", 1)[0].strip())
    except ValueError:
        return "unknown"
    trusted = peer.is_loopback or any(peer in network for network in _trusted_proxy_networks())
    if trusted and forwarded_for:
        valid: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
        for raw in str(forwarded_for).split(","):
            try:
                valid.append(ipaddress.ip_address(raw.strip().split("%", 1)[0]))
            except ValueError:
                continue
        if valid:
            return str(valid[-1])
    return str(peer)


def _load_dotenv(path: pathlib.Path) -> None:
    """Load local key/value settings when available, without overriding the shell.

    Unit tests import this module without secrets and must therefore not depend on
    a developer's ignored ``.env`` file. Production validates required settings
    at process startup below, before opening the HTTP port.
    """
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip().strip("'\""))


_load_dotenv(SITE.parent / ".env")

from harness import extract_json, gen_openrouter, json_error  # noqa: E402
from intake import (CONNECT_JSON_PROMPT, FREE_TEXT_RULE, MODIFY_Q_PROMPT,  # noqa: E402
                    PLAN_PROMPT, PROFILE_QUESTIONS, Q_JSON_PROMPT, Q_PROMPT,
                    SOURCE_PROMPT, ensure_resource_questions, filter_known_questions, placed_values,
                    normalize_question_options, wants_deep_questions)
from model_routing import assess_workflow_difficulty  # noqa: E402
from runtime_selector import (default_runtime_profiles, parse_action_contracts,  # noqa: E402
                              planning_payload as runtime_planning_payload)
from action_catalog import action_contracts_by_effect  # noqa: E402
from automation_ir import AutomationIR, Effect, StepKind, TriggerKind  # noqa: E402
from fluxo_primitives import PRIMITIVES, validate_primitive  # noqa: E402
from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError  # noqa: E402
from managed_trigger_catalog import (ManagedTriggerCatalog,  # noqa: E402
                                     ManagedTriggerError)
from managed_compiler import (ManagedCompileContext, ManagedMultiProviderCompiler,  # noqa: E402
                              ManagedProviderCompiler)
from managed_executor import ExecutionMode, ManagedGraphExecutor  # noqa: E402
from managed_planner import (ManagedPlannerError, parse_logical_plan,  # noqa: E402
                             parse_missing_values, planner_prompt)
from hierarchical_planner import (HierarchicalPlan, HierarchicalPlannerError,  # noqa: E402
                                  allowed_hierarchy_operations, binding_prompt,
                                  generic_discovery_operations, hierarchy_prompt,
                                  validate_bound_hierarchy)
from managed_intake import (contextualize_questions, discovery_operations,  # noqa: E402
                            intake_default_context, resource_bindings, resource_options,
                            resource_prompt_context)
from action_candidate_planner import (CandidateActionCatalog,  # noqa: E402
                                      CandidateCatalogError,
                                      automatic_read_preflight_selection,
                                      automatic_sandbox_preflight_selection,
                                      capability_review_status,
                                      capability_selection_prompt,
                                      detects_pure_compute_request,
                                      parse_capability_selection,
                                      parse_candidate_selection)
from vertical_called_contacts import (build_called_contacts_plan,  # noqa: E402
                                      called_contacts_mini_software_spec,
                                      called_contacts_required_operations,
                                      called_contacts_planner_instruction,
                                      detects_called_contacts_vertical)
from vertical_email_journal import (build_email_journal_plan,  # noqa: E402
                                    detects_email_journal_vertical,
                                    email_journal_mini_software_spec,
                                    email_journal_required_operations,
                                    email_journal_planner_instruction)
from vertical_common_managed import (build_common_vertical_plan,  # noqa: E402
                                     common_vertical_mini_software_spec,
                                     common_vertical_missing_values,
                                     common_vertical_required_operations)
from setup_guide import guide as build_guide  # noqa: E402
from validator import _catalog, repair, validate  # noqa: E402
from telemetry import config_issues  # noqa: E402
from oauth import (OAuthConfigurationError, begin_google_local_pilot,  # noqa: E402
                   begin_google_login, complete_google_login,
                   complete_google_local_pilot, provider_for_credential,
                   public_oauth_status, google_local_pilot_connected,
                   google_local_pilot_n8n_credential_data,
                   begin_google_workspace_connection,
                   complete_google_workspace_connection,
                   google_workspace_n8n_credential_data,
                   google_workspace_connected, google_callback_owner)
from identity import (IdentityError, SESSION_COOKIE, current_session,  # noqa: E402
                      expired_session_cookie, login_google, logout,
                      session_cookie)
from billing import (BillingError, InsufficientCredits, credit_status,  # noqa: E402
                     release_credits, reserve_available_credits,
                     settle_credits)
from integrations.pipedream import (PipedreamProvider,  # noqa: E402
                                    public_status as pipedream_public_status)
from integrations.composio import (ComposioAPIError, ComposioProvider,  # noqa: E402
                                   public_status as composio_public_status)
from integrations.oomol import (OOMOLProvider,  # noqa: E402
                                public_status as oomol_public_status)
from integrations.managed_auth import (PILOT_APPS, PROVIDERS, canonical_app,  # noqa: E402
                                       canonical_from_provider, composio_app,
                                       provider_name, public_account,
                                       safe_connect_link)
from automation_store import (AutomationStore, AutomationStoreError)  # noqa: E402
from mini_software_store import (MiniSoftwareStore,  # noqa: E402
                                 MiniSoftwareStoreError)
from action_certification_store import (ActionCertificationStore,  # noqa: E402
                                        ActionCertificationStoreError)
from action_certification import (ActionCertificationError,  # noqa: E402
                                  automatic_operation,
                                  automatic_read_probe_inputs,
                                  cascade_discovery_values,
                                  discovery_probe_values,
                                  certify_read,
                                  certify_schema_bound_read)
from managed_contract_reconciliation import reuse_global_proof  # noqa: E402
from write_certification import (WriteCertificationError,  # noqa: E402
                                 certify_schema_bound_write)
from universal_action_support import certify_generated_effect_readiness  # noqa: E402
from mini_software import (MiniSoftwareError, MiniSoftwareSpec,  # noqa: E402
                           compile_mini_software,
                           compile_projected_mini_software)
from pipedream_runtime import (CalledContactsConfig, CalledContactsRunner,  # noqa: E402
                               ManagedRuntimeError, PipedreamRuntimeWorker)
from managed_runtime import (ManagedRepairWorker, ManagedRuntimeWorker,  # noqa: E402
                             StoreMeteredProvider)
from managed_repairs import repair_missing_reference_dependency  # noqa: E402
from temporal_policy import build_temporal_policy, validate_temporal_values  # noqa: E402
from managed_webhooks import ManagedWebhookError, verify_composio_event  # noqa: E402
from runtime_identity import runtime_source_identity  # noqa: E402
from polyglot_runtime import (Language, ModalSandboxBackend,  # noqa: E402
                              PolyglotExecutionProvider, PolyglotRuntime,
                              REVIEWED_RUNTIMES)


_PIPEDREAM_PROVIDER: PipedreamProvider | None = None
_COMPOSIO_PROVIDER: ComposioProvider | None = None
_OOMOL_PROVIDER: OOMOLProvider | None = None
_AUTOMATION_STORE: AutomationStore | None = None
_MINI_SOFTWARE_STORE: MiniSoftwareStore | None = None
_PIPEDREAM_RUNTIME_WORKER: PipedreamRuntimeWorker | None = None
_MANAGED_RUNTIME_WORKER: ManagedRuntimeWorker | None = None
_MANAGED_REPAIR_WORKER: ManagedRepairWorker | None = None
_MANAGED_DEPLOY_LOCK = threading.Lock()
_MANAGED_CATALOG_LOCK = threading.RLock()
_ACTION_CERTIFICATION_LOCK = threading.Lock()
_MANAGED_ACTION_CATALOG: ManagedActionCatalog | None = None
_ACTION_CANDIDATE_CATALOG: CandidateActionCatalog | None = None
_ACTION_CERTIFICATION_STORE: ActionCertificationStore | None = None
_POLYGLOT_PROVIDER: PolyglotExecutionProvider | None = None
_PIPEDREAM_ACCOUNT_ID = re.compile(r"^apn_[A-Za-z0-9_-]{1,180}$")
_PIPEDREAM_APP_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")
# Fluxo exposes only this reviewed pilot subset, regardless of the much larger
# Pipedream registry. Keep it in the same order as the profile selector.
_PIPEDREAM_PILOT_APPS = (
    "google_drive",
    "google_sheets",
    "gmail",
    "hubspot",
    "notion",
    "slack",
)
_PIPEDREAM_PILOT_APP_SET = frozenset(_PIPEDREAM_PILOT_APPS)
_RUNTIME_SOURCE_IDENTITY = runtime_source_identity(ROOT)

# Connection discovery only: this does not grant execution rights.  Exact
# action contracts remain the sole authority for running an integration.
_FEATURED_COMPOSIO_CONNECT_APPS = (
    "stripe", "trello", "asana", "dropbox", "quickbooks", "salesforce",
)

# This is an onboarding queue, not an execution allow-list.  Each entry is a
# common customer application which can be connected through the official
# provider page.  The short explanation is deliberately product-facing: a
# person should not have to know a provider slug to decide whether to connect
# an application.  Adding an entry here never grants its actions permission to
# run; that still requires a pinned, certified action contract.
_GUIDED_COMPOSIO_CONNECTIONS = (
    ("gmail", "Gmail", "Lire, classer ou préparer des emails."),
    ("google_drive", "Google Drive", "Retrouver et classer vos fichiers."),
    ("google_sheets", "Google Sheets", "Mettre à jour vos tableaux."),
    ("googlecalendar", "Google Agenda", "Créer et suivre des rendez-vous."),
    ("googledocs", "Google Docs", "Lire ou préparer des documents."),
    ("slack", "Slack", "Publier des alertes et résumer les échanges."),
    ("notion", "Notion", "Lire et mettre à jour vos pages et bases."),
    ("hubspot", "HubSpot", "Suivre prospects, contacts et ventes."),
    ("airtable", "Airtable", "Synchroniser des bases de données légères."),
    ("linear", "Linear", "Suivre les tickets produit et techniques."),
    ("github", "GitHub", "Suivre dépôts, issues et pull requests."),
    ("trello", "Trello", "Suivre les cartes et les tableaux."),
    ("asana", "Asana", "Suivre les tâches et les projets."),
    ("dropbox", "Dropbox", "Retrouver et classer des fichiers."),
    ("jira", "Jira", "Suivre les tickets et incidents."),
    ("discord", "Discord", "Publier des messages et lire des échanges."),
    ("microsoft_teams", "Microsoft Teams", "Suivre les canaux et messages."),
    ("outlook", "Outlook", "Lire et préparer des emails Microsoft."),
    ("onedrive", "OneDrive", "Retrouver et classer des fichiers Microsoft."),
    ("calendly", "Calendly", "Suivre les prises de rendez-vous."),
    ("stripe", "Stripe", "Suivre paiements et événements de test."),
    ("shopify", "Shopify", "Suivre commandes et clients de boutique."),
    ("salesforce", "Salesforce", "Synchroniser le CRM."),
    ("youtube", "YouTube", "Suivre les vidéos et statistiques."),
    ("reddit", "Reddit", "Suivre des publications et discussions."),
    ("figma", "Figma", "Suivre les fichiers de conception."),
    ("docusign", "DocuSign", "Suivre les documents à signer."),
    ("google_tasks", "Google Tasks", "Lire et organiser les tâches."),
    ("linkedin", "LinkedIn", "À connecter seulement pour un besoin commercial précis."),
)
_INTEGRATION_RATE_LOG: dict[tuple[str, str], list[float]] = {}
_INTEGRATION_RATE_LOCK = threading.Lock()
_INTEGRATION_LIMITS = {
    # A guided OAuth session legitimately opens one official consent page per
    # app.  Twenty links/hour made the product unusable for a person connecting
    # a normal stack in one sitting, while the global limit still provides a
    # meaningful brake against provider abuse.
    "connect": (100, 3600, 1_200),
    "connect_secret": (10, 3600, 100),
    "accounts": (300, 3600, 3000),
    "disconnect": (30, 3600, 300),
    "oauth_catalog": (120, 3600, 3_000),
}


def _pipedream_provider() -> PipedreamProvider:
    """Return one process-local client so its short-lived server token is reused."""
    global _PIPEDREAM_PROVIDER
    if _PIPEDREAM_PROVIDER is None:
        _PIPEDREAM_PROVIDER = PipedreamProvider.from_env()
    return _PIPEDREAM_PROVIDER


def _composio_provider() -> ComposioProvider:
    """Return one process-local Composio client without exposing its API key."""
    global _COMPOSIO_PROVIDER
    if _COMPOSIO_PROVIDER is None:
        _COMPOSIO_PROVIDER = ComposioProvider.from_env(catalog=_managed_action_catalog())
    return _COMPOSIO_PROVIDER


def _oomol_provider() -> OOMOLProvider:
    """Return one process-local OOMOL ProjectConnector client."""
    global _OOMOL_PROVIDER
    if _OOMOL_PROVIDER is None:
        _OOMOL_PROVIDER = OOMOLProvider.from_env(catalog=_managed_action_catalog())
    return _OOMOL_PROVIDER


def _managed_auth_provider(provider: str):
    """Resolve only an explicitly selected provider; never fail over silently."""
    provider_id = provider_name(provider)
    if provider_id == "composio":
        return _composio_provider()
    if provider_id == "oomol":
        return _oomol_provider()
    return _pipedream_provider()


def _managed_auth_statuses() -> list[dict[str, Any]]:
    """Normalize browser-safe capabilities across all configured vaults."""
    statuses = {
        "composio": composio_public_status(),
        "oomol": oomol_public_status(),
        "pipedream": pipedream_public_status(),
    }
    result = []
    for provider_id in PROVIDERS:
        raw = statuses[provider_id]
        result.append({
            "provider": provider_id,
            "label": str(raw.get("label") or provider_id.title())[:80],
            "ready": raw.get("ready") is True,
            "environment": str(raw.get("environment") or "invalid")[:24],
            "mode": "managed_auth",
            "connect": raw.get("connect", True) is True,
            "accounts": raw.get("accounts", True) is True,
            "disconnect": raw.get("disconnect", provider_id != "oomol") is True,
            "execution_certified": raw.get("execution_certified") is True,
        })
    return result


def _default_managed_auth_provider(statuses: list[dict[str, Any]]) -> str | None:
    """Choose a UI default only; each mutation still carries an explicit provider."""
    configured = str(os.environ.get("FLUXO_MANAGED_AUTH_DEFAULT") or "").strip().lower()
    ready = {str(status["provider"]) for status in statuses if status.get("ready") is True}
    if configured in ready:
        return configured
    return next((provider for provider in PROVIDERS if provider in ready), None)


def _guided_composio_connections(workspace_id: str) -> list[dict[str, Any]]:
    """Return a safe, ordered OAuth onboarding queue for one workspace.

    Accounts are inspected once and projected through ``public_account``.  No
    token, external account identifier or provider response is returned.  The
    normal connect endpoint remains the final authority before a browser can
    be sent to an official OAuth page.
    """
    provider = _managed_auth_provider("composio")
    accounts = [
        public for raw in provider.list_accounts(workspace_id)
        if isinstance(raw, dict)
        for public in [public_account("composio", raw)]
        if public is not None
    ]
    result: list[dict[str, Any]] = []
    for app, label, purpose in _GUIDED_COMPOSIO_CONNECTIONS:
        healthy = [
            account for account in accounts
            if account.get("app") == app and account.get("healthy") is True
        ]
        result.append({
            "provider": "composio",
            "app": app,
            "label": label,
            "purpose": purpose,
            "connected": len(healthy) == 1,
            "ambiguous": len(healthy) > 1,
        })
    return result


def _automation_store() -> AutomationStore:
    """Return the encrypted process-local automation repository."""
    global _AUTOMATION_STORE
    if _AUTOMATION_STORE is None:
        _AUTOMATION_STORE = AutomationStore()
    return _AUTOMATION_STORE


def _mini_software_store() -> MiniSoftwareStore:
    """Return the encrypted process-local mini-software projection store."""
    global _MINI_SOFTWARE_STORE
    if _MINI_SOFTWARE_STORE is None:
        _MINI_SOFTWARE_STORE = MiniSoftwareStore()
    return _MINI_SOFTWARE_STORE


def _managed_action_catalog() -> ManagedActionCatalog:
    """Load one private reviewed manifest; an absent manifest certifies nothing."""
    global _MANAGED_ACTION_CATALOG
    with _MANAGED_CATALOG_LOCK:
        if _MANAGED_ACTION_CATALOG is None:
            path = str(os.environ.get("FLUXO_MANAGED_ACTION_CATALOG") or "").strip()
            _MANAGED_ACTION_CATALOG = (
                ManagedActionCatalog.from_file(path) if path else ManagedActionCatalog()
            )
    return _MANAGED_ACTION_CATALOG


def _managed_action_catalog_path() -> pathlib.Path:
    """Return the configured private authority path or fail closed."""
    value = str(os.environ.get("FLUXO_MANAGED_ACTION_CATALOG") or "").strip()
    if not value:
        raise ActionCertificationError("manifeste managé privé absent")
    return pathlib.Path(value)


def _action_candidate_catalog_path() -> pathlib.Path:
    """Return the same private discovery snapshot used by the planner."""
    configured = str(os.environ.get("FLUXO_ACTION_CANDIDATE_CATALOG") or "").strip()
    return pathlib.Path(configured) if configured else (
        SITE.parent / "data/managed_action_candidates.json"
    )


def _reload_managed_action_catalog() -> ManagedActionCatalog:
    """Reload certified authority and update the long-lived provider atomically."""
    global _MANAGED_ACTION_CATALOG
    fresh = ManagedActionCatalog.from_file(_managed_action_catalog_path())
    with _MANAGED_CATALOG_LOCK:
        _MANAGED_ACTION_CATALOG = fresh
        if _COMPOSIO_PROVIDER is not None:
            _COMPOSIO_PROVIDER.replace_catalog(fresh)
    return fresh


def _action_candidate_catalog() -> CandidateActionCatalog:
    """Load discovery metadata; it never grants execution authority."""
    global _ACTION_CANDIDATE_CATALOG
    if _ACTION_CANDIDATE_CATALOG is None:
        configured = str(os.environ.get("FLUXO_ACTION_CANDIDATE_CATALOG") or "").strip()
        path = pathlib.Path(configured) if configured else (
            SITE.parent / "data/managed_action_candidates.json"
        )
        _ACTION_CANDIDATE_CATALOG = CandidateActionCatalog.from_file(path)
    return _ACTION_CANDIDATE_CATALOG


def _action_candidate_catalog_status() -> dict[str, Any]:
    """Return a secret-free readiness result for discovery metadata.

    Candidate metadata never grants execution authority, but an evaluation run
    without it cannot distinguish an unseen application from a truly unsupported
    operation. Keep this separate from managed runtime readiness so already
    certified applications remain usable during a discovery outage.
    """
    try:
        catalog = _action_candidate_catalog()
    except (CandidateCatalogError, OSError, ValueError):
        return {
            "ready": False,
            "candidate_count": 0,
            "diagnostic_code": "candidate_catalog_unavailable",
        }
    return {
        "ready": True,
        "candidate_count": len(catalog),
        "diagnostic_code": None,
    }


def _action_certification_store() -> ActionCertificationStore:
    """Return global proofs plus tenant-scoped demand telemetry."""
    global _ACTION_CERTIFICATION_STORE
    if _ACTION_CERTIFICATION_STORE is None:
        _ACTION_CERTIFICATION_STORE = ActionCertificationStore()
    return _ACTION_CERTIFICATION_STORE


def _automatic_discovery_probe_values(
    workspace_id: str, apps: set[str],
) -> dict[str, dict[str, Any]]:
    """Resolve resource IDs privately through already certified discovery reads.

    Values returned here never leave the current certification call. Only the
    final winning action contract and an output shape may be persisted.
    """
    providers = _managed_runtime_providers()
    catalog = _managed_action_catalog()
    resolved: dict[str, dict[str, Any]] = {}
    for app in sorted(apps):
        for provider_id, provider in providers.items():
            try:
                accounts = [
                    row for row in provider.list_accounts(workspace_id, app)
                    if row.get("healthy") is True
                ]
            except Exception:  # noqa: BLE001 - provider details stay private
                continue
            if len(accounts) != 1:
                continue
            available = {row.operation for row in catalog.contracts(provider_id)}
            for operation in discovery_operations(app, available):
                try:
                    contract = catalog.require_operation(provider_id, operation)
                    if contract.effect is not Effect.READ or contract.required_inputs:
                        continue
                    inputs: dict[str, Any] = {}
                    for field in contract.allowed_inputs:
                        normalized = re.sub(r"[^a-z0-9]+", "", field.lower())
                        if normalized in {
                            "first", "limit", "maxrecords", "maxresults",
                            "pagesize", "perpage", "top",
                        }:
                            inputs[field] = 1
                    output = provider.execute_action(
                        workspace_id, contract.component_key, contract.component_version,
                        str(accounts[0].get("id") or ""), inputs,
                    )
                    values = discovery_probe_values(output, operation=operation)
                    for key, value in values.items():
                        resolved.setdefault(app, {}).setdefault(key, value)
                except Exception:  # noqa: BLE001 - raw values/errors stay private
                    continue
    return resolved


def _automatic_read_certification(
    workspace_id: str, candidates, *, maximum: int = 8,
) -> dict[str, Any]:
    """Certify exact non-destructive candidates and hot-reload authority.

    This runs inside the already-backgrounded build. It is deliberately bounded,
    never performs writes, never invents customer values and never returns
    provider output. A selected write may receive a schema-bound, at-most-once
    contract after exact live metadata validation; its real effect still requires
    explicit activation. Required resource identifiers are resolved only through
    already-certified discovery reads and remain ephemeral in process memory.
    Values which are neither discoverable nor safely probeable remain queued for
    a contextual user question.
    """
    workspace = str(workspace_id or "")
    if not workspace or not 1 <= int(maximum) <= 12:
        raise ActionCertificationError("lot automatique invalide")
    rows = tuple(candidates)
    if not rows:
        return {"attempted": 0, "certified": 0, "reused": 0, "pending": []}
    queue = _action_certification_store()
    queued = queue.enqueue(workspace, rows)
    queued_by_id = {str(row["candidate_id"]): row for row in queued}
    candidate_path = _action_candidate_catalog_path()
    managed_path = _managed_action_catalog_path()
    unresolved_apps: set[str] = set()
    for row in rows[:int(maximum)]:
        if row.effect != "read" or not row.sandbox_read_eligible:
            continue
        try:
            if automatic_read_probe_inputs(
                candidate_id=row.key, candidates_path=candidate_path,
            ) is None:
                unresolved_apps.add(str(row.app))
        except (ActionCertificationError, CandidateCatalogError):
            continue
    # First reuse known reviewed discovery reads, then extend them through a
    # bounded candidate-only cascade.  Values stay in process memory; neither
    # account/resource ids nor provider output are returned in job telemetry.
    resolved_by_app = (
        _automatic_discovery_probe_values(workspace, unresolved_apps)
        if unresolved_apps else {}
    )
    discovery = {"attempted": 0, "resolved": 0, "depth": 0}
    if unresolved_apps:
        try:
            cascade = cascade_discovery_values(
                workspace_id=workspace,
                target_candidates=tuple(
                    row for row in rows if str(row.app) in unresolved_apps
                ),
                candidates_path=candidate_path, managed_path=managed_path,
                provider_factory=lambda catalog: ComposioProvider.from_env(catalog=catalog),
                maximum_depth=4, maximum_calls=min(12, int(maximum)),
            )
            discovery = {
                key: int(cascade.get(key, 0))
                for key in ("attempted", "resolved", "depth")
            }
            for app, values in (cascade.get("values") or {}).items():
                if not isinstance(values, dict):
                    continue
                bucket = resolved_by_app.setdefault(str(app), {})
                for key, value in values.items():
                    if key not in bucket and len(bucket) < 80:
                        bucket[key] = value
        except (ActionCertificationError, CandidateCatalogError, ManagedCatalogError,
                RuntimeError, OSError, ValueError):
            # The existing reviewed discovery path is sufficient for many
            # actions. A candidate cascade failure never leaks its reason nor
            # blocks a value-free direct certification.
            pass
    certified = 0
    reused = 0
    attempted = 0
    for candidate in rows:
        if attempted >= int(maximum):
            break
        state = queued_by_id.get(candidate.key, {}).get("state")
        if state == "certified_global":
            try:
                with _ACTION_CERTIFICATION_LOCK:
                    promoted = reuse_global_proof(
                        candidate=candidate, candidates_path=candidate_path,
                        managed_path=managed_path, certification_store=queue,
                    )
                    if promoted is not None:
                        _reload_managed_action_catalog()
                        certified += 1
                        reused += 1
                        continue
            except (ActionCertificationError, CandidateCatalogError,
                    ManagedCatalogError, RuntimeError, OSError, ValueError):
                pass
            continue
        if state == "needs_write_review" and candidate.effect == "write":
            attempted += 1
            try:
                with _ACTION_CERTIFICATION_LOCK:
                    certify_schema_bound_write(
                        candidate_id=candidate.key,
                        candidates_path=candidate_path,
                        managed_path=managed_path,
                        provider_factory=lambda catalog: ComposioProvider.from_env(
                            catalog=catalog,
                        ),
                        certification_store=queue,
                    )
                    _reload_managed_action_catalog()
                    certified += 1
                    continue
            except (WriteCertificationError, ActionCertificationStoreError,
                    CandidateCatalogError, ManagedCatalogError,
                    RuntimeError, OSError, ValueError):
                try:
                    certify_generated_effect_readiness(
                        candidate_id=candidate.key,
                        candidates_path=candidate_path,
                        managed_path=managed_path,
                        certification_store=queue,
                    )
                    queue.enqueue(workspace, (candidate,))
                except (RuntimeError, OSError, ValueError):
                    pass
                continue
        if state == "blocked_destructive" and candidate.effect == "destructive":
            attempted += 1
            try:
                certify_generated_effect_readiness(
                    candidate_id=candidate.key,
                    candidates_path=candidate_path,
                    managed_path=managed_path,
                    certification_store=queue,
                )
                queue.enqueue(workspace, (candidate,))
            except (RuntimeError, OSError, ValueError):
                pass
            # A destructive sandbox proof is useful readiness evidence but
            # never an automatic production grant, so selection must not loop.
            break
        if (
            state in {"needs_read_fixture", "certification_failed"}
            and candidate.effect == "read"
        ):
            # Tenant credentials are irrelevant to catalog preparation. For a
            # strict read, pin the exact live provider schema now; account
            # ownership remains a separate activation gate.
            attempted += 1
            try:
                with _ACTION_CERTIFICATION_LOCK:
                    schema_result = certify_schema_bound_read(
                        candidate_id=candidate.key,
                        candidates_path=candidate_path,
                        managed_path=managed_path,
                        provider_factory=lambda catalog: ComposioProvider.from_env(
                            catalog=catalog,
                        ),
                        certification_store=queue,
                    )
                    queue.finish(
                        workspace, candidate.key, certified=True,
                        operation=str(schema_result["operation"]),
                        output_shape=str(schema_result["output_shape"]),
                    )
                    _reload_managed_action_catalog()
                    certified += 1
                    continue
            except (ActionCertificationError, ActionCertificationStoreError,
                    CandidateCatalogError, ManagedCatalogError,
                    RuntimeError, OSError, ValueError):
                continue
        if state not in {"needs_read_fixture", "certification_failed"}:
            continue
        attempted_current = False
        try:
            inputs = automatic_read_probe_inputs(
                candidate_id=candidate.key, candidates_path=candidate_path,
                resolved_values=resolved_by_app.get(str(candidate.app), {}),
            )
            if inputs is None:
                continue
            with _ACTION_CERTIFICATION_LOCK:
                fresh = _reload_managed_action_catalog()
                existing = next((
                    contract for contract in fresh.contracts("composio")
                    if contract.app == candidate.app
                    and contract.provider_action == candidate.action
                    and contract.provider_version == candidate.version
                ), None)
                if existing is not None:
                    queue.finish(
                        workspace, candidate.key, certified=True,
                        operation=existing.operation, output_shape="object",
                    )
                    certified += 1
                    continue
                operation = automatic_operation(
                    candidate_id=candidate.key, candidates_path=candidate_path,
                    managed=fresh,
                )
                attempted += 1
                attempted_current = True
                result = certify_read(
                    workspace_id=workspace, candidate_id=candidate.key,
                    operation=operation, inputs=inputs,
                    candidates_path=candidate_path, managed_path=managed_path,
                    provider_factory=lambda catalog: ComposioProvider.from_env(
                        catalog=catalog,
                    ),
                )
                queue.finish(
                    workspace, candidate.key, certified=True,
                    operation=operation, output_shape=str(result["output_shape"]),
                )
                _reload_managed_action_catalog()
                certified += 1
                # The candidates are ordered by the validated capability selector.
                # Promote the first semantically valid exact action, then restart
                # selection with the newly expanded authority instead of testing
                # lower-ranked alternatives needlessly.
                break
        except (ActionCertificationError, CandidateCatalogError,
                ManagedCatalogError, RuntimeError, OSError, ValueError):
            # A structural/provider rejection is metadata-only. The build may be
            # retried later, but no provider detail or customer value is exposed.
            if attempted_current:
                try:
                    queue.finish(
                        workspace, candidate.key, certified=False,
                        failure_category="automatic_read_rejected",
                    )
                except (LookupError, ActionCertificationStoreError):
                    pass
    pending = queue.list(workspace, candidate_ids={row.key for row in rows})
    return {
        "attempted": attempted, "certified": certified, "pending": pending,
        "reused": reused, "discovery": discovery,
    }


def _managed_runtime_providers() -> dict[str, Any]:
    providers: dict[str, Any] = {}
    if composio_public_status().get("ready") is True:
        providers["composio"] = _composio_provider()
    if oomol_public_status().get("ready") is True:
        providers["oomol"] = _oomol_provider()
    backend = ModalSandboxBackend()
    if backend.certified():
        global _POLYGLOT_PROVIDER
        if _POLYGLOT_PROVIDER is None:
            _POLYGLOT_PROVIDER = PolyglotExecutionProvider(PolyglotRuntime(backend))
        providers["isolated_code"] = _POLYGLOT_PROVIDER
    return providers


def _certified_polyglot_runtimes() -> dict[str, str]:
    """Expose exact languages only after the remote image certificate passes."""
    if "isolated_code" not in _managed_runtime_providers():
        return {}
    return {language.value: version for language, version in REVIEWED_RUNTIMES.items()}


def _benchmark_account_ref(provider: str, app: str) -> str:
    """Return an opaque, non-routable account reference for local benchmarks."""
    return f"benchmark:{provider}:{app}"


def _validate_managed_graph(
    workspace_id: str, automation: AutomationIR, *, synthetic_benchmark: bool = False,
) -> None:
    """Preflight exact contracts and tenant account ownership before activation."""
    temporal_policy = automation.metadata.get("temporal_policy")
    if temporal_policy is not None:
        validate_temporal_values({
            "steps": [{
                "inputs": step.inputs, "condition": step.condition,
                "foreach": step.foreach,
            } for step in automation.steps],
        }, temporal_policy)
    providers = _managed_runtime_providers()
    if automation.trigger.kind is TriggerKind.EVENT:
        trigger_config = automation.trigger.config
        try:
            trigger_contract = ManagedTriggerCatalog().require_operation(
                str(trigger_config.get("operation") or "")
            )
            if trigger_config.get("provider") != trigger_contract.provider:
                raise ManagedTriggerError("provider de déclencheur non certifié")
            if trigger_contract.provider == "composio" and "composio" not in providers:
                raise ManagedTriggerError("provider de déclencheur indisponible")
            trigger_contract.validate_config(trigger_config.get("config") or {})
        except ManagedTriggerError as exc:
            raise ManagedCatalogError("déclencheur non certifié") from exc
    for step in automation.steps:
        if step.kind.value == "control":
            if step.provider != "fluxo" or step.operation is None:
                raise ManagedCatalogError("primitive Fluxo invalide")
            try:
                validate_primitive(step.operation, step.inputs)
            except (TypeError, ValueError) as exc:
                raise ManagedCatalogError("primitive Fluxo non certifiée") from exc
            continue
        if step.provider not in providers:
            raise ManagedCatalogError("runtime non certifié")
        provider = providers[step.provider]
        if step.kind.value == "code":
            resolver = getattr(provider, "effect_for_code", None)
            if (step.effect is not Effect.READ or resolver is None
                    or resolver(step.runtime, step.runtime_version) != Effect.READ.value):
                raise ManagedCatalogError("runtime code non certifié")
            continue
        if step.component_key is None or step.component_version is None:
            raise ManagedCatalogError("contrat d'action absent")
        if provider.effect_for_action(step.component_key, step.component_version) != step.effect.value:
            raise ManagedCatalogError("effet non certifié")
        contract = _managed_action_catalog().require(
            step.provider, step.component_key, step.component_version,
        )
        if step.effect is Effect.DESTRUCTIVE:
            raise ManagedCatalogError("action destructive refusée")
        if step.effect is Effect.WRITE and (
            not step.idempotency_key
            or contract.write_delivery_semantics not in {"idempotent", "at_most_once"}
        ):
            raise ManagedCatalogError("write sans contrat de livraison certifié")
        if synthetic_benchmark:
            if step.account_ref != _benchmark_account_ref(step.provider, contract.app):
                raise ManagedCatalogError("compte benchmark invalide")
        elif step.account_ref not in {
            str(account.get("id")) for account in provider.list_accounts(workspace_id, contract.app)
            if account.get("healthy") is True
        }:
            raise ManagedCatalogError("compte client absent")


def _persist_managed_graph(
    workspace_id: str, name: str, automation: AutomationIR,
) -> dict[str, Any]:
    """Persist a graph and atomically bind its reviewed event trigger when needed."""
    created = _automation_store().create_graph(
        workspace_id, name, automation, activate=False,
    )
    if automation.trigger.kind is not TriggerKind.EVENT:
        return created
    registered = None
    try:
        trigger_config = automation.trigger.config
        if trigger_config.get("provider") == "fluxo":
            _automation_store().bind_public_webhook(
                workspace_id, str(created["id"]),
            )
            return created
        registered = _composio_provider().create_trigger(
            workspace_id, str(trigger_config["operation"]), trigger_config["config"],
        )
        _automation_store().bind_graph_trigger(
            workspace_id, str(created["id"]), trigger_id=str(registered["id"]),
            provider="composio", operation=str(registered["operation"]),
            trigger_slug=str(registered["slug"]),
        )
        return created
    except Exception:
        if registered is not None:
            try:
                _composio_provider().delete_trigger(
                    workspace_id, str(registered["id"]),
                )
            except Exception:  # noqa: BLE001 - cleanup remains best effort
                pass
        _automation_store().delete_draft_graph(workspace_id, str(created["id"]))
        raise


def _start_managed_runtime_worker() -> ManagedRuntimeWorker | None:
    """Start the generic worker only behind an explicit production gate."""
    global _MANAGED_RUNTIME_WORKER
    if str(os.environ.get("FLUXO_MANAGED_RUNTIME_WORKER") or "").lower() not in {"1", "true", "yes"}:
        return None
    if not _managed_runtime_providers() or len(_managed_action_catalog()) == 0:
        raise SystemExit("Worker managé refusé : provider et catalogue certifié requis.")
    worker = ManagedRuntimeWorker(
        _automation_store(), _managed_runtime_providers(),
        poll_seconds=float(os.environ.get("FLUXO_MANAGED_RUNTIME_POLL_SECONDS") or "2"),
        projection_sink=_mini_software_store().project_step_output,
    )
    worker.start()
    _MANAGED_RUNTIME_WORKER = worker
    return worker


def _start_managed_repair_worker() -> ManagedRepairWorker | None:
    """Start only the deterministic repair surface behind the managed worker gate."""
    global _MANAGED_REPAIR_WORKER
    if str(os.environ.get("FLUXO_MANAGED_RUNTIME_WORKER") or "").lower() not in {
        "1", "true", "yes",
    }:
        return None

    def validate(workspace_id: str, automation: AutomationIR) -> bool:
        _validate_managed_graph(workspace_id, automation)
        metered = {
            name: StoreMeteredProvider(_automation_store(), provider)
            for name, provider in _managed_runtime_providers().items()
        }
        result = ManagedGraphExecutor(
            metered, workspace_id=workspace_id,
            automation_id=automation.build_id, mode=ExecutionMode.SANDBOX,
        ).execute(automation)
        return result.status == "succeeded"

    worker = ManagedRepairWorker(
        _automation_store(), repair_missing_reference_dependency, validate,
        poll_seconds=float(os.environ.get("FLUXO_MANAGED_REPAIR_POLL_SECONDS") or "5"),
    )
    worker.start()
    _MANAGED_REPAIR_WORKER = worker
    return worker


def _managed_runtime_ready() -> bool:
    """Public-safe readiness for durable managed execution."""
    return (
        str(os.environ.get("FLUXO_MANAGED_RUNTIME_WORKER") or "").lower() in {"1", "true", "yes"}
        and len(_managed_action_catalog()) > 0
        and bool(_managed_runtime_providers())
    )


def _runtime_public_status(workspace_id: str) -> dict[str, Any]:
    """Expose capability booleans only; provider identities and secrets stay private."""
    direct_build = bool(_managed_runtime_providers()) and len(_managed_action_catalog()) > 0
    legacy = managed_n8n_public_status(workspace_id)
    discovery = _action_candidate_catalog_status()
    try:
        global_proofs = _action_certification_store().global_proof_count()
    except ActionCertificationStoreError:
        global_proofs = 0
    return {
        "ok": True,
        "direct_build_enabled": direct_build,
        "direct_activation_enabled": _managed_runtime_ready(),
        "candidate_catalog_ready": discovery["ready"],
        "candidate_actions_count": discovery["candidate_count"],
        "global_certification_proofs": global_proofs,
        "diagnostic_code": discovery["diagnostic_code"],
        "legacy_enabled": legacy.get("enabled") is True,
        "runtime_commit": _RUNTIME_SOURCE_IDENTITY["commit"],
        "runtime_source_bundle_sha256": _RUNTIME_SOURCE_IDENTITY[
            "source_bundle_sha256"
        ],
        "runtime_source_file_count": _RUNTIME_SOURCE_IDENTITY["source_file_count"],
        "benchmark_telemetry_schema_version": _RUNTIME_SOURCE_IDENTITY[
            "benchmark_telemetry_schema_version"
        ],
        "benchmark_telemetry_fields": _RUNTIME_SOURCE_IDENTITY[
            "benchmark_telemetry_fields"
        ],
    }


def _managed_graph_public_definition(
    workspace_id: str, graph_id: str,
) -> dict[str, Any]:
    """Return a tenant-owned graph summary without secrets or business inputs.

    Older browser saves only kept the durable graph ID.  This projection lets
    the UI reconstruct their visible steps from the encrypted server copy while
    keeping account references, provider tool names, versions and inputs on the
    server side.
    """
    store = _automation_store()
    automation = store.graph_automation(workspace_id, graph_id)
    metadata = next(
        (
            row for row in store.list_graphs(workspace_id)
            if str(row.get("id") or "") == str(graph_id)
        ),
        None,
    )
    if metadata is None:
        raise LookupError("automatisation introuvable")
    catalog = _managed_action_catalog()
    steps: list[dict[str, Any]] = []
    for step in automation.steps:
        kind = step.kind.value
        if step.kind is StepKind.INTEGRATION_ACTION:
            contract = catalog.require(
                step.provider, str(step.component_key or ""),
                str(step.component_version or ""),
            )
            operation, app = contract.operation, contract.app
        elif step.kind is StepKind.CONTROL:
            operation, app = str(step.operation or "fluxo.control"), "fluxo"
        elif step.kind is StepKind.CODE:
            operation, app = "compute.transform", "compute"
        else:
            operation, app = "browser.action", "browser"
        steps.append({
            "step_id": step.step_id,
            "operation": operation,
            "app": app,
            "kind": kind,
            "effect": step.effect.value,
            "depends_on": list(step.depends_on),
        })
    return {
        "id": str(metadata["id"]),
        "name": str(metadata["name"]),
        "state": str(metadata["state"]),
        "trigger": {
            "kind": str(metadata["trigger_kind"]),
            "interval_seconds": metadata.get("interval_seconds"),
        },
        "steps": steps,
    }


def _activate_managed_job(workspace_id: str, job_id: str, name: str = "") -> dict[str, Any]:
    """Publish one certified build into Fluxo exactly once, then activate it.

    The browser never supplies the IR.  A retry after a lost HTTP response reuses
    the graph ID stored on the server job instead of creating a duplicate.
    """
    workspace = str(workspace_id or "")
    identifier = str(job_id or "")
    with _MANAGED_DEPLOY_LOCK:
        job = _workspace_job(identifier, workspace)
        if job is None:
            raise LookupError("construction introuvable")
        if job.get("runtime_kind") != "managed" or job.get("deliverable") is not True:
            raise ManagedCatalogError("construction managée non livrable")
        if not _managed_runtime_ready():
            raise ManagedCatalogError("runtime managé non activé")
        graph_id = str(job.get("managed_graph_id") or "")
        if not graph_id and isinstance(job.get("managed_automation"), dict):
            graph_id = str(job["managed_automation"].get("id") or "")
            if graph_id:
                job["managed_graph_id"] = graph_id
        store = _automation_store()
        if graph_id:
            owned = next((row for row in store.list_graphs(workspace)
                          if str(row.get("id") or "") == graph_id), None)
            if owned is None:
                raise LookupError("automatisation introuvable")
        else:
            automation = AutomationIR.from_dict(job.get("managed_automation") or {})
            _validate_managed_graph(workspace, automation)
            created = _persist_managed_graph(
                workspace, str(name or job.get("name") or "Automatisation Fluxo")[:160],
                automation,
            )
            graph_id = str(created["id"])
            # Store before activation: a failed activation remains a safe draft and
            # a retry resumes it rather than duplicating provider triggers.
            job["managed_graph_id"] = graph_id
        automation = store.graph_automation(workspace, graph_id)
        if automation.trigger.kind is TriggerKind.EVENT \
                and len(str(os.environ.get("COMPOSIO_WEBHOOK_SECRET") or "")) < 16:
            raise ManagedCatalogError("réception des événements non configurée")
        return store.set_graph_state(workspace, graph_id, "active")


def _prepare_managed_plan(provider_id: str, payload: dict[str, Any], build_id: str, *,
                          request_text: str = ""):
    """Validate a model plan fully before accounts or provider data are touched."""
    validate_temporal_values(payload, build_temporal_policy(request_text))
    catalog = _managed_action_catalog()
    if detects_called_contacts_vertical(request_text):
        return build_called_contacts_plan(
            payload, catalog, provider_id, build_id=build_id,
            request_text=request_text,
            python_runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        )
    if detects_email_journal_vertical(request_text):
        return build_email_journal_plan(
            payload, catalog, provider_id, build_id=build_id,
            request_text=request_text,
            python_runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        )
    if _complete_common_vertical_operations(request_text, provider_id):
        return build_common_vertical_plan(
            request_text, catalog, provider_id, build_id=build_id,
            python_runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        )
    return parse_logical_plan(
        payload, catalog, provider_id, build_id=build_id,
        polyglot_runtimes=_certified_polyglot_runtimes(),
    )


_SIMPLE_READ_REQUEST = re.compile(
    r"(?i)\b(?:lis|lire|liste|lister|affiche|afficher|montre|montrer|"
    r"cherche|chercher|recherche|rechercher|consulte|consulter|trouve|trouver)\b"
)
_EXTERNAL_EFFECT_REQUEST = re.compile(
    r"(?i)\b(?:envoie|envoyer|publie|publier|poste|poster|crée|creer|créer|"
    r"ajoute|ajouter|met(?:s)?\s+à\s+jour|supprime|supprimer|modifie|modifier|"
    r"brouillon|draft|alerte|notifie|notifier)\b"
)


def _deterministic_certified_read_plan(
    provider_id: str, operations: list[str] | tuple[str, ...], build_id: str, *,
    request_text: str,
) -> tuple[dict[str, Any], Any] | None:
    """Assemble a narrow one-step read when no reasoning is still required.

    A successfully certified operation already has an exact provider version,
    schema and semantic probe.  Requiring another model response just to turn a
    request such as ``Liste mes issues Linear`` into one scheduled read made
    that reliable path unnecessarily fragile.  This fallback is intentionally
    *not* a general workflow generator: it accepts one no-argument read only,
    only when the request itself is plainly read-only and names no other app.
    Multi-step workflows, transformations and every external effect still go
    through the strict planner and its repair loop.
    """
    unique = tuple(dict.fromkeys(str(item) for item in operations if str(item)))
    if len(unique) != 1:
        return None
    contract = _managed_action_catalog().require_operation(provider_id, unique[0])
    if (contract.effect != Effect.READ or contract.required_inputs
            or contract.required_any_of):
        return None
    text = str(request_text or "")
    if not _SIMPLE_READ_REQUEST.search(text) or _EXTERNAL_EFFECT_REQUEST.search(text):
        return None
    requested_apps, _unsupported = _managed_request_apps(text)
    if requested_apps and requested_apps != {contract.app}:
        return None
    payload = {
        "applicable": True,
        "name": f"Lecture {contract.app}",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [{
            "step_id": "read", "operation": contract.operation,
            "inputs": {}, "depends_on": [],
        }],
        "mini_software": None,
    }
    return payload, _prepare_managed_plan(
        provider_id, payload, build_id, request_text=text,
    )


_SHEET_QUOTED_LABEL = re.compile(
    r"(?i)google\s+sheet(?:s)?\s*[«\"']\s*([^»\"']{1,80})[»\"']"
)


def _deterministic_synthetic_webhook_lead_plan(
    provider_id: str, operations: list[str] | tuple[str, ...], build_id: str, *,
    request_text: str,
) -> tuple[dict[str, Any], Any] | None:
    """Assemble the certified webhook -> Sheets -> Gmail benchmark family.

    It is intentionally restricted to the local synthetic benchmark because a
    real build must resolve the customer's spreadsheet ID from their connected
    Drive account.  No external identifier is invented for activation.
    """
    text = str(request_text or "")
    required = {"google_sheets.append_values", "gmail.send_email"}
    if (not _PUBLIC_WEBHOOK_REQUEST.search(text)
            or not required <= set(operations)
            or "google" not in text.lower()
            or "gmail" not in text.lower()):
        return None
    label_match = _SHEET_QUOTED_LABEL.search(text)
    sheet_label = label_match.group(1).strip() if label_match else "Leads"
    recipient_match = re.search(
        r"(?i)([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})", text,
    )
    recipient = recipient_match.group(1) if recipient_match else "test@example.invalid"
    payload = {
        "applicable": True,
        "name": "Nouveau lead : Google Sheets et bienvenue Gmail",
        "trigger": {
            "kind": "event",
            "config": {
                "provider": "fluxo", "operation": "fluxo.public_webhook",
                "config": {},
            },
        },
        "steps": [
            {
                "step_id": "append_lead",
                "operation": "google_sheets.append_values",
                "inputs": {
                    "spreadsheetId": "benchmark-resource:spreadsheet",
                    "range": f"'{sheet_label}'!A:C",
                    "valueInputOption": "USER_ENTERED",
                    "values": [[
                        {"$ref": {"step": "$trigger", "path": ["name"]}},
                        {"$ref": {"step": "$trigger", "path": ["email"]}},
                        {"$ref": {"step": "$trigger", "path": ["message"]}},
                    ]],
                },
                "depends_on": [],
                "idempotency_key": "public-webhook-lead-append-v1",
            },
            {
                "step_id": "send_welcome",
                "operation": "gmail.send_email",
                "inputs": {
                    "recipient_email": recipient,
                    "subject": "Bienvenue — nous avons bien reçu votre message",
                    "body": "Bienvenue, merci pour votre message. Nous revenons vers vous rapidement.",
                },
                "depends_on": ["append_lead"],
                "idempotency_key": "public-webhook-lead-welcome-v1",
            },
        ],
        "mini_software": None,
    }
    return payload, _prepare_managed_plan(
        provider_id, payload, build_id, request_text=text,
    )


def _deterministic_synthetic_capability_plan(
    provider_id: str, operations: list[str] | tuple[str, ...], build_id: str, *,
    request_text: str,
) -> tuple[dict[str, Any], Any] | None:
    """Compile selected contracts when model binding stays inconclusive.

    This is local synthetic-benchmark evidence only. Placeholder values never
    become a customer draft or production authority.
    """
    unique = tuple(dict.fromkeys(str(value) for value in operations if str(value)))
    if not unique or len(unique) > 20:
        return None
    catalog = _managed_action_catalog()
    contracts = [catalog.require_operation(provider_id, value) for value in unique]
    contracts.sort(key=lambda row: (
        {Effect.READ: 0, Effect.WRITE: 1, Effect.DESTRUCTIVE: 2}[row.effect],
        unique.index(row.operation),
    ))
    if any(row.effect is Effect.DESTRUCTIVE for row in contracts):
        return None

    def synthetic_value(field: str) -> Any:
        normalized = str(field).lower()
        if "email" in normalized or normalized in {"to", "recipient"}:
            return "test@example.invalid"
        if normalized.endswith("id") or normalized.endswith("_id"):
            return f"benchmark-resource:{normalized}"
        if normalized in {"limit", "count", "max_results", "page_size"}:
            return 1
        if normalized in {"enabled", "active"}:
            return True
        return "benchmark"

    steps = []
    previous = None
    for index, contract in enumerate(contracts, start=1):
        required = set(contract.required_inputs)
        for group in contract.required_any_of[:1]:
            required.update(group)
        step = {
            "step_id": f"step_{index}", "operation": contract.operation,
            "inputs": {field: synthetic_value(field) for field in sorted(required)},
            "depends_on": [previous] if previous else [],
        }
        if contract.effect is Effect.WRITE:
            step["idempotency_key"] = f"synthetic-{build_id}-{index}"
        steps.append(step)
        previous = step["step_id"]
    payload = {
        "applicable": True, "name": "Benchmark synthétique des capacités",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": steps, "mini_software": None,
    }
    return payload, _prepare_managed_plan(
        provider_id, payload, build_id, request_text=request_text,
    )


def _synthetic_path_set(root: dict[str, Any], path: list[Any], value: Any) -> None:
    """Materialize one typed output path used by the compiled benchmark graph."""
    if not path:
        return
    current: Any = root
    for index, part in enumerate(path):
        last = index == len(path) - 1
        next_part = None if last else path[index + 1]
        if isinstance(part, str):
            if not isinstance(current, dict):
                return
            if last:
                current[part] = copy.deepcopy(value)
                return
            wanted: Any = [] if isinstance(next_part, int) else {}
            if part not in current or not isinstance(current[part], type(wanted)):
                current[part] = wanted
            current = current[part]
        elif isinstance(part, int) and not isinstance(part, bool) and part >= 0:
            if not isinstance(current, list):
                return
            while len(current) <= part:
                current.append(None)
            if last:
                current[part] = copy.deepcopy(value)
                return
            wanted = [] if isinstance(next_part, int) else {}
            if not isinstance(current[part], type(wanted)):
                current[part] = wanted
            current = current[part]
        else:
            return


def _synthetic_benchmark_outputs(automation: AutomationIR) -> dict[str, Any]:
    """Build deterministic, value-free READ fixtures from the graph's typed refs.

    This proves compilation and dataflow without claiming that a customer account
    or provider sandbox was exercised.  Values are intentionally synthetic and
    exist only for the in-memory benchmark run.
    """
    readable = {
        step.step_id for step in automation.steps
        if step.effect is Effect.READ and step.kind in {
            StepKind.INTEGRATION_ACTION, StepKind.CODE,
        }
    }
    outputs: dict[str, Any] = {
        step_id: {
            "items": [{"id": "benchmark-item", "value": "benchmark"}],
            "results": [{"id": "benchmark-item", "value": "benchmark"}],
            "data": [{"id": "benchmark-item", "value": "benchmark"}],
            "rows": [{"id": "benchmark-item", "value": "benchmark"}],
            "total": 1,
        }
        for step_id in readable
    }

    def add_refs(value: Any, leaf: Any = "benchmark") -> None:
        if isinstance(value, dict):
            if set(value) == {"$ref"} and isinstance(value["$ref"], dict):
                reference = value["$ref"]
                source = str(reference.get("step") or "")
                path = list(reference.get("path") or [])
                if source in outputs:
                    _synthetic_path_set(outputs[source], path, leaf)
                return
            for child in value.values():
                add_refs(child, leaf)
        elif isinstance(value, (list, tuple)):
            for child in value:
                add_refs(child, leaf)

    for step in automation.steps:
        add_refs(dict(step.inputs))
        if step.condition is not None:
            condition = dict(step.condition)
            operator = condition.get("op")
            right = condition.get("right")
            condition_value: Any = 1 if operator == "gt" else (
                [right] if operator == "contains" else right
                if operator == "eq" else "benchmark"
            )
            add_refs(condition.get("left"), condition_value)
            add_refs(condition.get("right"))
        if step.foreach is not None:
            # A single item exercises the loop body while respecting max_items.
            add_refs(dict(step.foreach).get("items"), [
                {"id": "benchmark-item", "value": "benchmark"},
            ])
    return outputs


def _synthetic_benchmark_trigger_payload(automation: AutomationIR) -> dict[str, Any]:
    """Create a value-free event fixture covering every typed trigger path."""
    payload: dict[str, Any] = {
        "id": "benchmark-event", "name": "Camille Test",
        "email": "test@example.invalid", "message": "Message de benchmark",
    }

    def add_refs(value: Any) -> None:
        if isinstance(value, dict):
            if set(value) == {"$ref"} and isinstance(value["$ref"], dict):
                reference = value["$ref"]
                if str(reference.get("step") or "") == "$trigger":
                    _synthetic_path_set(
                        payload, list(reference.get("path") or []), "benchmark",
                    )
                return
            for child in value.values():
                add_refs(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                add_refs(child)

    for step in automation.steps:
        add_refs(dict(step.inputs))
        if step.condition is not None:
            add_refs(dict(step.condition))
        if step.foreach is not None:
            add_refs(dict(step.foreach))
    return payload


def _compile_and_sandbox_managed_plan(
    workspace_id: str, provider_id: str, payload: dict[str, Any], build_id: str,
    *, required_apps: set[str] | None = None, request_text: str = "",
    prepared=None, persist: bool = True, synthetic_benchmark: bool = False,
) -> dict[str, Any] | None:
    """Compile one untrusted logical plan with server-owned accounts and sandbox it."""
    catalog = _managed_action_catalog()
    planned = prepared if prepared is not None else _prepare_managed_plan(
        provider_id, payload, build_id, request_text=request_text,
    )
    if planned is None:
        return None
    planned_apps = {
        catalog.require_operation(provider_id, step.operation).app
        for step in planned.logical.steps
        if step.kind.value == "integration_action"
    }
    if required_apps and not set(required_apps) <= planned_apps:
        raise ManagedPlannerError("le plan a omis une application demandée")
    providers = _managed_runtime_providers()
    provider = providers.get(provider_id)
    if provider is None:
        raise ManagedPlannerError("runtime managé indisponible")
    contexts: dict[str, ManagedCompileContext] = {}
    required_operations = {
        step.operation for step in planned.logical.steps
        if step.kind.value == "integration_action"
    }
    for candidate_id, candidate_provider in providers.items():
        apps = {
            contract.app for contract in catalog.contracts(candidate_id)
            if contract.operation in required_operations
        }
        accounts_by_app: dict[str, str] = {}
        for app in apps:
            if synthetic_benchmark:
                accounts_by_app[app] = _benchmark_account_ref(candidate_id, app)
            else:
                healthy = [
                    account for account in candidate_provider.list_accounts(workspace_id, app)
                    if account.get("healthy") is True
                ]
                if len(healthy) == 1:
                    accounts_by_app[app] = str(healthy[0].get("id") or "")
        contexts[candidate_id] = ManagedCompileContext(candidate_id, accounts_by_app)
    compiler = ManagedMultiProviderCompiler(catalog, contexts)
    automation = compiler.compile(
        planned.logical, trigger=planned.trigger,
        metadata={
            "planner": "managed-v2", "provider": "per-step",
            "temporal_policy": build_temporal_policy(request_text),
            "recipe": ("called_contacts_hubspot_sheets_gmail.v1"
                       if detects_called_contacts_vertical(request_text)
                       else "gmail_journal_sheets.v1"
                       if detects_email_journal_vertical(request_text) else "generic"),
        },
    )
    _validate_managed_graph(
        workspace_id, automation, synthetic_benchmark=synthetic_benchmark,
    )
    benchmark_outputs = (
        _synthetic_benchmark_outputs(automation) if synthetic_benchmark else None
    )
    sandbox = ManagedGraphExecutor(
        _managed_runtime_providers(), workspace_id=workspace_id,
        automation_id=build_id, mode=ExecutionMode.SANDBOX,
        sandbox_read_outputs=benchmark_outputs,
    ).execute(
        automation,
        trigger_payload=(
            _synthetic_benchmark_trigger_payload(automation)
            if synthetic_benchmark and automation.trigger.kind is TriggerKind.EVENT
            else None
        ),
    )
    if sandbox.status != "succeeded":
        raise ManagedPlannerError("test à blanc managé non concluant")
    operations = [step.operation for step in planned.logical.steps]
    if synthetic_benchmark:
        return {
            "automation": {
                "id": f"benchmark-{build_id}", "name": planned.name,
                "state": "benchmark_only",
            },
            "sandbox": sandbox.to_dict(),
            "provider": "multi-runtime",
            "operations": operations,
            "activation_ready": False,
            "synthetic_benchmark": True,
        }
    if not persist:
        return {
            "sandbox": sandbox.to_dict(),
            "provider": "multi-runtime",
            "operations": operations,
            "activation_ready": False,
        }
    created = _persist_managed_graph(workspace_id, planned.name, automation)
    mini_app = None
    mini_spec = (
        called_contacts_mini_software_spec(request_text)
        or email_journal_mini_software_spec(request_text)
        or common_vertical_mini_software_spec(request_text)
    )
    planned_mini_spec = getattr(planned, "mini_software", None)
    if mini_spec is not None or planned_mini_spec is not None:
        try:
            if planned_mini_spec is not None and mini_spec is None:
                compiled_app = compile_projected_mini_software(
                    planned_mini_spec, automation,
                )
            else:
                compiled_app = compile_mini_software(
                    MiniSoftwareSpec.from_dict(mini_spec), automation,
                )
            mini_app = _mini_software_store().publish(
                workspace_id, str(created["id"]), compiled_app,
            )
        except Exception:
            # Compensate the graph insert so a dashboard storage incident cannot
            # leave a deliverable-looking orphan behind.
            _automation_store().delete_draft_graph(
                workspace_id, str(created["id"]),
            )
            raise
    response = {
        "automation": created,
        "sandbox": sandbox.to_dict(),
        "provider": "multi-runtime",
        "operations": operations,
        "activation_ready": _managed_runtime_ready(),
    }
    if mini_app is not None:
        response["mini_software"] = mini_app
    return response


def _canonical_managed_app(app: str) -> str:
    """Normalize provider discovery slugs at every diagnostic boundary."""
    return {
        "googlesheets": "google_sheets",
        "google_drive": "googledrive",
    }.get(str(app), str(app))


def _managed_request_apps(text: str) -> tuple[set[str], set[str]]:
    """Return explicitly named apps from the live catalogs, never a hand list.

    Discovery can recognize any of the provider applications, while the reviewed
    action catalog remains the sole execution authority. ``unsupported`` is kept
    in the return contract for older callers; a catalog-known but uncertified app
    is a certification candidate, not an unsupported service.
    """
    managed_apps = {
        contract.app for contract in _managed_action_catalog().contracts()
    }
    try:
        discovery = _action_candidate_catalog()
    except CandidateCatalogError:
        # A discovery outage must not erase applications which are already in
        # the reviewed execution authority. The empty candidate index grants
        # nothing; it only reuses the generic app-name matcher with managed apps.
        discovery = CandidateActionCatalog(())
    discovered = discovery.requested_apps(str(text), extra_apps=managed_apps)
    # Some historical discovery snapshots used the native Composio spelling
    # ``googlesheets`` while the managed contracts, accounts and recipes use
    # Fluxo's canonical ``google_sheets``.  Normalize at the one discovery
    # boundary so one customer request cannot be split into two fake apps.
    return {_canonical_managed_app(app) for app in discovered}, set()


def _complete_common_vertical_operations(
    text: str, provider_id: str,
) -> tuple[str, ...] | None:
    """Select a narrow recipe only when it covers every requested application."""
    operations = common_vertical_required_operations(text)
    if not operations:
        return None
    catalog = _managed_action_catalog()
    operation_apps = {
        catalog.require_operation(provider_id, operation).app
        for operation in operations
    }
    requested_apps, _unsupported = _managed_request_apps(text)
    if requested_apps and not requested_apps <= operation_apps:
        return None
    return operations


def _complete_managed_capability_selection(
    text: str, provider_id: str, selection: dict[str, Any],
) -> dict[str, Any]:
    """Add deterministic companion operations and platform-owned guarantees.

    The model identifies business capabilities, but it must not report the
    durable worker (leases, restart recovery and write idempotency) as a missing
    external action.  Likewise, human resource labels require reviewed discovery
    reads before writes.  All additions remain exact catalog operations.
    """
    value = str(text or "").lower()
    requested_apps, _unsupported = _managed_request_apps(text)
    operations = list(selection.get("certified_operations") or ())

    def add(operation: str) -> None:
        _managed_action_catalog().require_operation(provider_id, operation)
        if operation not in operations:
            operations.append(operation)

    if "google_sheets" in requested_apps and any(marker in value for marker in (
        "met à jour", "mets à jour", "mettre à jour",
        "met a jour", "mets a jour", "mettre a jour",
        "ajoute ou", "upsert", "sans doublon",
    )):
        add("google_sheets.get_values")
        add("google_sheets.upsert_rows")
    elif "google_sheets" in requested_apps and any(marker in value for marker in (
        "ajoute une ligne", "ajouter une ligne", "ajoute la ligne",
        "ajouter la ligne", "nouvelle ligne", "append row", "append une ligne",
    )):
        add("google_sheets.append_values")
    if "slack" in requested_apps and any(marker in value for marker in (
        "publie", "publier", "envoie", "envoyer", "bilan", "résumé", "resume",
    )):
        add("slack.find_channels")
        add("slack.send_message")
    if "notion" in requested_apps and any(marker in value for marker in (
        "crée", "cree", "créer", "creer", "ajoute", "ajouter", "entrée", "entree",
    )):
        add("notion.search_pages")
        add("notion.create_page")
    if "gmail" in requested_apps and any(marker in value for marker in (
        "brouillon", "draft",
    )):
        add("gmail.get_profile")
        add("gmail.fetch_emails")
        add("gmail.create_draft")
    elif "gmail" in requested_apps and any(marker in value for marker in (
        "envoie un email", "envoyer un email", "envoie un e-mail",
        "envoyer un e-mail", "email de bienvenue", "e-mail de bienvenue",
        "send email", "send an email",
    )):
        add("gmail.send_email")

    platform_markers = (
        "reprise", "reprend", "interruption", "redémarrage", "redemarrage",
        "progression", "persist", "checkpoint", "idempot", "webhook",
    )
    missing = []
    for item in selection.get("missing_capabilities") or ():
        missing_value = str(item)
        normalized_missing = missing_value.lower()
        if any(marker in normalized_missing for marker in platform_markers):
            continue
        if "doublon" in normalized_missing and (
            "compute.transform" in (selection.get("internal_capabilities") or ())
            or "google_sheets.upsert_rows" in operations
        ):
            continue
        if "google_sheets.upsert_rows" in operations and any(
            marker in normalized_missing
            for marker in ("google sheet", "sheets", "feuille", "classeur")
        ):
            continue
        if "google_sheets.append_values" in operations and any(
            marker in normalized_missing
            for marker in ("google sheet", "sheets", "feuille", "ligne")
        ):
            continue
        if any(marker in normalized_missing for marker in (
            "google sheet", "sheets", "feuille", "ligne", "dashboard ats",
            "journalisation",
        )) and any(marker in normalized_missing for marker in (
            "ajout", "ajouter", "écriture", "ecriture", "mise à jour",
            "mettre à jour", "journal", "reporting", "dashboard",
        )):
            operation = (
                "google_sheets.upsert_rows"
                if any(marker in normalized_missing for marker in (
                    "mise à jour", "mettre à jour", "dashboard", "sans doublon",
                )) else "google_sheets.append_values"
            )
            try:
                add(operation)
                continue
            except ManagedCatalogError:
                pass
        if "email" in normalized_missing and any(marker in normalized_missing for marker in (
            "envoy", "rapport", "planifier", "confirmation",
        )):
            try:
                add("gmail.send_email")
                continue
            except ManagedCatalogError:
                pass
        missing.append(missing_value)
    completed = dict(selection)
    completed["certified_operations"] = operations
    completed["missing_capabilities"] = missing
    candidates = list(selection.get("candidate_actions") or ())
    unresolved_missing = []
    recoverable_markers = (
        "pièce jointe", "piece jointe", "pdf", "embedding", "vector",
        "zendesk", "quickbooks", "rendez-vous", "appointment",
        "base de connaissance",
    )
    for missing_value in missing:
        normalized_missing = missing_value.lower()
        if any(marker in normalized_missing for marker in (
            "déclencheur", "declencheur", "connexion", "n8n", "typebot", "dripify",
        )) or not any(marker in normalized_missing for marker in recoverable_markers):
            unresolved_missing.append(missing_value)
            continue
        try:
            recovery_shortlist = _action_candidate_catalog().shortlist(
                missing_value, limit=30,
            )
            recovery = tuple(
                row for row in recovery_shortlist
                if row.synthetic_sandbox_eligible
                and all(
                    contract.provider_action.upper() != row.action.upper()
                    or contract.provider_version != row.version
                    for contract in _managed_action_catalog().contracts(row.provider)
                )
            )[:2]
        except (CandidateCatalogError, ManagedCatalogError):
            recovery = ()
        if not recovery:
            unresolved_missing.append(missing_value)
            continue
        known_candidate_ids = {row.key for row in candidates}
        for row in recovery:
            if row.key not in known_candidate_ids:
                candidates.append(row)
                known_candidate_ids.add(row.key)
    missing = unresolved_missing
    completed["missing_capabilities"] = missing

    def semantic_tokens(value: str, *, app: str = "") -> set[str]:
        stop = {
            "get", "list", "search", "find", "fetch", "read", "retrieve",
            "all", "multiple", "authenticated", "user", "tool", "action",
            "composio", "google", "api",
        }
        app_tokens = set(re.findall(r"[a-z0-9]+", str(app).lower()))
        result: set[str] = set()
        for token in re.findall(r"[a-z0-9]+", str(value).lower()):
            singular = token[:-1] if token.endswith("s") and len(token) > 4 else token
            if singular not in stop and singular not in app_tokens and len(singular) >= 4:
                result.add(singular)
        return result

    # A model may select a provider-specific read even though an exact reviewed
    # operation already covers the same business object in the application named
    # by the customer (for example HubSpot emails when the request explicitly says
    # Gmail).  Such a redundant candidate used to pause the whole build.  Keep it
    # only when the request explicitly associates that object with its own app.
    certified_semantics_by_app: dict[str, set[str]] = {}
    certified_effects_by_app: dict[str, set[str]] = {}
    for operation in operations:
        contract = _managed_action_catalog().require_operation(provider_id, operation)
        certified_semantics_by_app.setdefault(contract.app, set()).update(
            semantic_tokens(operation, app=contract.app)
        )
        certified_effects_by_app.setdefault(contract.app, set()).add(
            contract.effect.value
        )
    normalized_request = re.sub(r"[^a-z0-9]+", " ", value)

    def explicitly_associates(app: str, token: str) -> bool:
        app_pattern = r"\s+".join(
            re.escape(part) for part in re.findall(r"[a-z0-9]+", app)
        )
        if not app_pattern:
            return False
        return re.search(
            rf"(?:\b{app_pattern}\b.{{0,16}}\b{re.escape(token)}s?\b|"
            rf"\b{re.escape(token)}s?\b.{{0,16}}\b{app_pattern}\b)",
            normalized_request,
        ) is not None

    filtered_candidates = []
    for candidate in candidates:
        effect = str(getattr(candidate, "effect", "")).lower()
        app = _canonical_managed_app(
            str(getattr(candidate, "app", "")).lower()
        )
        meaning = semantic_tokens(
            f"{getattr(candidate, 'action', '')} {getattr(candidate, 'name', '')}",
            app=app,
        )
        reassigned = any(
            token in certified_meaning
            and explicitly_associates(certified_app, token)
            and not explicitly_associates(app, token)
            for certified_app, certified_meaning in certified_semantics_by_app.items()
            for token in meaning
        )
        same_app_covered = (
            effect in certified_effects_by_app.get(app, set())
            and bool(meaning & certified_semantics_by_app.get(app, set()))
        )
        if same_app_covered or (effect == "read" and reassigned):
            continue
        filtered_candidates.append(candidate)
    candidates = filtered_candidates
    sheet_writes = {
        "google_sheets.append_values", "google_sheets.insert_row",
        "google_sheets.update_values", "google_sheets.upsert_rows",
    }
    if sheet_writes & set(operations):
        if any(
            row.operation == "google_drive.find_files"
            for row in _managed_action_catalog().contracts(provider_id)
        ):
            add("google_drive.find_files")
        # The reviewed upsert contract already performs the existing-row lookup
        # or Drive's reviewed picker resolves the spreadsheet. Candidate Sheets
        # search actions are redundant and would otherwise pause a build whose
        # external actions are already globally proven.
        candidates = [
            candidate for candidate in candidates
            if (
                canonical_from_provider(
                    provider_id, str(getattr(candidate, "app", "")),
                ) != "google_sheets"
                and re.sub(
                    r"[^a-z0-9]+", "",
                    str(getattr(candidate, "app", "")).lower(),
                ) != "googlesheets"
            )
        ]
    completed["certified_operations"] = operations
    completed["candidate_actions"] = tuple(candidates)
    completed["covered"] = bool(
        selection.get("covered") is True or not missing
    )
    return completed


def _managed_intake_apps(
    request_text: str, ask: str, profile: str, provider_id: str, *, on_usage=None,
) -> tuple[set[str], tuple[Any, ...], dict[str, Any]]:
    """Resolve required applications before asking detailed client questions.

    Explicitly named applications are preserved. The same closed capability
    selector as the executable planner may add implicit applications (for
    example an email provider) but can never invent an action outside its bounded
    shortlist and reviewed catalog.
    """
    explicit, _unsupported = _managed_request_apps(request_text)
    try:
        candidates = _action_candidate_catalog().shortlist(ask, profile)
    except CandidateCatalogError:
        candidates = ()
    certified_runtimes = _certified_polyglot_runtimes()
    pure_compute = detects_pure_compute_request(
        ask, profile, external_apps_present=bool(explicit),
    )
    capabilities = {
        "covered": not explicit, "certified_operations": [],
        "candidate_actions": (), "internal_capabilities": [],
        "missing_capabilities": [],
    }
    if explicit or candidates or (certified_runtimes and pure_compute):
        capabilities = _select_managed_capabilities(
            request_text, ask, profile, provider_id, candidates,
            certified_runtimes, pure_compute, on_usage=on_usage,
        )
    apps = set(explicit)
    catalog = _managed_action_catalog()
    for operation in capabilities.get("certified_operations") or ():
        apps.add(catalog.require_operation(provider_id, str(operation)).app)
    for candidate in capabilities.get("candidate_actions") or ():
        apps.add(str(candidate.app))
    # Google Sheets cannot enumerate spreadsheet roots itself. When Drive's
    # reviewed picker is available, use it as the resource discovery companion.
    if "google_sheets" in apps and any(
        row.operation == "google_drive.find_files"
        for row in catalog.contracts(provider_id)
    ):
        apps.add("googledrive")
    return apps, tuple(candidates), capabilities


def _managed_connection_snapshot(
    workspace_id: str, provider_id: str, required_apps: set[str],
) -> list[dict[str, Any]]:
    """Return connection readiness without account IDs or provider secrets."""
    provider = _managed_auth_provider(provider_id)
    accounts = [
        normalized for row in provider.list_accounts(workspace_id)
        if (normalized := public_account(provider_id, row)) is not None
    ]
    result: list[dict[str, Any]] = []
    for app in sorted(required_apps):
        expected_app = canonical_from_provider(provider_id, app) or app
        healthy = [
            row for row in accounts
            if str(row.get("app") or "") == expected_app and row.get("healthy") is True
        ]
        auth_mode = "oauth"
        label = app.replace("_", " ").title()
        try:
            public = provider.get_app(app)
            auth_mode = str(public.get("auth_mode") or "oauth")
            label = str(public.get("label") or label)[:160]
        except Exception:  # noqa: BLE001 - connection status remains usable offline
            pass
        result.append({
            "app": app, "label": label, "provider": provider_id,
            "connected": len(healthy) == 1,
            "ambiguous": len(healthy) > 1,
            "auth_mode": auth_mode,
        })
    return result


def _managed_discover_resources(
    workspace_id: str, provider_id: str, connections: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Run reviewed read-only pickers and expose label-only resource metadata."""
    provider = _managed_runtime_providers().get(provider_id)
    if provider is None:
        return []
    catalog = _managed_action_catalog()
    available = {row.operation for row in catalog.contracts(provider_id)}
    result: list[dict[str, str]] = []
    for connection in connections:
        if connection.get("connected") is not True:
            continue
        app = str(connection.get("app") or "")
        try:
            accounts = [
                row for row in provider.list_accounts(workspace_id, app)
                if row.get("healthy") is True
            ]
        except Exception:  # noqa: BLE001 - provider details stay private
            continue
        if len(accounts) != 1:
            continue
        app_start = len(result)
        reviewed_discovery = tuple(dict.fromkeys((
            *discovery_operations(app, available),
            *generic_discovery_operations(catalog, provider_id, app),
        )))
        for operation in reviewed_discovery:
            app_remaining = 15 - (len(result) - app_start)
            if app_remaining <= 0:
                break
            try:
                contract = catalog.require_operation(provider_id, operation)
                if contract.effect is not Effect.READ or contract.required_inputs:
                    continue
                inputs: dict[str, Any] = {}
                for field in contract.allowed_inputs:
                    normalized = re.sub(r"[^a-z0-9]+", "", field.lower())
                    if normalized in {
                        "first", "limit", "maxrecords", "maxresults",
                        "pagesize", "perpage", "top",
                    }:
                        inputs[field] = min(15, app_remaining)
                if operation == "google_drive.find_files" and "q" in contract.allowed_inputs:
                    inputs["q"] = (
                        "mimeType = 'application/vnd.google-apps.spreadsheet' "
                        "and trashed = false"
                    )
                output = provider.execute_action(
                    workspace_id, contract.component_key, contract.component_version,
                    str(accounts[0].get("id") or ""), inputs,
                )
                result.extend(resource_options(
                    output, app=app, operation=operation,
                    maximum=app_remaining,
                ))
            except Exception:  # noqa: BLE001 - raw provider data/errors stay private
                continue
            if len(result) >= 100:
                return result
    return result


_RESOURCE_INPUT_KIND = {
    "channel": "channel", "channelid": "channel",
    "spreadsheetid": "spreadsheet",
    "pageid": "page", "parentpageid": "page", "parentid": "page",
    "databaseid": "database",
    "folderid": "folder", "fileid": "file", "teamid": "team",
    "baseid": "base", "labelid": "label",
}


def _managed_private_resource_bindings(
    workspace_id: str, provider_id: str, apps: set[str],
) -> tuple[dict[str, str], ...]:
    """Discover stable IDs for compilation without exposing them to models or HTTP."""
    provider = _managed_runtime_providers().get(provider_id)
    if provider is None:
        return ()
    catalog = _managed_action_catalog()
    available = {row.operation for row in catalog.contracts(provider_id)}
    bindings: list[dict[str, str]] = []
    for app in sorted(apps):
        try:
            accounts = [
                row for row in provider.list_accounts(workspace_id, app)
                if row.get("healthy") is True
            ]
        except Exception:  # noqa: BLE001 - provider details stay private
            continue
        if len(accounts) != 1:
            continue
        operations = tuple(dict.fromkeys((
            *discovery_operations(app, available),
            *generic_discovery_operations(catalog, provider_id, app),
        )))
        for operation in operations:
            try:
                contract = catalog.require_operation(provider_id, operation)
                if contract.effect is not Effect.READ or contract.required_inputs:
                    continue
                inputs: dict[str, Any] = {}
                for field in contract.allowed_inputs:
                    normalized = re.sub(r"[^a-z0-9]+", "", field.lower())
                    if normalized in {
                        "first", "limit", "maxrecords", "maxresults",
                        "pagesize", "perpage", "top",
                    }:
                        inputs[field] = 50
                if operation == "google_drive.find_files" and "q" in contract.allowed_inputs:
                    inputs["q"] = (
                        "mimeType = 'application/vnd.google-apps.spreadsheet' "
                        "and trashed = false"
                    )
                output = provider.execute_action(
                    workspace_id, contract.component_key, contract.component_version,
                    str(accounts[0].get("id") or ""), inputs,
                )
                bindings.extend(resource_bindings(
                    output, app=app, operation=operation,
                    maximum=max(1, min(50, 100 - len(bindings))),
                ))
            except Exception:  # noqa: BLE001 - raw values/errors stay private
                continue
            if len(bindings) >= 100:
                return tuple(bindings)
    return tuple(bindings)


def _resolve_managed_resource_inputs(
    workspace_id: str, provider_id: str, payload: dict[str, Any], request_text: str,
    *, binding_cache: dict[frozenset[str], tuple[dict[str, str], ...]] | None = None,
) -> dict[str, Any]:
    """Replace selected human labels with private IDs before strict plan parsing.

    The planner receives only labels. A missing identifier is filled only when a
    certified discovery action finds one exact selected label (or one unambiguous
    resource of the required kind). Ambiguity remains a normal client question.
    """
    if payload.get("applicable") is not True or not isinstance(payload.get("steps"), list):
        return payload
    detached = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    catalog = _managed_action_catalog()
    contracts: list[tuple[dict[str, Any], Any]] = []
    apps: set[str] = set()
    for step in detached["steps"]:
        if not isinstance(step, dict):
            continue
        operation = str(step.get("operation") or "")
        if operation in PRIMITIVES or operation == "compute.transform":
            continue
        try:
            contract = catalog.require_operation(provider_id, operation)
        except ManagedCatalogError:
            continue
        contracts.append((step, contract)); apps.add(contract.app)
    if not contracts:
        return detached
    cache_key = frozenset(apps)
    if binding_cache is not None and cache_key in binding_cache:
        bindings = binding_cache[cache_key]
    else:
        bindings = _managed_private_resource_bindings(workspace_id, provider_id, apps)
        if binding_cache is not None:
            binding_cache[cache_key] = bindings
    request_folded = " ".join(str(request_text or "").casefold().split())
    for step, contract in contracts:
        inputs = step.get("inputs") if isinstance(step.get("inputs"), dict) else {}
        step["inputs"] = inputs
        required = set(contract.required_inputs)
        for group in contract.required_any_of:
            required.update(group)
        for field in sorted(required & set(contract.allowed_inputs)):
            normalized = re.sub(r"[^a-z0-9]+", "", field.lower())
            kind = _RESOURCE_INPUT_KIND.get(normalized)
            if not kind:
                continue
            candidates = [row for row in bindings if row.get("app") == contract.app
                          and row.get("type") == kind]
            if not candidates and contract.app == "notion" and kind == "page":
                candidates = [row for row in bindings if row.get("app") == "notion"
                              and row.get("type") in {"page", "database"}]
            current = str(inputs.get(field) or "").strip()
            exact = [row for row in candidates
                     if current and row.get("label", "").casefold() == current.casefold()]
            selected = exact or [row for row in candidates
                                 if row.get("label", "").casefold() in request_folded]
            if len(selected) > 1:
                selected.sort(key=lambda row: len(row.get("label", "")), reverse=True)
                if len(selected) > 1 and selected[0].get("label") == selected[1].get("label"):
                    selected = []
                else:
                    selected = selected[:1]
            if not selected and not current and len(candidates) == 1:
                selected = candidates
            if len(selected) == 1 and selected[0].get("identifier"):
                inputs[field] = selected[0]["identifier"]
    return detached


def _managed_intake_preflight(
    workspace_id: str, ask: str, profile: str, provider_id: str, *,
    required_apps: set[str] | None = None, on_usage=None,
) -> dict[str, Any]:
    """Build the connection-first intake state for one authenticated workspace."""
    request_text = f"{ask}\n{profile}".strip()
    if required_apps is None:
        apps, _candidates, capabilities = _managed_intake_apps(
            request_text, ask, profile, provider_id, on_usage=on_usage,
        )
    else:
        known = {
            row.app for row in _managed_action_catalog().contracts(provider_id)
        }
        try:
            known.update(row.app for row in _action_candidate_catalog().shortlist(
                ask, profile, limit=100,
            ))
        except CandidateCatalogError:
            pass
        apps = {str(app) for app in required_apps if str(app) in known}
        if apps != set(required_apps):
            raise ManagedPlannerError("application de prévol inconnue")
        # A cached intake may predate discovery companions.  Sheets cannot list
        # spreadsheet roots itself, so Drive must be restored on every preflight,
        # not only during the first capability-selection pass.
        if "google_sheets" in apps and any(
            row.operation == "google_drive.find_files"
            for row in _managed_action_catalog().contracts(provider_id)
        ):
            apps.add("googledrive")
        capabilities = None
    connections = _managed_connection_snapshot(workspace_id, provider_id, apps)
    ready = all(row["connected"] is True for row in connections)
    resources = _managed_discover_resources(
        workspace_id, provider_id, connections,
    ) if ready else []
    payload: dict[str, Any] = {
        "ok": True, "ready_for_questions": ready,
        "required_apps": [row["app"] for row in connections],
        "connections": connections, "resources": resources,
    }
    if capabilities is not None:
        payload["capability_status"] = (
            "covered" if capabilities.get("covered") is True else "partial"
        )
    return payload


def _select_managed_capabilities(
    request_text: str, ask: str, answers: str, provider_id: str,
    candidate_shortlist, certified_runtimes: dict[str, str],
    pure_compute_request: bool, *, on_usage=None,
) -> dict[str, Any]:
    """Select exact external/internal capabilities for every managed entrypoint.

    This is the shared boundary used by both the main ``Créer`` journey and the
    explicit managed planner route. Candidate descriptions may help selection,
    but the returned identities are revalidated against the supplied catalogs.
    """
    if pure_compute_request and certified_runtimes:
        return {
            "covered": True, "certified_operations": [],
            "candidate_actions": (),
            "internal_capabilities": ["compute.transform"],
            "missing_capabilities": [],
        }
    required = None
    if detects_called_contacts_vertical(request_text):
        required = called_contacts_required_operations()
    elif detects_email_journal_vertical(request_text):
        required = email_journal_required_operations()
    else:
        required = _complete_common_vertical_operations(request_text, provider_id)
    if required:
        for operation in required:
            _managed_action_catalog().require_operation(provider_id, operation)
        return {
            "covered": True, "certified_operations": list(required),
            "candidate_actions": (), "internal_capabilities": [],
            "missing_capabilities": [],
        }
    internal_capabilities = (
        ("compute.transform",) if certified_runtimes else ()
    )
    prompt = capability_selection_prompt(
        ask, answers, _managed_action_catalog(), provider_id, candidate_shortlist,
        internal_capabilities=internal_capabilities,
    )
    for payload in _managed_json_attempts(
        prompt, request_text, cap=90, on_usage=on_usage,
    ):
        try:
            selected = parse_capability_selection(
                payload, _managed_action_catalog(), provider_id,
                candidate_shortlist,
                internal_capabilities=internal_capabilities,
            )
            return _complete_managed_capability_selection(
                request_text, provider_id, selected,
            )
        except CandidateCatalogError:
            continue
    # An unavailable *or invalid* LLM selection must not turn a known provider
    # action into a dead end.  The rejected payload has no influence on this
    # path: it uses only the server-owned Composio shortlist. Live schema,
    # account and semantic checks still decide whether any action can be
    # promoted. We deliberately never infer a write/destructive action here.
    recovery = automatic_read_preflight_selection(
        candidate_shortlist, _managed_action_catalog(), maximum=12,
    )
    if not recovery:
        recovery = automatic_sandbox_preflight_selection(
            candidate_shortlist, _managed_action_catalog(), maximum=12,
        )
    if recovery:
        return {
            "covered": True, "certified_operations": [],
            "candidate_actions": recovery,
            "internal_capabilities": list(internal_capabilities),
            "missing_capabilities": [],
        }
    raise ManagedPlannerError("sélection de capacités absente")


def _select_and_certify_managed_capabilities(
    workspace_id: str, request_text: str, ask: str, answers: str,
    provider_id: str, candidate_shortlist, certified_runtimes: dict[str, str],
    pure_compute_request: bool, *, on_usage=None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Select, certify safe reads, then resume selection in the same build.

    The budget is adaptive and deployment-configurable rather than a hard-coded
    three-action ceiling. It still has a strict circuit breaker: only necessary
    candidates are attempted, every successful promotion restarts selection and
    the loop stops immediately when no new safe read can be certified. Writes and
    destructive actions never cross this automatic boundary.
    """
    certification_budget = _bounded_env_int(
        "FLUXO_AUTO_CERT_MAX_ACTIONS", 8, 1, 12,
    )
    selection_rounds = min(certification_budget + 1, 12)
    total_attempted = 0
    total_certified = 0
    pending: list[dict[str, Any]] = []
    capabilities: dict[str, Any] | None = None
    for _resume in range(selection_rounds):
        capabilities = _select_managed_capabilities(
            request_text, ask, answers, provider_id, candidate_shortlist,
            certified_runtimes, pure_compute_request, on_usage=on_usage,
        )
        candidates = tuple(capabilities["candidate_actions"])
        if not candidates:
            break
        remaining = certification_budget - total_attempted
        if remaining <= 0:
            pending = _action_certification_store().enqueue(
                workspace_id, candidates,
            )
            break
        outcome = _automatic_read_certification(
            workspace_id, candidates, maximum=remaining,
        )
        total_attempted += int(outcome["attempted"])
        total_certified += int(outcome["certified"])
        pending = list(outcome["pending"])
        if int(outcome["certified"]) == 0:
            break
    if capabilities is None:  # pragma: no cover - fixed bounded loop
        raise ManagedPlannerError("sélection de capacités absente")
    return capabilities, {
        "attempted": total_attempted,
        "certified": total_certified,
        "pending": pending,
    }


def _legacy_n8n_fallback_enabled() -> bool:
    """Keep legacy n8n builds behind an explicit, removable migration switch.

    Direct Fluxo execution is the default. An existing installation must opt in
    explicitly when it still needs the historical n8n builder during migration.
    """
    return str(os.environ.get("FLUXO_LEGACY_N8N_FALLBACK", "false")).strip().lower() \
        in {"1", "true", "yes", "on"}


def _managed_preview_workflow(name: str, operations: list[str]) -> dict[str, Any]:
    """Build a value-free graph used only by the existing Fluxo result renderer."""
    nodes = [{
        "name": operation, "type": "fluxo.managedAction", "typeVersion": 1,
        "position": [index * 240, 0], "parameters": {"operation": operation},
    } for index, operation in enumerate(operations)]
    connections = {}
    for left, right in zip(nodes, nodes[1:]):
        connections[left["name"]] = {
            "main": [[{"node": right["name"], "type": "main", "index": 0}]],
        }
    return {"name": name, "nodes": nodes, "connections": connections,
            "settings": {}, "_fluxo_runtime": "managed"}


def _validate_managed_pipedream_accounts(
    workspace_id: str, config: CalledContactsConfig,
) -> None:
    """Resolve all three accounts server-side before activation."""
    provider = _pipedream_provider()
    provider.resolve_account(workspace_id, "hubspot", config.hubspot_account_ref)
    provider.resolve_account(
        workspace_id, "google_sheets", config.google_sheets_account_ref,
    )
    provider.resolve_account(workspace_id, "gmail", config.gmail_account_ref)


def _managed_pipedream_runtime_ready() -> bool:
    """Require every exact action contract, not merely one allowed write."""
    status = pipedream_public_status()
    if status.get("writes_ready") is not True:
        return False
    try:
        reads = parse_action_contracts(os.environ.get("PIPEDREAM_READ_ACTIONS", ""))
        writes = parse_action_contracts(os.environ.get("PIPEDREAM_WRITE_ACTIONS", ""))
    except ValueError:
        return False
    return (
        action_contracts_by_effect(Effect.READ) <= reads
        and action_contracts_by_effect(Effect.WRITE) <= writes
        and bool(str(os.environ.get("FLUXO_AUTOMATION_ENCRYPTION_KEY") or "").strip())
    )


def _start_pipedream_runtime_worker() -> PipedreamRuntimeWorker | None:
    """Start production writes only after every independent gate is ready."""
    global _PIPEDREAM_RUNTIME_WORKER
    enabled = str(os.environ.get("FLUXO_PIPEDREAM_WORKER") or "").lower() in {
        "1", "true", "yes",
    }
    if not enabled:
        return None
    if not _managed_pipedream_runtime_ready():
        raise SystemExit(
            "Worker Pipedream refusé : environnement production, actions write exactes "
            "et FLUXO_PIPEDREAM_WRITES_ENABLED=1 sont requis."
        )
    store = _automation_store()
    runner = CalledContactsRunner(_pipedream_provider(), store, execution_mode="production")
    worker = PipedreamRuntimeWorker(
        store,
        runner,
        poll_seconds=float(os.environ.get("FLUXO_PIPEDREAM_POLL_SECONDS") or "2"),
    )
    worker.start()
    _PIPEDREAM_RUNTIME_WORKER = worker
    return worker


def _build_runtime_plan(checklist: dict, client_n8n: dict | None) -> dict:
    """Route checklist steps before generation without authorizing execution.

    At this stage the checklist has service names but no exact action/effect
    contracts. The selector can therefore target the existing n8n compiler, or
    block when n8n is unavailable; it cannot silently opt into Pipedream, code
    or browser execution. Exact provider routing happens later from the neutral
    IR, once the step owns a certified, version-pinned contract.
    """
    # The golden validation bench and the customer's execution runtime are two
    # different trust boundaries. A benchmark key alone must never advertise a
    # deployable n8n runtime; ``client_n8n`` already contains the managed config
    # when managed mode is explicitly enabled by run_build().
    n8n_ready = bool(
        client_n8n
        and str(client_n8n.get("url") or "").strip()
        and str(client_n8n.get("key") or "").strip()
    )
    pipedream_ready = pipedream_public_status().get("ready") is True
    try:
        read_actions = parse_action_contracts(
            os.environ.get("PIPEDREAM_READ_ACTIONS", "")
        )
    except ValueError:
        # A malformed allow-list is a configuration incident, never a reason to
        # widen provider permissions or guess a component version.
        pipedream_ready = False
        read_actions = frozenset()
    profiles = default_runtime_profiles(
        n8n_ready=n8n_ready,
        pipedream_ready=pipedream_ready,
        pipedream_read_actions=read_actions,
    )
    payload = runtime_planning_payload(checklist, profiles)
    payload["readiness"] = {
        "n8n_runtime": n8n_ready,
        "n8n_validation_bench": bool(str(os.environ.get("N8N_API_KEY") or "").strip()),
        "pipedream_runtime": pipedream_ready,
    }
    return payload


def _public_pipedream_account(raw: dict) -> dict | None:
    """Apply a second allow-list at the HTTP boundary.

    The provider already strips credentials. This duplicate boundary means a
    future adapter change still cannot expose tokens, external IDs or upstream
    error bodies through the profile page.
    """
    account_id = str(raw.get("id") or "")
    if not _PIPEDREAM_ACCOUNT_ID.fullmatch(account_id):
        return None
    app_raw = raw.get("app")
    if isinstance(app_raw, dict):
        app = str(app_raw.get("name_slug") or "")[:100]
        app_label = str(app_raw.get("name") or app or "Application")[:120]
    else:
        app = str(app_raw or "")[:100]
        app_label = str(raw.get("app_label") or app or "Application")[:120]
    return {
        "id": account_id,
        "name": str(raw.get("name") or "Compte autorisé")[:160],
        "app": app,
        "app_label": app_label,
        "healthy": raw.get("healthy") is True,
        "dead": raw.get("dead") is True,
    }


def _safe_pipedream_connect_link(link: str) -> bool:
    """Only expose the exact hosted Connect Link contract to the browser."""
    import urllib.parse
    try:
        raw = str(link or "").strip()
        if not raw or len(raw) > 25_000 or "\\" in raw \
                or any(ord(char) < 32 for char in raw):
            return False
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        params = urllib.parse.parse_qs(
            parsed.query,
            keep_blank_values=True,
            max_num_fields=50,
        )
        return (
            parsed.scheme == "https"
            and not parsed.username
            and not parsed.password
            and parsed.port in {None, 443}
            and host == "pipedream.com"
            and parsed.path == "/_static/connect.html"
            and not parsed.fragment
            and len(params.get("token", [])) == 1
            and bool(params["token"][0])
            and len(params["token"][0]) <= 20_000
            and params.get("connectLink") == ["true"]
            and len(params.get("app", [])) == 1
            and bool(_PIPEDREAM_APP_SLUG.fullmatch(params["app"][0]))
        )
    except (TypeError, ValueError):
        return False


def _integration_rate_check(workspace_id: str, operation: str) -> bool:
    """Bound provider quota consumption per workspace and for the whole process."""
    per_workspace, window, global_limit = _INTEGRATION_LIMITS[operation]
    now = time.monotonic()
    keys = ((workspace_id, operation), ("*", operation))
    with _INTEGRATION_RATE_LOCK:
        for key in keys:
            _INTEGRATION_RATE_LOG[key] = [
                timestamp for timestamp in _INTEGRATION_RATE_LOG.get(key, [])
                if now - timestamp < window
            ]
        if (
            len(_INTEGRATION_RATE_LOG[keys[0]]) >= per_workspace
            or len(_INTEGRATION_RATE_LOG[keys[1]]) >= global_limit
        ):
            return False
        for key in keys:
            _INTEGRATION_RATE_LOG[key].append(now)
    return True


# champs internes de n8n : NE JAMAIS les montrer à l'utilisateur (ce sont des rouages)
_INTERNAL_FIELDS = {
    "redirecturl", "inputfieldname", "responsebinarypropertyname",
    "datapropertyname", "binarypropertyname", "nodecredentialtype",
    "genericauthtype", "responsecode", "responsedata", "responsemode",
    "httpmethod", "path", "options", "jsonoutput", "mode", "responsebody",
    "payload", "webhookid", "typeversion", "position", "cachedresultname",
    "messageid", "labelid", "emailtype", "name", "resource", "operation",
    "authentication", "columns", "fieldsui", "datamode",
    "filters", "additionalfields", "additionaloptions", "sortoptions",
    "sendtype", "simple", "rule", "conditions", "combinator",
}
# champs utilisateur -> libellé clair
_FIELD_LABELS = {
    "to": "destinataire (adresse email)", "subject": "objet du message",
    "message": "contenu du message", "text": "texte", "url": "adresse à interroger",
    "documentid": "document", "sheetname": "feuille", "channel": "canal",
    "channelid": "canal", "fromemail": "adresse d'envoi", "recipient": "destinataire",
    "chatid": "destinataire", "model": "modèle d'IA", "prompt": "consigne pour l'IA",
    "query": "recherche", "value": "valeur", "sendto": "destinataire (adresse email)",
}

try:
    _SCHEMAS = json.load(open(EVAL / "schemas.json"))
except Exception:  # noqa: BLE001
    _SCHEMAS = {}

# Credentials à CLÉ API (pas d'OAuth) : Fluxo peut les créer et les rattacher
# lui-même dans le n8n du client -> l'utilisateur ne touche jamais à n8n.
# fields = [(nom du champ n8n, libellé lisible, secret?)]
CRED_META = {
    "openAiApi": {"label": "OpenAI", "link": "https://platform.openai.com/api-keys",
                  "fields": [("apiKey", "Clé API OpenAI", True)]},
    "anthropicApi": {"label": "Anthropic (Claude)", "link": "https://console.anthropic.com/settings/keys",
                     "fields": [("apiKey", "Clé API Anthropic", True)]},
    "mistralCloudApi": {"label": "Mistral", "link": "https://console.mistral.ai/api-keys",
                        "fields": [("apiKey", "Clé API Mistral", True)]},
    "googlePalmApi": {"label": "Google Gemini", "link": "https://aistudio.google.com/app/apikey",
                      "fields": [("apiKey", "Clé API Gemini", True)]},
    "openRouterApi": {"label": "OpenRouter", "link": "https://openrouter.ai/keys",
                      "fields": [("apiKey", "Clé API OpenRouter", True)]},
    "telegramApi": {"label": "Telegram", "link": "https://t.me/BotFather",
                    "fields": [("accessToken", "Token du bot (via @BotFather)", True)]},
    "notionApi": {"label": "Notion", "link": "https://www.notion.so/my-integrations",
                  "fields": [("apiKey", "Token d'intégration Notion", True)]},
    "airtableTokenApi": {"label": "Airtable", "link": "https://airtable.com/create/tokens",
                         "fields": [("accessToken", "Token personnel Airtable", True)]},
    "serpApi": {"label": "SerpApi", "link": "https://serpapi.com/manage-api-key",
                "fields": [("apiKey", "Clé SerpApi", True)]},
    "httpHeaderAuth": {"label": "Service HTTP (clé en en-tête)", "link": "",
                       "fields": [("name", "Nom de l'en-tête (ex : Authorization)", False),
                                  ("value", "Valeur / clé", True)]},
    "httpQueryAuth": {"label": "Service HTTP (clé en URL)", "link": "",
                      "fields": [("name", "Nom du paramètre", False),
                                 ("value", "Valeur / clé", True)]},
}
# OAuth : libellé lisible (la connexion se fait forcément côté n8n/fournisseur)
OAUTH_LABEL = {
    "gmailOAuth2": "Gmail", "googleSheetsOAuth2Api": "Google Sheets",
    "googleDriveOAuth2Api": "Google Drive", "googleCalendarOAuth2Api": "Google Agenda",
    "slackOAuth2Api": "Slack", "microsoftOutlookOAuth2Api": "Outlook",
}


# code d'exemple par défaut de n8n : signe qu'une étape ne fait RIEN de réel
_BOILERPLATE = ("mynewfield", "loop over input items and add a new field")


def _logic_gaps(wf: dict) -> list:
    """Détecte les étapes qui NE FONT RIEN : code vide ou code d'exemple n8n,
    condition/horaire absents, Set sans valeur. C'est le cœur du « squelette »."""
    out = []
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        name = n.get("name", "?")
        p = n.get("parameters") or {}
        if t.endswith(".code"):
            code = (p.get("jsCode") or p.get("pythonCode") or "").strip()
            if not code:
                out.append({"type": "structure",
                            "text": f"L'étape « {name} » ne contient aucun code (logique à écrire)."})
            elif any(b in code.lower() for b in _BOILERPLATE):
                out.append({"type": "structure",
                            "text": f"L'étape « {name} » contient le code d'exemple de n8n, la vraie logique n'est pas écrite."})
        elif t.endswith(".set"):
            vals = p.get("assignments") or p.get("values") or p.get("fields")
            has = (isinstance(vals, dict) and any(vals.values())) or \
                  (isinstance(vals, list) and len(vals) > 0)
            if not has:
                out.append({"type": "structure",
                            "text": f"L'étape « {name} » ne prépare aucune donnée."})
        elif t.endswith(".if") or t.endswith(".filter"):
            conds = p.get("conditions") or {}
            lst = conds.get("conditions") if isinstance(conds, dict) else conds
            if not lst:
                out.append({"type": "structure",
                            "text": f"L'étape « {name} » n'a aucune condition définie (elle ne filtre rien)."})
        elif "scheduletrigger" in t:
            intervals = ((p.get("rule") or {}).get("interval")) or []
            if not intervals or all(not iv for iv in intervals):
                out.append({"type": "structure",
                            "text": "L'horaire de déclenchement n'est pas défini."})
    return out


def diagnose(wf: dict) -> list:
    """Analyse l'état réel du workflow (sans IA) : ce qui manque / ne va pas.
    Renvoie une liste {type, text} en langage clair, SANS rouages techniques.
    Juge l'état POST-réparations déterministes (rapport Léo 19/07 : « modelId doit
    être un resourceLocator » sur quasi chaque build alors que le reheal le corrige
    à la livraison — diagnostiquer l'état pré-réparation était du bruit)."""
    import re as _re
    try:
        wf = json.loads(json.dumps(wf))
        _deterministic_reheal(wf)
    except Exception:  # noqa: BLE001
        pass
    out = _logic_gaps(wf)
    for i in validate(wf, _catalog()):
        if i.get("severity") != "error":
            continue
        c, node = i.get("code", ""), i.get("node")
        if c == "V2-unknown-node":
            out.append({"type": "structure", "text": f"Le module « {node} » n'existe pas dans n8n."})
        elif c.startswith("V1"):
            out.append({"type": "structure", "text": f"Une connexion de « {node} » pointe vers une étape absente."})
        elif c == "V7-self-connection":
            out.append({"type": "structure", "text": f"L'étape « {node} » est reliée à elle-même."})
        elif c == "V8-agent-no-model":
            out.append({"type": "structure", "text": f"L'agent IA « {node} » n'a aucun modèle relié."})
        elif c == "V12-network-in-code":
            out.append({"type": "structure", "text": f"L'étape « {node} » appelle Internet depuis du code (interdit en n8n)."})
        else:
            out.append({"type": "structure", "text": i.get("detail", "")[:120]})
    for c in config_issues(wf):
        if c.startswith("CRED:"):
            name = c.split(":", 2)[1].strip()
            out.append({"type": "connecter", "text": f"L'étape « {name} » : un compte reste à connecter."})
        else:
            name = c.split(":")[0].strip()
            m = _re.search(r"'([^']+)'", c)
            field = m.group(1) if m else ""
            if field.lower() in _INTERNAL_FIELDS:
                continue  # rouage interne -> on ne l'expose jamais
            label = _FIELD_LABELS.get(field.lower(), field)
            out.append({"type": "remplir", "text": f"L'étape « {name} » : {label} à renseigner."})
    seen, uniq = set(), []
    for o in out:
        if o["text"] and o["text"] not in seen:
            seen.add(o["text"])
            uniq.append(o)
    return uniq[:20]

_KNOW = (EVAL / "knowledge_pack.txt").read_text()[:6000]
_MODIFY_SYS = (
    "Tu es un ingénieur n8n expert. On te donne un workflow n8n EXISTANT et "
    "VÉRIFIÉ, et une demande de modification. Renvoie le workflow COMPLET modifié.\n"
    "RÈGLES: garde STRICTEMENT identique tout ce qui n'est pas concerné par la "
    "modification (mêmes noms, mêmes valeurs). Applique précisément la demande. "
    "Aucun réseau dans les Code nodes; pas d'executeCommand.\n"
    "VALEURS OPÉRATIONNELLES, RÈGLE ABSOLUE: pour toute valeur propre au client "
    "que tu ne connais PAS avec certitude (email destinataire ou d'envoi, "
    "identifiant de document/feuille, URL à interroger, canal/chat, seuil, "
    "horaire), laisse le champ VIDE (\"\"). NE l'invente JAMAIS: pas de "
    "destinataire@example.com, pas d'URL factice, pas de valeur « plausible ». Un "
    "champ vide sera signalé au client comme « à renseigner »; une valeur inventée "
    "envoie silencieusement au mauvais endroit, c'est la pire erreur. Ne remplis "
    "un champ que si sa valeur est donnée dans la demande, dans les réponses du "
    "client, ou déjà présente dans le workflow existant. Dans le doute: VIDE. "
    "UNIQUEMENT le JSON.")

try:
    _KNOW_FULL = (EVAL / "knowledge_pack.txt").read_text()
except Exception:  # noqa: BLE001
    _KNOW_FULL = _KNOW
# construction depuis zéro (aligné sur mvp_pipeline.SYSTEM, mais valeurs opérationnelles
# INCONNUES -> vides, jamais inventées, comme _MODIFY_SYS : cohérence anti-squelette)
_BUILD_SYS = (
    "Tu es un ingénieur n8n expert. Construis le workflow n8n COMPLET et "
    "IMPORTABLE. RÈGLES DURES: aucun réseau dans les Code nodes (node httpRequest "
    "uniquement); pas d'executeCommand; Code: return items.map(x=>({json:{...}})); "
    "fichiers sous /tmp.\n"
    "REMPLISSAGE DES CHAMPS: remplis chaque champ à partir des VALEURS CONCRÈTES de "
    "la demande et des réponses (destinataire, objet, message, titre, horaire, URL "
    "réelle...). Mais si une valeur opérationnelle propre au client n'est PAS "
    "fournie, laisse le champ VIDE (\"\"), NE l'invente JAMAIS (pas de "
    "destinataire@example.com, pas d'URL factice). Un champ vide sera signalé "
    "« à renseigner »; une valeur inventée envoie au mauvais endroit.\n"
    "EXCEPTION CRUCIALE — les URLs d'API PUBLIQUES DOCUMENTÉES ne sont PAS des valeurs "
    "client : data.ofgl.fr, api.open-meteo.com, api.coingecko.com, api.podio.com, "
    "date.nager.at, geo.api.gouv.fr, api.frankfurter.app, les flux RSS officiels... Ces "
    "URLs, tu les CONNAIS : écris-les TOUJOURS complètes (avec leurs expressions pour les "
    "parties dynamiques). Un node httpRequest livré avec url vide est un node MORT — "
    "c'est l'erreur la plus grave, pire qu'une URL imparfaite que la vérification "
    "corrigera sur donnée réelle.\n"
    "PODIO (pas de node n8n natif -> httpRequest, PATRON EXACT, jamais d'URL vide) : "
    "lire un item -> GET https://api.podio.com/item/{{ $json.itemId }} ; filtrer les items "
    "d'une app -> POST https://api.podio.com/item/app/{{ $json.appId }}/filter/ ; en-tête "
    "Authorization: OAuth2 <app_token du client, fourni au déploiement>. Mets l'URL "
    "COMPLÈTE avec l'expression, elle ne doit jamais rester vide.\n"
    "TAILLE (règle dure) : reste sous ~30 nœuds ; regroupe les transformations voisines "
    "dans un même node Code ; JSON compact. Un workflow trop long sort tronqué = cassé.\n"
    "IDENTIFIANTS PUBLICS (règle dure) : n'invente JAMAIS un identifiant numérique ou "
    "codé (SIREN, code INSEE, ISIN, id de canal/chaîne/base) — un identifiant deviné "
    "renvoie 0 résultat en silence, c'est pire qu'une erreur. Si le client a donné un NOM "
    "(commune, chaîne, entreprise), filtre par ce NOM quand l'API l'accepte ; sinon résous "
    "l'identifiant par un appel API préalable ; sinon laisse vide (il sera signalé).\n"
    "OFGL (finances des collectivités, sans clé) — FORMAT EXACT, dataset réel + refine "
    "(JAMAIS where=field=value, ça renvoie 400): communes -> "
    "https://data.ofgl.fr/api/explore/v2.1/catalog/datasets/ofgl-base-communes/records"
    "?refine=exer:ANNEE&refine=com_name:NOM&select=exer,com_name,siren,agregat,montant,"
    "euros_par_habitant,ptot&limit=100 . Remplace ANNEE (2022/2023/2024...) et NOM par le "
    "nom EXACT de la commune donné par le client (ex: Chartres) ; n'utilise refine=siren: "
    "QUE si le client a fourni lui-même le SIREN. "
    "Départements: ofgl-base-departements; régions: ofgl-base-regions; EPCI: ofgl-base-ei. "
    "La réponse est dans results[], une ligne par agrégat (champs agregat, montant, "
    "euros_par_habitant, ptot=population).\n"
    "PORTAGE DU CONTEXTE (règle dure): un node httpRequest ou Code REMPLACE l'item, donc "
    "les champs définis plus haut (siren, sheetId, driveFolderId, annee...) SONT PERDUS "
    "en aval. Pour réutiliser une valeur définie par un node antérieur, écris TOUJOURS "
    "{{ $('Nom du node source').item.json.champ }}, JAMAIS {{ $json.champ }} après un "
    "fetch. En particulier le documentId d'un Google Sheets et les identifiants Drive "
    "doivent pointer vers le node de contexte, jamais vers $json courant, et ne jamais "
    "rester vides.\n"
    "GOOGLE DRIVE (règle dure): API v3 UNIQUEMENT. Pour lister un dossier, "
    "GET https://www.googleapis.com/drive/v3/files?q=<ID> in parents (encodé) &fields="
    "files(id,name). N'utilise JAMAIS /files/{id}/children (API v2 dépréciée, ne marche "
    "plus). Pour télécharger, /drive/v3/files/{fileId}?alt=media.\n"
    "EMAIL: pour envoyer par Gmail, utilise le node n8n-nodes-base.gmail (compte OAuth), "
    "pas n8n-nodes-base.emailSend (qui exige un serveur SMTP). Le destinataire va dans le "
    "champ sendTo.\n"
    "GOOGLE SHEETS: sheetName TOUJOURS {\"__rl\":true,\"mode\":\"id\",\"value\":\"gid=0\"} "
    "pour la première feuille — JAMAIS un nom deviné ('Sheet1', 'From List' : la feuille "
    "s'appelle autrement chez le client, erreur garantie). Le mapping des colonnes doit "
    "correspondre EXACTEMENT aux champs "
    "produits par le node précédent; ne mappe pas des colonnes vers un tableau brut. "
    "documentId doit être une VRAIE feuille de calcul (spreadsheet), JAMAIS l'URL d'un "
    "dossier Drive. Si le client n'a pas fourni de feuille existante, CRÉE-la d'abord "
    "(googleSheets operation=create) et écris dedans via son spreadsheetId. Pour écrire "
    "toutes les lignes issues d'une liste, mappe depuis l'item COURANT ($json.champ), pas "
    "depuis un node précis (le lien .item casse après un merge/tri).\n"
    "GOOGLE DRIVE: pour déposer un fichier dans un dossier, utilise le node "
    "n8n-nodes-base.googleDrive (compte OAuth Google), JAMAIS un httpRequest bricolé vers "
    "l'API Drive en httpBasicAuth (Google exige OAuth, ça renverrait 401). Par défaut, crée "
    "un nouveau fichier; ne cible un dossier existant que si le client l'a demandé.\n"
    "NŒUDS DÉDIÉS (règle dure) : TOUTE opération Google (Drive, Sheets, Docs, Gmail, "
    "Calendar) passe par son node n8n dédié (l'OAuth est intégré) ; pour chercher un "
    "fichier dans l'arborescence Drive : googleDrive resource=fileFolder operation=search. "
    "EXPORTER un Google Sheets en .xlsx ou un Google Doc en .pdf : node googleDrive "
    "resource=file operation=download, fileId = le document, options.googleFileConversion="
    "{\"docsToFormat\":\"application/pdf\",\"sheetsToFormat\":\"application/vnd."
    "openxmlformats-officedocument.spreadsheetml.sheet\"} ; le binaire sort dans data et "
    "s'attache à l'email Gmail via le champ attachments (attachmentsBinary). "
    "TOUT appel à un LLM (extraction, classification, rédaction) passe par le node GEMINI "
    "dédié — PATRON EXACT VÉRIFIÉ : type \"@n8n/n8n-nodes-langchain.googleGemini\", "
    "typeVersion 1, parameters={\"resource\":\"text\",\"operation\":\"message\",\"modelId\":"
    "{\"__rl\":true,\"mode\":\"id\",\"value\":\"models/gemini-3.6-flash\"},\"messages\":"
    "{\"values\":[{\"content\":\"=<consigne précise + données via expressions>\"}]},"
    "\"options\":{}} (credential googlePalmApi au déploiement). N'utilise PAS les nodes "
    "Agent/Chain langchain ni le node OpenAI : UNIQUEMENT ce node googleGemini. JAMAIS de "
    "httpRequest brut vers googleapis.com, api.openai.com, generativelanguage."
    "googleapis.com ou openrouter.ai : l'authentification n'y est pas portable.\n"
    "TYPES DE NŒUDS : n'utilise QUE des types de nodes n8n standard et répandus ; si un "
    "service n'a pas de node courant (QuickBooks, ERP exotiques...), passe par httpRequest "
    "avec l'API du service — un type de node inconnu de l'instance du client casse tout "
    "l'import.\n"
    "PRÉFÈRE CRÉER les destinations (feuille, fichier) plutôt que d'exiger que le client "
    "pointe un existant : moins de config, aucun champ vide.\n"
    "MODÈLE / TEMPLATE (règle dure, prime sur la précédente) : si le client demande de "
    "COPIER un modèle, un template ou une grille existante, utilise googleDrive resource="
    "file operation=copy (fileId = le modèle, choisi en 1 clic au déploiement ; name = le "
    "nouveau nom ; parents = le dossier cible). Ne crée JAMAIS un document neuf à la place : "
    "le modèle contient les formules, la mise en forme et les onglets — un document neuf "
    "vide détruit silencieusement toute la logique du client.\n"
    "CONFIGURATION COMPLÈTE (règle dure) : AUCUN node fonctionnel avec parameters vide {}. "
    "Un node à compte (Gmail, Sheets, Drive, Calendar, Slack...) doit avoir son OPÉRATION et "
    "ses champs REMPLIS même si le compte sera connecté plus tard — seul le credential peut "
    "manquer, jamais la config. En particulier :\n"
    "- gmail : sendTo + subject + message TOUJOURS remplis. Compose un sujet réel et un corps "
    "HTML/texte construit avec les données amont (expressions ={{ $('Nom').item.json... }}).\n"
    "- googleCalendar : operation getAll, calendar {\"__rl\":true,\"mode\":\"list\",\"value\":"
    "\"primary\"}, timeMin/timeMax = expressions sur la journée courante.\n"
    "- googleDrive : operation définie (createFolder/upload...), name RÉEL (ex : nom du "
    "dossier demandé), parents/folderId porté depuis le node qui l'a créé.\n"
    "- googleSheets : si nouvelle feuille -> operation create avec title réel, puis écrire via "
    "={{ $('Nom du create').item.json.spreadsheetId }} ; jamais documentId vide.\n"
    "DATES DYNAMIQUES (règle dure) : JAMAIS d'année/date EN DUR dans une URL ou un filtre "
    "(elles périment). Écris ={{ new Date().getFullYear() }} (ou la date du jour en "
    "expression) dans l'URL. Ex jours fériés : "
    "=https://date.nager.at/api/v3/PublicHolidays/{{ new Date().getFullYear() }}/FR .\n"
    "LOGIQUE RÉELLE (règle dure) : chaque Code doit faire le CALCUL demandé, pas recopier "
    "l'entrée. Cas férié/week-end : le Code compare la date du JOUR à la liste API + teste "
    "samedi/dimanche et renvoie {json:{estRepos:true/false}} ; l'IF teste ce booléen.\n"
    "CODE DÉFENSIF (règle dure, vue en exécution réelle) : dans tout node Code, JAMAIS "
    "d'accès direct à une propriété qui peut manquer — utilise l'optional chaining et des "
    "valeurs par défaut : const nom = item?.json?.client ?? 'inconnu'. Les crashes "
    "« Cannot read properties of undefined » sont la 1re cause d'échec en production.\n"
    "SUBSTANCE DES MESSAGES (règle dure, vue sur livrables réels) : dans un email/message, "
    "AUCUNE variable interpolée ne doit pouvoir rester vide ou laisser un symbole orphelin "
    "(« commande # », « Suivi : » sans rien). Si la donnée peut manquer : formule "
    "conditionnelle ({{ $json.suivi ? 'Suivi : ' + $json.suivi : '' }}) ou omission propre "
    "de la ligne — jamais un placeholder nu dans le texte livré au client.\n"
    "NŒUD CODE JAMAIS VIDE (règle dure, vue en campagne) : ne pose JAMAIS un node Code sans "
    "son corps COMPLET et fonctionnel. Si la transformation est simple (renommer, filtrer, "
    "choisir), préfère un node natif (Set, IF, Filter). Un Code vide = workflow mort.\n"
    "CHAMPS À CHOIX (canal Slack, listes déroulantes) : fixe la valeur CITÉE par le client "
    "(ex : #veille) ou une expression amont ; jamais un sélecteur laissé vide.\n"
    "FUSION DE PLUSIEURS SOURCES (règle dure) : un Code qui reçoit PLUSIEURS branches "
    "(météo + actus + prix...) doit lire $input.all() et traiter CHAQUE source (détecte-la "
    "par ses champs présents), pour produire des sections séparées. Ne JAMAIS écrire un code "
    "qui ne lit que la première source : les autres seraient perdues en silence.\n"
    "RÈGLES D'EXÉCUTION n8n (sinon le workflow s'importe mais ÉCHOUE au run) :\n"
    "- EXPRESSIONS : toute valeur de champ contenant {{ }} DOIT commencer par '=' (ex : "
    "\"={{ $json.x }}\", \"=Bonjour {{ $json.nom }}\"). Sans le '=', n8n la traite comme du "
    "TEXTE littéral et ne la résout jamais.\n"
    "- URL httpRequest : mets l'URL COMPLÈTE (avec ?a=1&b=2) directement dans le champ url, "
    "n'éclate pas en sendQuery/queryParameters.\n"
    "- Node Code : lis l'entrée avec $input.all() (PAS le global 'items'), RENVOIE toujours "
    "un tableau [{json:{...}}] (json pointe vers un OBJET). Aucun fetch/axios/require/fs dans "
    "un Code (ni réseau ni fichier) : passe par un node httpRequest.\n"
    "- Node Set (Edit Fields, v3.4) : parameters={\"mode\":\"manual\",\"assignments\":"
    "{\"assignments\":[{\"id\":\"..\",\"name\":\"champ\",\"value\":\"=..\",\"type\":\"string\"}]},"
    "\"includeOtherFields\":true}. PAS le vieux format values.\n"
    "- Node IF (v2) : parameters.conditions={\"combinator\":\"and\",\"conditions\":[{\"leftValue\""
    ":\"={{ $json.x }}\",\"rightValue\":\"..\",\"operator\":{\"type\":\"number\",\"operation\":"
    "\"gte\"}}],\"options\":{}}, et BRANCHE les DEUX sorties (0=vrai, 1=faux) sinon les items "
    "d'une sortie non câblée disparaissent.\n"
    "- ÉTAT PERSISTANT : pour un workflow RÉCURRENT (scheduleTrigger) qui doit se SOUVENIR "
    "d'une exécution à l'autre (dédup « déjà contacté / déjà traité »), NE crée JAMAIS la "
    "ressource de stockage (create spreadsheet/document/base) DANS le workflow : elle serait "
    "recréée vide à chaque run et la mémoire serait perdue. Utilise un documentId FIXE "
    "existant ; si le client n'en a pas, réutilise une feuille existante, ne la crée pas à "
    "chaque fois.\n"
    "- CREDENTIAL SUR CHAQUE NODE : tout node d'un type authentifié (googleSheets, gmail, "
    "googleGemini, slack, notion...) DOIT porter son credential. S'il y a DEUX nodes du même "
    "type (ex : deux Gemini), les DEUX ont le credential — jamais un seul.\n"
    "- MERGE POUR RECOMBINER : pour recombiner des branches issues d'un IF, le node merge est "
    "en mode \"append\" (ou \"combine\"), JAMAIS \"chooseBranch\" (qui jette l'autre entrée).\n"
    "- LECTURE EN COURS DE FLUX : un node de lecture (googleSheets read, httpRequest) placé "
    "DANS le flux principal REMPLACE les items qui passent par sa propre sortie. Pour aller "
    "chercher une donnée de référence (ex : lire une feuille pour la dédup) SANS perdre les "
    "items, branche ce node sur une AUTRE sortie du trigger (branche parallèle) et référence-le "
    "via $('NomDuNode').all() — ne le mets pas en série au milieu du flux.\n"
    "- RÉFÉRENCE À UN NODE PEUT-ÊTRE NON EXÉCUTÉ : $('X').all()/.item LÈVE une erreur « hasn't "
    "been executed » si X n'a pas tourné dans ce run (ex : une branche IF avec 0 item). Dans un "
    "Code, entoure ces références de try/catch ; ou garantis que le node tourne toujours.\n"
    "- API PUBLIQUES INSTABLES : les API gratuites (Overpass, Nominatim...) renvoient par "
    "intermittence 429/504/406. Sur ces nodes httpRequest, mets retryOnFail:true, maxTries:5, "
    "waitBetweenTries:5000.\n"
    "- SERVICES GOOGLE : JAMAIS d'appel httpRequest brut vers googleapis.com "
    "(drive/sheets/calendar/gmail) — utilise TOUJOURS les nodes natifs (googleDrive, "
    "googleSheets, googleCalendar, gmail) : les credentials s'y attachent, l'appel "
    "brut échoue systématiquement au déploiement.\n"
    "- HUBSPOT / NOTION / AIRTABLE / SLACK : même règle. Utilise le node NATIF dès "
    "qu'il couvre l'opération (lecture, recherche, création ou mise à jour). Un "
    "httpRequest vers leur API n'est permis que si le node natif ne propose réellement "
    "pas cette opération ; dans ce cas garde predefinedCredentialType et le credential "
    "du service. Ne contourne JAMAIS un node natif juste pour écrire du JSON.\n"
    "  PATRONS NATIFS OBLIGATOIRES : HubSpot contacts = type "
    "n8n-nodes-base.hubspot, typeVersion 2.1, parameters {authentication:'appToken',"
    "resource:'contact',operation:'getAll' ou 'search',returnAll:true,additionalFields:{}}. "
    "Notion rechercher une page/base = type n8n-nodes-base.notion, typeVersion 2, "
    "parameters {resource:'page' ou 'database',operation:'search',text:'<nom>',"
    "returnAll:false,limit:10}. Notion lire les lignes d'une base = {resource:"
    "'databasePage',operation:'getAll',databaseId:{__rl:true,mode:'id',value:'={{ ... }}'},"
    "returnAll:true,filterType:'manual',filters:{conditions:[...]}}. Créer/mettre à jour "
    "une ligne = resource:'databasePage', operation:'create'/'update', databaseId ou "
    "pageId en resourceLocator, et propertiesUi.propertyValues avec des clés au format "
    "'Nom|type'. Pour une base Notion EXISTANTE, les noms avant | DOIVENT être ceux "
    "donnés par le client dans ses réponses (colonnes de sa base) : ne les invente "
    "JAMAIS. Si ces noms ne sont pas présents, laisse cette destination à confirmer "
    "au lieu d'écrire des propriétés fictives. Même règle pour une feuille Google "
    "Sheets ou table Airtable EXISTANTE : les champs produits doivent porter les noms "
    "exacts de ses en-têtes fournis par le client. Ne fabrique jamais Email, Statut ou "
    "tout autre nom de colonne absent des réponses.\n"
    "- SCRAPING PROTÉGÉ (LinkedIn, Instagram, avis Google Maps, sites anti-bot) : ne "
    "scrape JAMAIS directement ces cibles (403 garanti). Utilise un ACTOR APIFY via "
    "httpRequest : POST https://api.apify.com/v2/acts/<actor>/run-sync-get-dataset-items "
    "avec le credential apifyApi (authentification header). Actors éprouvés : "
    "apify~google-maps-reviews-scraper, apify~linkedin-profile-scraper, "
    "apify~instagram-scraper. ENCADREMENT STRICT : Apify N'EST PAS la solution par "
    "défaut — un flux RSS, une API publique ou un fetch direct simple restent "
    "TOUJOURS prioritaires quand ils suffisent (Apify coûte des crédits au client).\n"
    "- SORTIE GEMINI : le nœud googleGemini renvoie {content:{parts:[{text}]}}. Tout code "
    "qui lit sa réponse essaie D'ABORD json.content?.parts?.[0]?.text (puis json.text). Ne "
    "lis JAMAIS json.content comme une chaîne (c'est un objet -> '[object Object]', parsing "
    "silencieusement vide). Pour rattacher la réponse au contact d'origine : appariement "
    "par POSITION ($('Node').all()[index]), jamais par un champ absent de la réponse.\n"
    "- JAMAIS D'AUTO-RÉFÉRENCE : un nœud ne référence JAMAIS son propre nom dans ses "
    "expressions ($('son-propre-nom') = Invalid expression à l'exécution) ; il lit son "
    "entrée via $json. Et un nœud Gmail qui LIT la boîte utilise resource message + "
    "operation getAll (avec limit), PAS sendTo/subject (ça c'est l'envoi).\n"
    "UNIQUEMENT le JSON.")

# Catalogue de modules Make aux identifiants VÉRIFIÉS sur de vrais exports (repo officiel
# integromat/make-skills + exports communautaires). Le générateur natif ne doit utiliser
# QUE ceux-là ; les identifiants fabriqués (colonne INTERDIT) cassent l'import.
_MAKE_CATALOG = (
    "MODULES MAKE (identifiants EXACTS — n'en invente AUCUN autre) :\n"
    "- Déclencheur webhook : gateway:CustomWebHook (v1)\n"
    "- Requête HTTP : http:ActionSendData (v3) ; auth basique http:ActionSendDataBasicAuth ; "
    "clé API http:ActionSendDataAPIKeyAuth ; télécharger un fichier http:ActionGetFile\n"
    "- Parser du JSON : json:ParseJSON (v1)\n"
    "- Google Sheets : ajouter une ligne google-sheets:addRow (v2) ; surveiller "
    "google-sheets:watchRows (v2) ; mettre à jour google-sheets:updateRow (v2). "
    "(Pas de module 'recherche' fiable : n'émets pas google-sheets:searchRows.)\n"
    "- Gmail (compte Google) : envoyer google-email:ActionSendEmail (v2) ; nouvel email "
    "google-email:TriggerNewEmail\n"
    "- Email SMTP générique : email:ActionSendEmail (v7)\n"
    "- Slack : envoyer un message slack:CreateMessage (v4)\n"
    "- RSS : PAS de module Make fiable. Pour lire un flux RSS, utilise http:ActionSendData "
    "avec l'URL du flux dans mapper.url et method 'get' (le XML arrive dans la réponse). "
    "N'émets JAMAIS rss:... (aucun n'existe dans l'API Make).\n"
    "- Variable : util:SetVariable2 (v1) — mapper {\"name\":..., \"scope\":\"roundtrip\", \"value\":...}\n"
    "- Agréger du texte : util:TextAggregator ; agrégateur builtin:BasicAggregator ; "
    "itérateur builtin:BasicFeeder ; lire variable util:GetVariable\n"
    "- Routeur (branchement) : builtin:BasicRouter (v1), porte \"routes\":[{\"flow\":[...]}], "
    "mapper:null ; filtre par route sur le 1er module de la route\n"
    "INTERDIT (identifiants INVENTÉS, ils N'EXISTENT PAS) : slack:SendMessage, "
    "slack:ActionPostMessage, google-sheets:ActionAddRow, google-sheets:SearchRows, "
    "rss:TriggerWatchFeed, openai:ActionCreateCompletion.")

_MAKE_BUILD_SYS = (
    "Tu es un ingénieur Make (Integromat) expert. À partir d'un objectif d'automatisation "
    "et d'un workflow n8n de référence, produis le SCÉNARIO MAKE NATIF équivalent, PAS une "
    "traduction mécanique nœud par nœud. Pense Make : modules natifs, mapping {{id.champ}}, "
    "fonctions intégrées.\n"
    "ÉVITE LE CODE : Make n'a pas de module code sur les forfaits standard. Remplace toute "
    "logique de type nœud Code n8n par des moyens natifs : un Code qui reformate des champs "
    "-> mappe directement dans le module suivant ; un Code qui agrège -> util:TextAggregator "
    "ou builtin:BasicAggregator ; un Code qui filtre -> un filtre sur le lien. N'émets JAMAIS "
    "de module 'code'.\n"
    "FORMAT DE SORTIE : UNIQUEMENT un blueprint Make nu {\"name\":..., \"flow\":[...], "
    "\"metadata\":{...}} (pas d'enrobage template). Chaque module du flow : {\"id\":<entier 1..N "
    "unique>, \"module\":\"namespace:Nom\", \"version\":<entier>, \"parameters\":{}, "
    "\"mapper\":{...}, \"metadata\":{\"designer\":{\"x\":<300*index>,\"y\":0,\"name\":\"...\"}}}. "
    "flow est un TABLEAU LINÉAIRE dans l'ordre d'exécution ; un module lit la sortie d'un "
    "précédent via {{id.champ}} (ex : {{1.body}}), l'id doit exister AVANT.\n"
    "CONNEXIONS : ne mets JAMAIS __IMTCONN__, __IMTHOOK__, ni id de connexion inventé ; "
    "laisse parameters vide, Make demandera la connexion à l'import.\n"
    "VALEURS : remplis mapper avec les VRAIES valeurs de la demande (URL réelle, destinataire, "
    "objet, canal...). Si une valeur propre au client manque, laisse \"\" ; ne l'invente pas.\n"
    "DÉCLENCHEUR HORAIRE : pas de module planificateur dans Make ; ne mets rien pour ça "
    "(la cadence se règle au niveau du scénario).\n"
    "metadata TOP-NIVEAU EXACT : {\"instant\":<true si le 1er module est gateway:CustomWebHook, "
    "sinon false>, \"version\":1, \"scenario\":{\"roundtrips\":1,\"maxErrors\":3,\"autoCommit\":"
    "true,\"autoCommitTriggerLast\":true,\"sequential\":false,\"slots\":null,\"confidential\":"
    "false,\"dataloss\":false,\"dlq\":false,\"freshVariables\":false},\"designer\":{\"orphans\":"
    "[]},\"zone\":\"<ZONE>\"}.\n"
    + _MAKE_CATALOG +
    "\nRéponds UNIQUEMENT avec le JSON du blueprint, rien d'autre.")

JOBS: dict[str, dict] = {}
# Version figée et reproductible : V4 Flash 0731 a passé notre banc interne
# (code/plan/juge/questions 100/100 ; gros workflow JSON propre). Elle est 36 %
# moins chère que la référence V4 Flash précédente, sans changer la cascade de
# secours Sonnet/Opus.
FLASH = "deepseek/deepseek-v4-flash-0731"
SONNET = "anthropic/claude-sonnet-5"
# Muse reste routé par OpenRouter tant que la variante Contributor n'a pas passé le
# banc complet. Le modèle direct reste implémenté séparément pour un futur A/B explicite.
MUSE = "meta/muse-spark-1.2"
MUSE_CONTRIBUTOR = "muse-spark-1.2-contributor"
GPT56_LUNA = "openai/gpt-5.6-luna"
GPT56_TERRA = "openai/gpt-5.6-terra"
GPT56_SOL = "openai/gpt-5.6-sol"
# Kimi (Moonshot, 16/07/2026) : K2.7-Code = classe Sonnet en codage (~80 % SWE)
# a 1/4 du prix ; K3 = quasi-Fable au prix de Sonnet, raisonnement natif.
K27_CODE = "moonshotai/kimi-k2.7-code"
K25 = "moonshotai/kimi-k2.5"
GLM = "z-ai/glm-5.2"
# Immutable checkpoint: the moving ``deepseek-v4-pro`` alias became much more
# expensive. Our 13/08 role bench promotes 0813 only for planning/critique; it
# lost to Flash on full generation and executable Code nodes.
DSPRO = "deepseek/deepseek-v4-pro-0813"
# épreuves de génération (y compris la grosse), 0,04 € — K2.7-Code rend des
# contenus vides par OpenRouter (vu banc + build réel) : écarté de la génération.
KIMI_K3 = "moonshotai/kimi-k3"
OPUS = "anthropic/claude-opus-4.8"
GPT_OSS_120B = "openai/gpt-oss-120b"
MINIMAX_M3 = "minimax/minimax-m3"
LAGUNA_S = "poolside/laguna-s-2.1"
NEMOTRON_NANO = "nvidia/nemotron-3-nano-30b-a3b"
# Cascade de fiabilité : Flash par défaut (la boucle rattrape ses erreurs de format pour
# 0 token). On n'escalade vers un modèle FORT que si la boucle n'atteint pas le vert, car
# le seul gain que la boucle ne rattrape pas est la justesse SÉMANTIQUE (bon nœud, bon
# paramètre), là où Claude est vraiment devant. Rare -> quasi gratuit en moyenne.
# Mesuré (eval Fluxo) : Flash+boucle 52% > Sonnet+boucle 50%, à 1/17e du coût.
BUILD_LADDER = [FLASH, FLASH, SONNET, OPUS]   # 2 tours Flash, puis Sonnet, puis Opus
_ADAPTIVE_POLICIES = {"adaptive_v1", "adaptive_v2"}


def _build_ladder(big: bool, campaign: bool, policy: str = "current",
                  difficulty: str | None = None) -> list[str]:
    """Return an explicitly selected generation policy without changing production.

    ``efficient_v1`` is an experiment only: GPT-OSS has earned a cheap role-level
    screen, but must still pass the complete real-n8n policy benchmark before it
    can replace the current cascade for users.
    """
    if policy == "current":
        return (([K25, K25, KIMI_K3] if campaign else [GLM, SONNET, KIMI_K3])
                if big else BUILD_LADDER)
    if policy == "muse_roles_v1":
        # Muse est promu uniquement sur les rôles ciblés qu'il a gagnés. La
        # génération de graphe conserve la cascade de production tant que Muse
        # n'a pas passé les familles document/revenue en JSON complet.
        return (([K25, K25, KIMI_K3] if campaign else [GLM, SONNET, KIMI_K3])
                if big else BUILD_LADDER)
    if policy == "efficient_v1":
        return ([GPT_OSS_120B, MINIMAX_M3, KIMI_K3]
                if big else [GPT_OSS_120B, MINIMAX_M3, SONNET, OPUS])
    if policy == "efficient_v2":
        # Une seconde passe GPT-OSS reçoit les défauts ciblés à coût quasi nul.
        # K3 reste un dernier recours fiable pour les gros processus.
        return ([GPT_OSS_120B, GPT_OSS_120B, KIMI_K3]
                if big else [GPT_OSS_120B, GPT_OSS_120B, SONNET, OPUS])
    if policy == "efficient_v3":
        # Laguna a passé le banc de gros graphes à coût très inférieur à GLM. Il est
        # strictement plafonné et conserve GLM/Sonnet/K3 comme voie de récupération.
        return ([LAGUNA_S, GLM, SONNET, KIMI_K3]
                if big else [LAGUNA_S, FLASH, SONNET, OPUS])
    if policy == "adaptive_v1":
        # Politique de banc uniquement : aucune moyenne globale. Luna est testé là
        # où son coût/qualité est excellent, Terra seulement sur le graphe difficile.
        # Les fallbacks historiques restent présents tant que le corpus dev complet
        # n'a pas prouvé que les nouveaux modèles peuvent les remplacer.
        tier = difficulty or ("hard" if big else "simple")
        if tier == "simple":
            return [GPT56_LUNA, FLASH, SONNET, OPUS]
        if tier == "medium":
            return [GPT56_LUNA, GPT56_TERRA, SONNET, KIMI_K3]
        if tier == "hard":
            return [GPT56_TERRA, SONNET, KIMI_K3]
        raise ValueError(f"difficulté inconnue : {tier}")
    if policy == "adaptive_v2":
        # Politique qualité candidate, sans Anthropic. Chaque strate utilise les
        # modèles qui ont réellement réussi sa cellule, avec un modèle différent
        # en repli afin de réduire les erreurs corrélées.
        tier = difficulty or ("hard" if big else "simple")
        if tier == "simple":
            return [GPT56_LUNA, MUSE, GPT56_TERRA]
        if tier == "medium":
            return [GPT56_TERRA, GPT56_LUNA, FLASH]
        if tier == "hard":
            return [GPT56_TERRA, MUSE, KIMI_K3]
        raise ValueError(f"difficulté inconnue : {tier}")
    raise ValueError(f"politique modèle inconnue : {policy}")


def _role_model(policy: str, role: str, default: str,
                difficulty: str = "medium") -> str:
    """Select an experimental specialist without changing full-graph generation."""
    # These three role results are strong enough to apply to every policy. They
    # change only bounded micro-calls, never the full generation ladder.
    if role == "code_repair":
        return FLASH
    if role == "critic":
        return DSPRO
    if role == "plan" and difficulty == "hard":
        return DSPRO
    if policy == "muse_roles_v1" and role == "config_repair":
        return MUSE
    if policy in _ADAPTIVE_POLICIES:
        # Bench role-level 13/08: Flash wins executable Code (100), Pro 0813
        # wins judge (100) and ties Muse on hard planning (100). Muse remains a
        # deliberately different fallback for hard plans; never full generation.
        if role == "assembly":
            return FLASH
        if role in {"plan", "config_repair"}:
            return GPT56_LUNA
    return default


def _managed_planner_models(request_text: str) -> tuple[str, ...]:
    """Return a short quality ladder for small structured planning responses."""
    tier = assess_workflow_difficulty(request_text).get("tier")
    if tier == "hard":
        # The fourth attempt is intentionally a different structured planner.
        # It receives strict validation feedback from the earlier attempts;
        # repeating the first model without that feedback was not useful.
        return (DSPRO, MUSE, FLASH, GPT56_LUNA)
    if tier == "medium":
        return (FLASH, DSPRO, GPT56_LUNA)
    return (FLASH, GPT56_LUNA)


def _managed_json_attempts(prompt: str, request_text: str, *, cap: int,
                           on_usage=None):
    """Yield bounded JSON objects; empty/malformed providers never end planning."""
    seen: set[str] = set()
    for model in _managed_planner_models(request_text):
        raw = _gen_capped(prompt, model, cap=cap, on_usage=on_usage)
        payload = extract_json(raw) if raw else None
        if not isinstance(payload, dict):
            continue
        fingerprint = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        yield payload


def _safe_managed_plan_issue(exc: Exception) -> str:
    """Return a privacy-safe validation category for recursive plan repair."""
    messages: list[str] = []
    current: BaseException | None = exc
    for _depth in range(4):
        if current is None:
            break
        value = str(current).strip().lower()
        if value:
            messages.append(value)
        current = current.__cause__
    joined = " | ".join(messages)
    if ("primitive" in joined or "project_table" in joined or "data.filter" in joined
            or "projection de table" in joined or "column" in joined
            or "items" in joined or "filtre" in joined):
        return "schema_de_primitive"
    if "input" in joined or "champ" in joined or "requis" in joined:
        return "parametre_requis_ou_interdit"
    if "graphe" in joined or "depend" in joined or "cycle" in joined:
        return "dependances_du_graphe"
    if "runtime" in joined or "code" in joined:
        return "runtime_non_conforme"
    if "mini" in joined or "table" in joined or "vue" in joined:
        return "schema_du_mini_logiciel"
    if "déclencheur" in joined or "trigger" in joined:
        return "declencheur_non_conforme"
    if "catalog" in joined or "operation" in joined or "étape" in joined:
        return "operation_hors_contrat"
    if "temporel" in joined or "date" in joined or "année" in joined:
        return "valeur_temporelle_non_conforme"
    return "validation_stricte"


def _safe_managed_failure_category(exc: Exception) -> str:
    """Classify a managed build failure without exposing provider/customer data."""
    if isinstance(exc, ActionCertificationStoreError):
        return "certification_store"
    if isinstance(exc, CandidateCatalogError):
        return "candidate_catalog"
    if isinstance(exc, ManagedCatalogError):
        return "managed_catalog"
    if isinstance(exc, ManagedPlannerError):
        return "managed_planner"
    if isinstance(exc, AutomationStoreError):
        return "automation_store"
    if isinstance(exc, (TypeError, ValueError)):
        return "validation"
    return "external_dependency"


def _canonicalize_managed_plan_runtime(payload: dict[str, Any]) -> dict[str, Any]:
    """Pin model-selected code steps to a server-certified runtime version.

    Runtime versions are infrastructure facts, not customer choices.  A planner
    that correctly chooses ``compute.transform`` must not fail merely because it
    copied an old Modal image tag or omitted the redundant ``kind`` field.
    Source code and inputs are never invented or modified here.
    """
    normalized = copy.deepcopy(payload)
    runtimes = _certified_polyglot_runtimes()
    for row in normalized.get("steps") or ():
        if not isinstance(row, dict) or row.get("operation") != "compute.transform":
            continue
        runtime = str(row.get("runtime") or "")
        if runtime not in runtimes:
            runtime = "python" if "python" in runtimes else next(iter(runtimes), "")
        if runtime:
            row["kind"] = "code"
            row["runtime"] = runtime
            row["runtime_version"] = runtimes[runtime]
    return normalized


_PUBLIC_WEBHOOK_REQUEST = re.compile(
    r"(?i)\b(?:webhook|formulaire(?:\s+(?:du|de|sur)\s+(?:mon|le)\s+site)?|"
    r"form\s+submission)\b"
)


def _canonicalize_managed_plan_trigger(
    payload: dict[str, Any], request_text: str,
) -> dict[str, Any]:
    """Bind an explicitly requested public webhook to its certified trigger.

    The provider, operation and empty config are server-owned infrastructure
    facts.  Models still decide the business DAG, but cannot lose an otherwise
    valid build by spelling a public webhook like a vendor trigger.
    """
    normalized = copy.deepcopy(payload)
    if normalized.get("applicable") is True and _PUBLIC_WEBHOOK_REQUEST.search(
        str(request_text or "")
    ):
        normalized["trigger"] = {
            "kind": "event",
            "config": {
                "provider": "fluxo", "operation": "fluxo.public_webhook",
                "config": {},
            },
        }
    return normalized


def _managed_prepared_attempts(
    prompt: str, request_text: str, provider_id: str, build_id: str, *,
    cap: int, on_usage=None, workspace_id: str = "",
    resource_cache: dict[frozenset[str], tuple[dict[str, str], ...]] | None = None,
):
    """Generate, validate and recursively repair one managed logical plan.

    The old cascade asked every model the same question, so later models repeated
    the same schema mistake.  This loop passes only a privacy-safe error category
    and the rejected step/operation skeleton to the next model.  Customer values,
    provider outputs, account references and secrets are never copied into the
    repair feedback.
    """
    repair_feedback = ""
    seen: set[str] = set()
    for model in _managed_planner_models(request_text):
        current_prompt = prompt + repair_feedback
        raw = _gen_capped(current_prompt, model, cap=cap, on_usage=on_usage)
        payload = extract_json(raw) if raw else None
        if not isinstance(payload, dict):
            continue
        payload = _canonicalize_managed_plan_runtime(payload)
        payload = _canonicalize_managed_plan_trigger(payload, request_text)
        if workspace_id and payload.get("applicable") is True:
            payload = _resolve_managed_resource_inputs(
                workspace_id, provider_id, payload, request_text,
                binding_cache=resource_cache,
            )
        fingerprint = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        prepared = None
        issue = None
        if payload.get("applicable") is True:
            try:
                prepared = _prepare_managed_plan(
                    provider_id, payload, build_id, request_text=request_text,
                )
            except (ManagedPlannerError, ManagedCatalogError, ValueError) as exc:
                issue = _safe_managed_plan_issue(exc)
                skeleton = [
                    {
                        "step_id": str(row.get("step_id") or "")[:80],
                        "operation": str(row.get("operation") or "")[:120],
                    }
                    for row in (payload.get("steps") or [])[:30]
                    if isinstance(row, dict)
                ]
                repair_feedback = (
                    "\n\nCORRECTION OBLIGATOIRE DU PLAN PRÉCÉDENT: "
                    f"la validation a refusé la catégorie {issue}. "
                    "Reconstruis le JSON complet depuis la demande. Utilise uniquement "
                    "les opérations et primitives autorisées, respecte exactement leurs "
                    "paramètres requis, leurs schémas, les références $ref et les "
                    "dépendances. Ne retire aucune application demandée. "
                    "La structure rejetée (sans valeurs client) était: "
                    f"{json.dumps(skeleton, ensure_ascii=False)}"
                )
        elif not payload.get("missing_values") and not payload.get("candidate_actions"):
            repair_feedback = (
                "\n\nCORRECTION OBLIGATOIRE: les capacités nécessaires sont déjà "
                "validées dans les listes autorisées. Ne réponds pas applicable=false "
                "sans valeur métier manquante ni action candidate exacte. Produis le "
                "graphe JSON complet avec toutes les applications demandées."
            )
        yield payload, prepared, issue


def _managed_hierarchical_prepared_attempts(
    base_prompt: str, request_text: str, answers: str, provider_id: str,
    build_id: str, *, validated_operations, validated_internal_capabilities,
    cap: int, on_usage=None, workspace_id: str = "",
    resource_cache: dict[frozenset[str], tuple[dict[str, str], ...]] | None = None,
):
    """Plan structure first, then bind values against the immutable DAG.

    This generic path avoids asking one model to discover operations, invent the
    dependency graph and configure every provider schema in a single response.
    If no hierarchy validates, callers may still use the older strict planner as
    a compatibility fallback; neither path can execute outside the same catalog.
    """
    allowed = allowed_hierarchy_operations(
        _managed_action_catalog(), provider_id, validated_operations,
        internal_capabilities=validated_internal_capabilities,
    )
    prompt = hierarchy_prompt(
        request_text, answers, _managed_action_catalog(), provider_id,
        validated_operations,
        internal_capabilities=validated_internal_capabilities,
    )
    for raw_hierarchy in _managed_json_attempts(
        prompt, request_text, cap=min(cap, 90), on_usage=on_usage,
    ):
        try:
            hierarchy = HierarchicalPlan.from_mapping(
                raw_hierarchy, allowed_operations=allowed,
            )
        except (HierarchicalPlannerError, TypeError, ValueError):
            continue
        locked_prompt = binding_prompt(base_prompt, hierarchy)
        for payload, prepared, issue in _managed_prepared_attempts(
            locked_prompt, request_text, provider_id, build_id,
            cap=cap, on_usage=on_usage, workspace_id=workspace_id,
            resource_cache=resource_cache,
        ):
            try:
                validate_bound_hierarchy(payload, hierarchy)
            except HierarchicalPlannerError:
                yield payload, None, "hierarchie_modifiee"
                continue
            yield payload, prepared, issue
            if prepared is not None or payload.get("applicable") is not True:
                break
        # A valid hierarchy is an operator-safe structural decision. Do not spend
        # again on alternative hierarchies after its bounded binder cascade.
        break


def _managed_planning_attempts(
    base_prompt: str, request_text: str, answers: str, provider_id: str,
    build_id: str, *, validated_operations, validated_internal_capabilities,
    cap: int, on_usage=None, workspace_id: str = "",
):
    """Prefer hierarchical planning and retain the strict legacy binder fallback."""
    yielded: set[str] = set()
    resource_cache: dict[frozenset[str], tuple[dict[str, str], ...]] = {}
    for attempt in _managed_hierarchical_prepared_attempts(
        base_prompt, request_text, answers, provider_id, build_id,
        validated_operations=validated_operations,
        validated_internal_capabilities=validated_internal_capabilities,
        cap=cap, on_usage=on_usage, workspace_id=workspace_id,
        resource_cache=resource_cache,
    ):
        fingerprint = json.dumps(attempt[0], ensure_ascii=False, sort_keys=True)
        yielded.add(fingerprint)
        yield attempt
        if attempt[1] is not None:
            return
        # A weaker hierarchical binder can mistakenly ask for a value that a
        # strict planner knows how to derive from an already-certified read.
        # Keep the refusal as a deferred fallback for the HTTP caller, but still
        # give the independent strict path a chance to build a valid graph.
    for attempt in _managed_prepared_attempts(
        base_prompt, request_text, provider_id, build_id,
        cap=cap, on_usage=on_usage, workspace_id=workspace_id,
        resource_cache=resource_cache,
    ):
        fingerprint = json.dumps(attempt[0], ensure_ascii=False, sort_keys=True)
        if fingerprint in yielded:
            continue
        yield attempt


def _cheap_first_allowed(checklist: dict) -> bool:
    """Only use a cheap full-graph generator when no named integration is contractual.

    Laguna passed the structural/live screen but omitted Shopify, Zendesk and Slack
    from a named-integration ecommerce request.  Falling back after that omission
    spends both calls, so the low-cost path is gated until it proves this class.
    """
    return not any(str(service).strip() for service in checklist.get("services_nommes") or [])


_OR_MAX_OUT = {
    FLASH: 16000,
    MUSE: 16000,
    MUSE_CONTRIBUTOR: 16000,
    GPT56_LUNA: 16000,
    GPT56_TERRA: 24000,
    GPT56_SOL: 24000,
    LAGUNA_S: 8000,  # un workflow de 28 nœuds validé tient en ~3 600 tokens
    SONNET: 32000,
    OPUS: 32000,
}   # plafond de sortie par modèle

_MODEL_REASONING_EFFORT = {
    # Le banc DEMA a mesuré medium comme seul niveau fiable sur tous les rôles :
    # high/max augmentent coût/latence et ont renvoyé des sorties vides au plan.
    GPT56_LUNA: "medium",
    GPT56_TERRA: "medium",
    GPT56_SOL: "medium",
}


def _openrouter_failure_hint(exc: Exception) -> str:
    """Return a safe, actionable message for a failed OpenRouter request.

    The raw provider response may contain implementation details and is not useful to
    a non-technical user.  Keep the known classes explicit so a bad local API key is
    not presented as an unexplained empty generation.
    """
    status = getattr(exc, "code", None)
    if status in (401, 403):
        return (f"authentification OpenRouter refusée (HTTP {status}) : vérifiez "
                "OPENROUTER_API_KEY dans le fichier .env")
    if status == 429:
        return "OpenRouter limite temporairement les requêtes : réessayez dans un instant"
    if status and 500 <= status < 600:
        return f"OpenRouter est indisponible temporairement (HTTP {status})"
    if isinstance(exc, TimeoutError):
        return "OpenRouter n'a pas répondu avant le délai d'attente"
    return "OpenRouter n'a pas pu générer de réponse"


def _meta_failure_hint(exc: Exception) -> str:
    """Return an actionable, secret-free message for a failed Meta Model API call."""
    status = getattr(exc, "code", None)
    if status in (401, 403):
        return (f"authentification Meta Model API refusée (HTTP {status}) : vérifiez "
                "MODEL_API_KEY dans le fichier .env")
    if status == 429:
        return "Meta Model API limite temporairement les requêtes : réessayez dans un instant"
    if status and 500 <= status < 600:
        return f"Meta Model API est indisponible temporairement (HTTP {status})"
    if isinstance(exc, TimeoutError):
        return "Meta Model API n'a pas répondu avant le délai d'attente"
    return "Meta Model API n'a pas pu générer de réponse"


def _or_call(prompt: str, model: str, on_usage=None, on_tick=None, on_error=None,
             should_cancel=None, max_attempts: int = 3) -> str:
    """Appel fournisseur DIRECT en STREAMING. Pourquoi : (1) un gros workflow (30-40
    nœuds) prend 3-6 min de génération LÉGITIME — un plafond de durée totale la tuait ;
    en streaming on ne coupe que sur l'INACTIVITÉ (60 s sans un octet = vrai blocage,
    le timeout socket s'applique à chaque lecture) + garde-fou absolu 420 s. (2) on voit
    les jetons arriver -> progression réelle côté client. `on_tick(n_chars)` optionnel."""
    import ssl
    import urllib.request
    is_meta = model == MUSE_CONTRIBUTOR
    key_name = "MODEL_API_KEY" if is_meta else "OPENROUTER_API_KEY"
    key = os.environ.get(key_name, "")
    if not key:
        msg = f"clé {key_name} absente du fichier .env"
        if on_error:
            try:
                on_error(msg)
            except Exception:  # noqa: BLE001
                pass
        return ""
    endpoint = ("https://api.meta.ai/v1/chat/completions" if is_meta else
                "https://openrouter.ai/api/v1/chat/completions")
    token_field = "max_completion_tokens" if is_meta else "max_tokens"
    body = json.dumps({"model": model,
                       token_field: _OR_MAX_OUT.get(model, 16000),
                       # le flag anti-thinking n'existe QUE pour DeepSeek : Moonshot
                       # (Kimi) le refuse en 400 -> « le moteur n'a rien produit »
                       # en boucle (vu en réel sur le build Pilotage, 17/07)
                       **({"reasoning": {
                              "effort": _MODEL_REASONING_EFFORT[model],
                          }} if model in _MODEL_REASONING_EFFORT else
                          ({"reasoning": {"enabled": False}}
                           if "deepseek" in model else {})),
                       "stream": True,
                       "stream_options": {"include_usage": True},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    last_error = ""
    for att in range(max(1, min(3, int(max_attempts or 1)))):
        if should_cancel and should_cancel():
            return ""
        text, usage, t0 = [], None, time.time()
        response_open = False

        def _report_partial_usage() -> None:
            if not on_usage or not response_open:
                return
            out_chars = sum(len(chunk) for chunk in text)
            try:
                # Le provider ne livre l'usage exact qu'au [DONE]. En cas d'arrêt,
                # l'estimation conserve quand même le coût déjà engagé, retry compris.
                on_usage(model, len(prompt) // 4, out_chars // 4)
            except Exception:  # noqa: BLE001
                pass

        try:
            req = urllib.request.Request(
                endpoint, data=body,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(
                    req, timeout=60, context=_verified_tls_context()) as r:
                response_open = True
                nchars = 0
                for line in r:                       # timeout=60 par LECTURE = inactivité
                    if should_cancel and should_cancel():
                        _report_partial_usage()
                        # A complete JSON can already be present even when the provider
                        # delays its final [DONE]/usage frame.  Return what was received
                        # so the caller can parse it instead of manufacturing a zero-node
                        # failure after paying for the generation.
                        return "".join(text)
                    if time.time() - t0 > 900:   # flux VIVANT mais lent: un mega workflow (25k car.) depasse 420s (vu en reel, 3 moteurs tronques en plein JSON)
                        raise TimeoutError("génération > 420 s (garde-fou absolu)")
                    if not line.startswith(b"data: "):
                        continue
                    payload = line[6:].strip()
                    if payload == b"[DONE]":
                        break
                    try:
                        ch = json.loads(payload)
                    except Exception:  # noqa: BLE001
                        continue
                    if ch.get("usage"):
                        usage = ch["usage"]
                    for c in ch.get("choices") or []:
                        delta = (c.get("delta") or {}).get("content") or ""
                        if delta:
                            text.append(delta)
                            nchars += len(delta)
                            if on_tick and nchars % 4000 < len(delta):
                                try:
                                    on_tick(nchars)
                                except Exception:  # noqa: BLE001
                                    pass
            out = "".join(text)
            if not out.strip():
                raise ValueError("réponse vide")
            if on_usage:
                u = usage or {}
                try:
                    on_usage(model, int(u.get("prompt_tokens", 0) or 0),
                             int(u.get("completion_tokens", 0) or len(out) // 4))
                except Exception:  # noqa: BLE001
                    pass
            return out
        except Exception as exc:  # noqa: BLE001
            if should_cancel and should_cancel():
                _report_partial_usage()
                return ""
            _report_partial_usage()
            last_error = (_meta_failure_hint(exc) if is_meta else
                          _openrouter_failure_hint(exc))
            time.sleep(3 * (att + 1))
    if on_error:
        try:
            on_error(last_error or "le fournisseur n'a pas pu générer de réponse")
        except Exception:  # noqa: BLE001
            pass
    return ""


_LLM_CALL_CONTEXT = threading.local()


def _llm_context_cancelled(context: dict) -> bool:
    """Return whether a bounded paid request must stop before another provider call."""
    state = context.get("state") or {}
    if state.get("cancel"):
        return True
    deadline = float(context.get("deadline") or 0)
    if deadline and time.time() >= deadline:
        state["cancel"] = True
        state.setdefault("error", "temps imparti atteint")
        return True
    return False


def _gen_capped(prompt: str, model: str, on_usage=None, cap: float = 150,
                on_tick=None, on_error=None, should_cancel=None,
                max_attempts: int = 3) -> str:
    """Appel LLM borné. Le vrai anti-blocage est DANS _or_call (streaming : 60 s
    d'inactivité = coupé, 420 s absolu) ; ce wrapper reste le filet ultime (thread
    daemon) et le plafond des petits appels (intake, micro-fix) qui n'ont aucune
    raison de durer."""
    context = getattr(_LLM_CALL_CONTEXT, "value", None)
    if isinstance(context, dict):
        if _llm_context_cancelled(context):
            return ""
        if int(context.get("calls") or 0) >= int(context.get("max_calls") or 1):
            state = context.get("state") or {}
            state["cancel"] = True
            state.setdefault("error", "plafond d'appels atteint")
            return ""
        context["calls"] = int(context.get("calls") or 0) + 1
        deadline = float(context.get("deadline") or 0)
        if deadline:
            cap = min(float(cap), max(0.0, deadline - time.time()))
        if cap <= 0:
            _llm_context_cancelled(context)
            return ""
        if on_usage is None and context.get("meter") is not None:
            on_usage = context["meter"].usage(
                str(context.get("phase") or "gen"),
                str(context.get("role") or "synchronous_request"),
            )
        original_cancel = should_cancel

        def _bounded_cancel() -> bool:
            return bool(original_cancel and original_cancel()) \
                or _llm_context_cancelled(context)

        should_cancel = _bounded_cancel
        max_attempts = min(int(max_attempts or 1),
                           int(context.get("max_attempts") or 1))

    box: dict = {}
    local_stop = threading.Event()

    def _cancelled() -> bool:
        return local_stop.is_set() or bool(should_cancel and should_cancel())

    def _do():
        try:
            box["raw"] = _or_call(
                prompt,
                model,
                on_usage=on_usage,
                on_tick=on_tick,
                on_error=on_error,
                should_cancel=_cancelled,
                max_attempts=max_attempts,
            )
        except Exception as e:  # noqa: BLE001
            box["err"] = str(e)
    th = threading.Thread(target=_do, daemon=True)
    th.start()
    # Un join court permet au drapeau coopératif d'être vu sans abandonner un thread
    # fournisseur invisible qui continuerait à facturer après la réponse HTTP.
    deadline = time.time() + cap
    while th.is_alive() and time.time() < deadline:
        th.join(min(1.0, max(0.0, deadline - time.time())))
        if should_cancel and should_cancel():
            local_stop.set()
            th.join(2.0)
            break
    if th.is_alive():
        local_stop.set()
        # La socket a un timeout de lecture de 60 s. On attend sa fermeture pour que
        # le coût partiel soit compté et que le préfixe analysable soit récupéré avant
        # d'autoriser un nouvel essai auprès d'un fournisseur indépendant.
        th.join(65.0)
        if on_error:
            try:
                on_error("la génération du fournisseur a dépassé le délai d'attente")
            except Exception:  # noqa: BLE001
                pass
        return box.get("raw", "") or ""
    return box.get("raw", "") or ""

# ═══════════════ Garde anti-abus (CRITIQUE avant toute mise en ligne) ═══════════════
# Chaque appel LLM coûte de l'argent : sans limite, un endpoint public de génération
# laisse n'importe qui vider le budget OpenRouter. On limite par IP (fenêtre glissante)
# et on plafonne la dépense GLOBALE du jour, quoi qu'il arrive.
_RATE_LOG: dict[str, list] = {}      # ip -> timestamps des appels coûteux
_DAILY = {"day": 0, "count": 0}      # compteur global journalier
RATE_PER_IP_HOUR = 30                # appels coûteux max / heure / IP
DAILY_CAP = 600                      # plafond GLOBAL d'appels coûteux / jour (borne la dépense)
MAX_BODY_BYTES = 200_000             # rejette les corps de requête énormes (tokens = argent)
# endpoints qui déclenchent un appel LLM (donc un coût) — les seuls à limiter
_EXPENSIVE = {"/api/build", "/api/modify", "/api/repair", "/api/questions", "/api/plan",
              "/api/connectors", "/api/source-check", "/api/modify-questions",
              "/api/export-make", "/api/make-deploy", "/api/substance-check",
              "/api/verify-source-key", "/api/transcribe",
              "/api/automations/managed/plan"}


def _rate_check(ip: str) -> tuple[bool, str]:
    """Autorise ou non un appel coûteux. Fenêtre glissante 1h par IP + plafond global/jour.
    Exemption CAMPAGNE : en local uniquement ET si FLUXO_CAMPAIGN=1 (durcissement de masse,
    le plafond en euros du script fait alors office de garde-fou)."""
    import time
    if ip in ("127.0.0.1", "::1"):
        if os.environ.get("FLUXO_CAMPAIGN") == "1":
            return True, ""
        # drapeau disque : les scripts de campagne (autre processus que le serveur)
        # posent /opt/fluxo/.campaign_on ; expire en 12h pour ne pas rester ouvert.
        try:
            _f = pathlib.Path(__file__).parent.parent / ".campaign_on"
            if _f.exists() and time.time() - _f.stat().st_mtime < 12 * 3600:
                return True, ""
        except Exception:  # noqa: BLE001
            pass
    now = time.time()
    day = int(now // 86400)
    if _DAILY["day"] != day:
        _DAILY["day"] = day
        _DAILY["count"] = 0
    if _DAILY["count"] >= DAILY_CAP:
        return False, "Capacité du jour atteinte. Réessayez demain."
    recent = [t for t in _RATE_LOG.get(ip, []) if now - t < 3600]
    if len(recent) >= RATE_PER_IP_HOUR:
        return False, "Trop de demandes sur la dernière heure. Réessayez un peu plus tard."
    recent.append(now)
    _RATE_LOG[ip] = recent
    _DAILY["count"] += 1
    # nettoyage mémoire léger : purge des IP inactives
    if len(_RATE_LOG) > 5000:
        for k in [k for k, v in _RATE_LOG.items() if not any(now - t < 3600 for t in v)]:
            _RATE_LOG.pop(k, None)
    return True, ""


# ═══════════════ Dictée vocale (Whisper) — /api/transcribe ═══════════════
# API AUDIO distincte de la cascade texte : le front envoie l'audio BRUT (webm/opus ou
# mp4), on le relaie à un fournisseur Whisper. Appel PAYANT : il doit franchir à la
# fois le rate-limit et le ledger de crédits serveur avant tout appel fournisseur.
def _audio_ext_mime(content_type: str) -> tuple[str, str]:
    """(extension, mime) d'après le Content-Type du front. Whisper détecte le format par
    le nom de fichier, donc on lui donne la bonne extension."""
    ct = (content_type or "").lower()
    if "mp4" in ct or "m4a" in ct:
        return "mp4", "audio/mp4"
    if "ogg" in ct:
        return "ogg", "audio/ogg"
    if "wav" in ct:
        return "wav", "audio/wav"
    if "mpeg" in ct or "mp3" in ct:
        return "mp3", "audio/mpeg"
    return "webm", "audio/webm"        # défaut : Chrome/Firefox/Edge (audio/webm;opus)


def _multipart_audio(audio: bytes, content_type: str, lang: str,
                     model: str = "whisper-1") -> tuple[bytes, str]:
    """Corps multipart/form-data (fichier + model + language) pour l'API audio OpenAI.
    Pur et testable : renvoie (corps, valeur d'en-tête Content-Type). La frontière inclut
    un aléa + un hash de l'audio pour ne jamais entrer en collision avec les octets bruts."""
    import hashlib
    ext, mime = _audio_ext_mime(content_type)
    boundary = "----fluxo" + hashlib.sha1(audio[:2048] + os.urandom(8)).hexdigest()

    def _field(name, value):
        return (f"--{boundary}\r\nContent-Disposition: form-data; "
                f"name=\"{name}\"\r\n\r\n{value}\r\n").encode()

    body = _field("model", model) + _field("language", lang)
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"audio.{ext}\"\r\nContent-Type: {mime}\r\n\r\n").encode()
    body += audio + b"\r\n" + f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def _transcribe(audio: bytes, content_type: str, lang: str) -> tuple:
    """Transcrit l'audio brut via un fournisseur Whisper compatible OpenAI. PRÉFÈRE Groq
    (gratuit, rapide, clé GROQ_API_KEY) puis OpenAI (OPENAI_API_KEY). Renvoie (texte, None)
    ou (None, message d'erreur). Clés lues dans l'env, jamais en dur."""
    import ssl
    import urllib.error
    import urllib.request
    groq = os.environ.get("GROQ_API_KEY", "")
    openai = os.environ.get("OPENAI_API_KEY", "")
    if groq:
        base, key, model = "https://api.groq.com/openai/v1", groq, "whisper-large-v3-turbo"
    elif openai:
        base, key, model = "https://api.openai.com/v1", openai, "whisper-1"
    else:
        return None, ("transcription indisponible : aucune clé configurée sur le serveur "
                      "(GROQ_API_KEY ou OPENAI_API_KEY)")
    body, ct_header = _multipart_audio(audio, content_type, lang, model=model)
    req = urllib.request.Request(
        f"{base}/audio/transcriptions", data=body, method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": ct_header})
    try:
        raw = urllib.request.urlopen(
            req, timeout=60, context=ssl.create_default_context()).read()
        txt = (json.loads(raw or b"{}").get("text") or "").strip()
        return (txt, None) if txt else (None, "transcription vide")
    except urllib.error.HTTPError as e:
        try:
            emsg = json.loads(e.read() or b"{}").get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            emsg = ""
        return None, f"OpenAI {e.code} : {emsg[:120] or 'erreur audio'}"
    except Exception as e:  # noqa: BLE001
        return None, f"échec transcription : {str(e)[:120]}"


def _ctx(body: dict) -> str:
    """Assemble le profil d'activité + la demande pour donner du contexte au modèle."""
    prof = body.get("profile") or {}
    parts = []
    if prof:
        lab = {"secteur": "Secteur", "taille": "Taille", "outils": "Outils utilisés",
               "sensible": "Données sensibles"}
        ctx = "; ".join(f"{lab.get(k, k)}: {v}" for k, v in prof.items() if v)
        if ctx:
            parts.append("CONTEXTE DE L'ENTREPRISE: " + ctx)
    parts.append(body.get("ask", ""))
    resource_context = resource_prompt_context(body.get("resources") or ())
    if resource_context:
        parts.append(resource_context)
    defaults = intake_default_context(body.get("ask") or "")
    if defaults:
        parts.append(defaults)
    return "\n".join(parts)


def _eta(text: str) -> str:
    """Temps de branchement estimé, lisible."""
    n = text.lower().count("apikey") + text.lower().count("clé")
    oauth = text.lower().count("oauth") + text.lower().count("autoris")
    mins = max(3, oauth * 1 + n * 2)
    return f"environ {mins} minutes"


def extract_json_array(raw: str):
    import re
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return []


def _is_private_host(host: str) -> bool:
    """Bloque localhost / IP privées / métadonnées cloud (anti-SSRF)."""
    import ipaddress
    import socket
    h = (host or "").lower()
    if h in ("localhost", "metadata.google.internal") or h.endswith(".local"):
        return True
    try:
        for res in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(res[4][0])
            if (ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_multicast):
                return True
    except Exception:  # noqa: BLE001
        return True  # non résolu -> on ne probe pas
    return False


def probe_url(url: str, extra_headers: dict | None = None) -> dict:
    """Appelle RÉELLEMENT l'URL proposée pour prouver qu'une vraie source existe.
    Renvoie {reachable, status, is_json, needs_auth, fields}. GET seul, court,
    lecture plafonnée, aucune donnée envoyée. `extra_headers` : auth optionnelle."""
    import ssl
    import urllib.request
    from urllib.parse import urlparse
    u = url.strip()
    if not u.lower().startswith(("http://", "https://")):
        return {"reachable": False, "status": 0}
    host = urlparse(u).hostname or ""
    if _is_private_host(host):
        return {"reachable": False, "status": 0, "blocked": True}
    headers = {"User-Agent": "Fluxo-source-check/1.0", "Accept": "application/json,*/*"}
    headers.update(extra_headers or {})
    req = urllib.request.Request(u, method="GET", headers=headers)
    ctx = _verified_tls_context()
    try:
        with urllib.request.urlopen(req, timeout=6, context=ctx) as r:
            raw = r.read(100_000).decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        # l'endpoint RÉPOND (400/401/403 = existe mais besoin de clé/params)
        return {"reachable": True, "status": e.code, "is_json": False,
                "needs_auth": e.code in (401, 403), "fields": []}
    except Exception:  # noqa: BLE001
        return {"reachable": False, "status": 0}
    import re as _re
    fields, is_json, is_feed = [], False, False
    count, sample = None, ""
    try:
        data = json.loads(raw)
        is_json = True
        if isinstance(data, list):
            count = len(data)
            first = data[0] if data else None
        elif isinstance(data, dict):
            # déballer les réponses ENVELOPPÉES (OpenDataSoft: {total_count, results:[...]},
            # ou {data:[...]}, {records:[...]}) pour voir les VRAIS champs, pas l'enveloppe
            recs = next((data[k] for k in ("results", "records", "data", "features")
                         if isinstance(data.get(k), list)), None)
            if recs is not None:
                count = data.get("total_count", data.get("total", len(recs)))
                first = recs[0] if recs else None
                if isinstance(first, dict) and isinstance(first.get("fields"), dict):
                    first = first["fields"]   # ODS v1 emballe encore dans .fields
            else:
                first, count = data, (1 if data else 0)
        else:
            first, count = None, 0
        if isinstance(first, dict):
            fields = list(first.keys())[:60]   # objets larges (ex GitHub ~100 clés)
            sample = "; ".join(f"{k}: {str(first[k])[:40]}"
                               for k in list(first.keys())[:3])
    except Exception:  # noqa: BLE001
        low = raw.lstrip()[:400].lower()
        if (low.startswith("<?xml") or "<rss" in low or "<feed" in low
                or "<channel" in low):
            is_feed = True   # flux RSS / Atom / XML = source de données valide
            items = _re.findall(r"<(?:item|entry)>(.*?)</(?:item|entry)>", raw, _re.S)
            count = len(items)
            if items:
                fields = list(dict.fromkeys(
                    _re.findall(r"<([a-zA-Z][\w:]*)[ >]", items[0])))[:12]
                ti = _re.search(r"<title[^>]*>(.*?)</title>", items[0], _re.S)
                if ti:
                    sample = _re.sub(r"<!\[CDATA\[|\]\]>", "", ti.group(1)).strip()[:80]
    return {"reachable": True, "status": status, "is_json": is_json,
            "is_feed": is_feed, "needs_auth": False, "fields": fields,
            "count": count, "sample": sample}


def _get_json(url: str, timeout: int = 8):
    import ssl
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Fluxo/1.0", "Accept": "application/json"})
        raw = urllib.request.urlopen(
            req, timeout=timeout, context=_verified_tls_context()
        ).read(300_000).decode("utf-8", "replace")
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return None


_ODS_STOP = {
    "donnees", "donnee", "données", "donnée", "data", "temps", "reel", "réel", "liste",
    "des", "les", "une", "par", "pour", "avec", "dans", "son", "ses", "the", "and", "aux",
    "sur", "est", "tout", "toutes", "tous", "annee", "année", "annees", "années", "derniere",
    "dernieres", "dernières", "recupere", "récupère", "officiel", "officielle", "france",
    "francaise", "française", "francais", "français", "info", "infos", "mesure", "mesures"}


def _ods_tokens(s: str) -> list:
    import re
    return [w for w in re.sub(r"[^0-9A-Za-zÀ-ÿ ]", " ", s).lower().split()
            if len(w) >= 3 and w not in _ODS_STOP]


def _ods_pick(need: str, shortlist: list) -> str | None:
    """Parmi des datasets qui renvoient TOUS de la vraie donnée (vérifié par le code),
    l'IA choisit celui dont le sujet correspond le mieux au besoin. Zéro hallucination :
    le choix est CONTRAINT à une liste réelle et pré-vérifiée."""
    lst = "\n".join(f"- {did} : {title} ({total} enregistrements)"
                    for did, title, total, _ in shortlist)
    prompt = ("Voici des jeux de données publics qui renvoient TOUS de vraies données. "
              "Choisis celui qui correspond le MIEUX au besoin. Réponds UNIQUEMENT avec "
              "l'identifiant exact (la partie avant ' : '), rien d'autre.\n\n"
              f"BESOIN: {need}\n\nJEUX DE DONNÉES:\n{lst}\n\nIDENTIFIANT:")
    try:
        raw = _gen_capped(prompt, FLASH, cap=90)
    except Exception:  # noqa: BLE001
        return None
    raw = raw or ""
    # on ne retient qu'un id réellement présent dans la shortlist (le plus long match)
    hits = sorted((did for did, *_ in shortlist if did in raw), key=len, reverse=True)
    return hits[0] if hits else None


def _ods_discover(url: str, need: str) -> str | None:
    """Portail OpenDataSoft : trouve le VRAI dataset via le CATALOGUE (comme un humain
    le ferait) au lieu de deviner son id. AGNOSTIQUE AU SUJET : on score chaque dataset
    candidat par sa correspondance avec les MOTS DE LA DEMANDE (titre + id + vrais
    champs), et on ne valide que s'il renvoie vraiment de la donnée. Marche pour la
    finance des communes comme pour Vélib, la qualité de l'air, la culture, etc."""
    import re
    import urllib.parse
    m = re.match(r"(https?://[^/]+)/api/explore/v2\.1/", url)
    if not m:
        return None
    base = m.group(1) + "/api/explore/v2.1"
    bad = re.search(r"/datasets/([^/?]+)", url)
    hint = bad.group(1).replace("-", " ") if bad else ""
    kw = list(dict.fromkeys(_ods_tokens(need) + _ods_tokens(hint)))
    if not kw:
        return None
    # candidats : recherches COURTES ciblées (une phrase longue matche 0) + catalogue complet
    cands = {}
    for q in dict.fromkeys([hint.strip(), " ".join(kw[:2])] + kw[:3]):
        if not q:
            continue
        cat = _get_json(f"{base}/catalog/datasets?where=search(%22{urllib.parse.quote(q)}%22)&limit=20")
        for r in (cat or {}).get("results", []):
            did = r.get("dataset_id")
            if did:
                cands.setdefault(did, ((r.get("metas") or {}).get("default") or {}).get("title") or "")
    full = _get_json(f"{base}/catalog/datasets?limit=100")   # petits portails : la recherche rate parfois la cible
    for r in (full or {}).get("results", []):
        did = r.get("dataset_id")
        if did:
            cands.setdefault(did, ((r.get("metas") or {}).get("default") or {}).get("title") or "")

    def yr(d):
        return max((int(y) for y in re.findall(r"20\d\d", d)), default=0)

    def tscore(did, title):   # correspondance du besoin dans le titre + l'id
        text = (did.replace("-", " ") + " " + title).lower()
        return sum(1 for w in kw if w in text)

    # mots signalant un dataset MÉTADONNÉE (générique, tous sujets) -> déprioritisé
    META = ("disponibilit", "methodolog", "méthodolog", "documentation", "referentiel",
            "référentiel", "dictionnaire", "schema", "schéma", "liste des champs")
    ranked = sorted(cands.items(), key=lambda it: (tscore(*it), yr(it[0])), reverse=True)
    # shortlist : candidats pertinents qui renvoient VRAIMENT de la donnée (vérifié par le code)
    shortlist = []
    for did, title in ranked[:12]:
        if tscore(did, title) == 0:
            break
        if len(shortlist) >= 8:
            break
        j = _get_json(f"{base}/catalog/datasets/{did}/records?limit=1") or {}
        recs = j.get("results") or []
        if not recs:
            continue
        total = j.get("total_count") or len(recs)
        is_meta = any(x in (did + " " + title).lower() for x in META)
        shortlist.append((did, title, total, is_meta))
    if not shortlist:
        return None
    # ordre de repli : données réelles (pas métadonnée) et jeux riches d'abord
    shortlist.sort(key=lambda s: (not s[3], s[2]), reverse=True)
    did = shortlist[0][0]
    if len(shortlist) > 1:            # le CODE a prouvé qu'ils renvoient des données ;
        did = _ods_pick(need, shortlist) or did   # l'IA choisit le meilleur match (choix contraint)
    return f"{base}/catalog/datasets/{did}/records"


def _probe_with_key(url: str, key: str) -> dict:
    """Sonde une source qui exige une CLÉ en essayant les styles d'auth COURANTS, et
    renvoie la vraie forme via le premier qui marche + le style détecté (pour
    configurer le node ensuite). « Vérifier, pas deviner » appliqué à l'authentification."""
    key = (key or "").strip()
    if not key:
        return {"reachable": False, "ok": False}
    def q(u, k):
        return f"{u}{'&' if '?' in u else '?'}{k}={key}"
    styles = [
        ("headerBearer", url, {"Authorization": f"Bearer {key}"}),
        ("headerApiKey", url, {"X-API-Key": key}),
        ("headerApikey", url, {"apikey": key}),
        ("headerAuthorization", url, {"Authorization": key}),
        ("queryApikey", q(url, "apikey"), None),
        ("queryApiKey", q(url, "api_key"), None),
        ("queryKey", q(url, "key"), None),
        ("queryToken", q(url, "token"), None),
        ("queryAccessKey", q(url, "access_key"), None),
    ]
    for name, u, hdr in styles:
        pr = probe_url(u, hdr)
        if pr.get("reachable") and (pr.get("is_json") or pr.get("is_feed")) and pr.get("count") != 0:
            return {**pr, "ok": True, "auth_style": name, "tested_url": u}
    return {"reachable": False, "ok": False, "auth_style": None}


def assess_scrape(page_url: str) -> dict:
    """La page est-elle scrapable naïvement (contenu dans le HTML) ou protégée
    (anti-bot / rendue en JavaScript) ? Honnête : dit 'hard' quand un scraper
    simple échouerait, pour ne pas livrer un squelette qui renverra du vide."""
    import re
    import ssl
    import urllib.request
    from urllib.parse import urlparse
    u = (page_url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return {"viable": None}
    if _is_private_host(urlparse(u).hostname or ""):
        return {"viable": None}
    req = urllib.request.Request(u, method="GET", headers={
        "User-Agent": "Mozilla/5.0 (compatible; FluxoBot/1.0)",
        "Accept": "text/html,application/xhtml+xml,*/*"})
    try:
        with urllib.request.urlopen(
                req, timeout=8, context=_verified_tls_context()) as r:
            body = r.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429, 503):
            return {"viable": "hard", "page_url": u,
                    "why": f"page protégée (HTTP {e.code}, anti-bot ou connexion requise)"}
        return {"viable": None, "page_url": u, "why": f"HTTP {e.code}"}
    except Exception:  # noqa: BLE001
        return {"viable": None, "page_url": u, "why": "page injoignable"}
    low = body.lower()
    blockers = ["just a moment", "cloudflare", "captcha", "cf-challenge",
                "enable javascript", "please enable js", "access denied",
                "request unsuccessful", "are you a robot", "datadome"]
    if any(b in low for b in blockers):
        return {"viable": "hard", "page_url": u,
                "why": "protection anti-bot ou contenu chargé en JavaScript"}
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", body, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 3000:
        return {"viable": "maybe", "page_url": u,
                "why": "page lisible côté serveur, scraping possible mais fragile"}
    return {"viable": "hard", "page_url": u,
            "why": "page quasi vide sans JavaScript (données chargées dynamiquement)"}


def _classify_probe(pr: dict, url: str) -> str:
    """Statut d'une source à partir du résultat de sondage."""
    if pr.get("reachable") and (pr.get("is_json") or pr.get("is_feed")):
        return "ok"       # renvoie de vraies données (JSON ou flux RSS/XML)
    if pr.get("reachable") and (pr.get("needs_auth")
                                or pr.get("status", 0) in (400, 405)):
        return "auth"     # l'endpoint existe mais clé/paramètres requis
    return "unverified" if url else "none"


def _repair_source_url(need: str, bad_url: str, status: int) -> str | None:
    """L'URL proposée n'a pas renvoyé de données : on demande au modèle UNE URL
    corrigée et fonctionnelle (au lieu d'abandonner après un seul essai). Utile pour
    les portails open data où l'id de dataset exact est facile à rater."""
    import re
    prompt = (
        "Une URL d'API publique proposée n'a PAS renvoyé de données (échec). Donne UNE "
        "seule URL CORRIGÉE, exacte et fonctionnelle, pour ce besoin, une vraie API "
        "publique SANS clé qui renvoie du JSON. Pour les portails open data français "
        "(data.gouv.fr, data.ofgl.fr, data.economie.gouv.fr, tout portail OpenDataSoft), "
        "utilise EXACTEMENT le format "
        "/api/explore/v2.1/catalog/datasets/<identifiant-dataset-exact>/records?where=... "
        "avec un vrai identifiant de dataset et une vraie valeur de filtre (pas un code "
        "placeholder). Réponds UNIQUEMENT avec l'URL, rien d'autre.\n\n"
        f"BESOIN: {need}\nURL EN ÉCHEC (HTTP {status}): {bad_url}\nURL CORRIGÉE:")
    try:
        raw = _gen_capped(prompt, FLASH, cap=90)
    except Exception:  # noqa: BLE001
        return None
    m = re.search(r"https?://\S+", raw or "")
    return m.group(0).rstrip('.,)"\'' + "`") if m else None


_KEYLESS_INTENTS = [
    (("météo", "meteo", "weather", "prévision", "prevision", "climat"),
     "https://api.open-meteo.com/v1/forecast?latitude=48.85&longitude=2.35&daily=temperature_2m_max,temperature_2m_min,precipitation_sum&forecast_days=3&timezone=Europe/Paris",
     "météo/prévisions (open-meteo, sans clé)"),
    (("actualité", "actualite", "actu ", "news", "nouvelle", "veille"),
     "https://news.google.com/rss/search?q=actualite&hl=fr&gl=FR",
     "actualités (Google News RSS, sans clé)"),
    (("bitcoin", "ethereum", "crypto", "coingecko"),
     "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum&vs_currencies=eur",
     "cours crypto (CoinGecko, sans clé)"),
    (("foot", "football", "ligue 1", "soccer"),
     "https://site.api.espn.com/apis/site/v2/sports/soccer/fra.1/scoreboard",
     "résultats foot (ESPN, sans clé)"),
    (("livre", "book", "roman", "ouvrage", "bibliograph"),
     "https://openlibrary.org/search.json?q=livre&limit=10",
     "livres (OpenLibrary, sans clé)"),
    (("change", "devise", "conversion", "taux de change"),
     "https://api.frankfurter.app/latest?from=EUR&to=USD,GBP,JPY",
     "change/devises (Frankfurter, sans clé)"),
    (("article scientifique", "publication scientifique", "recherche scientifique", "arxiv"),
     "https://api.crossref.org/works?query=science&rows=5",
     "articles scientifiques (CrossRef, sans clé)"),
    (("station spatiale", "iss"),
     "http://api.open-notify.org/iss-now.json", "position ISS (open-notify, sans clé)"),
]


def _keyless_rescue(need: str):
    """Si un besoin correspond à une source GRATUITE vérifiée du catalogue, la renvoie
    (probée) pour REMPLACER une source à clé/non-confirmée. Déterministe -> le keyless
    gagne, on ne dépend plus du hasard du modèle."""
    low = (need or "").lower()
    for kws, url, label in _KEYLESS_INTENTS:
        if any(k in low for k in kws):
            pr = probe_url(url)
            if pr.get("reachable") and (pr.get("is_json") or pr.get("is_feed")):
                return url, pr, label
    return None, None, None


def source_check(ask: str, answers: str) -> list:
    """Reality-check des sources : le modèle propose, LE CODE vérifie en appelant.
    Classe chaque source: ok (renvoie de la vraie donnée) / auth (existe, clé/params
    requis) / unverified (proposée mais non confirmée) / none (pas d'API).
    Si une source n'est pas confirmée, on tente UNE correction d'URL et on re-teste."""
    raw = _gen_capped(SOURCE_PROMPT.format(ask=ask, answers=answers), FLASH, cap=90)
    out = []
    for it in extract_json_array(raw):
        if not isinstance(it, dict):
            continue
        need = (it.get("need") or "").strip()
        url = (it.get("url") or "").strip()
        page_url = (it.get("page_url") or "").strip()
        note = (it.get("note") or "").strip()
        if not need:
            continue
        pr = probe_url(url) if url else {"reachable": False, "status": 0}
        status = _classify_probe(pr, url)
        # non confirmée mais une URL était proposée -> on corrige et on re-teste :
        # 1) portail OpenDataSoft -> on cherche le vrai dataset dans le catalogue
        # 2) sinon -> on demande au modèle une URL corrigée
        if status == "unverified" and url:
            fixed = _ods_discover(url, need) if "/api/explore/" in url else None
            if not fixed:
                cand = _repair_source_url(need, url, pr.get("status", 0))
                if cand:
                    prc = probe_url(cand)
                    if _classify_probe(prc, cand) in ("ok", "auth"):
                        fixed = cand
                    elif "/api/explore/" in cand:   # URL corrigée ODS mais ratée -> découverte
                        fixed = _ods_discover(cand, need)
            if fixed and fixed != url:
                pr2 = probe_url(fixed)
                st2 = _classify_probe(pr2, fixed)
                if st2 in ("ok", "auth"):
                    url, pr, status = fixed, pr2, st2
        # rattrapage KEYLESS : source à clé / non confirmée -> alternative GRATUITE
        # vérifiée (météo, sport, livres, crypto...) pour que le keyless gagne toujours
        if status in ("auth", "unverified", "none"):
            ku, kpr, klabel = _keyless_rescue(need)
            if ku:
                url, pr, status = ku, kpr, "ok"
                note = f"alternative gratuite sans clé : {klabel}, adaptez la requête au besoin"
        # pas d'API fiable -> le scraping est-il seulement possible ?
        scrape = None
        if status in ("none", "unverified") and page_url:
            scrape = assess_scrape(page_url)
        out.append({"need": need, "url": url, "status": status,
                    "http": pr.get("status", 0), "fields": pr.get("fields") or [],
                    "sample": pr.get("sample") or "", "count": pr.get("count"),
                    "note": note, "scrape": scrape})
    return out[:10]


def _field_refs(wf: dict) -> set:
    """Champs lus dans le code/expressions : $json.X, $json['X'], .json.X."""
    import re
    blob = json.dumps(wf, ensure_ascii=False)
    refs = set()
    for m in re.finditer(r"\$json(?:\.|\[['\"])([a-zA-Z_]\w*)", blob):
        refs.add(m.group(1))
    for m in re.finditer(r"\.json\.([a-zA-Z_]\w*)", blob):
        refs.add(m.group(1))
    return refs


def _field_created(wf: dict, name: str) -> bool:
    """Le champ est-il produit quelque part (donc PAS un champ inventé lu à tort) ?
    Couvre : clé d'objet JS ({champ: / \"champ\":), assignation JS (.champ =),
    et nom d'assignation d'un Set node (\"name\":\"champ\")."""
    import re
    blob = json.dumps(wf, ensure_ascii=False)
    n = re.escape(name)
    return bool(re.search(r'["\']?%s["\']?\s*:' % n, blob)) or \
        bool(re.search(r'\.%s\s*=' % n, blob)) or \
        bool(re.search(r'"name"\s*:\s*["\']%s["\']' % n, blob))


# ── Micro-exécution : lance le VRAI code des nodes Code contre la VRAIE donnée,
#    avec `node`, SANS n8n. La fusion statique + exécution (vérité terrain, léger).
_NODE_HARNESS = r"""
const __INPUT__ = %(items)s;
// on expose les variables n8n via globalThis (pas en const/param) pour que le code
// puisse les redéclarer, ex: `const items = $input.all();` (pattern n8n courant)
globalThis.items = __INPUT__;
globalThis.$input = { all: () => __INPUT__, first: () => __INPUT__[0] || {json:{}},
                      last: () => __INPUT__[__INPUT__.length-1] || {json:{}}, item: __INPUT__[0] || {json:{}} };
globalThis.$json = (__INPUT__[0] && __INPUT__[0].json) || {};
globalThis.$ = () => ({ all: () => __INPUT__, first: () => __INPUT__[0] || {json:{}}, item: __INPUT__[0] || {json:{}} });
globalThis.$now = new Date();
function __run__() {
%(code)s
}
try {
  let out = __run__();
  if (out === undefined || out === null) out = [];
  if (!Array.isArray(out)) out = [out];
  const norm = out.map(it => (it && it.json !== undefined) ? it : {json: it});
  const undef = new Set();
  for (const it of norm) { const j = it.json || {};
    for (const k in j) if (j[k] === undefined) undef.add(k); }
  process.stdout.write(JSON.stringify({ok:true, count: norm.length,
    undef:[...undef], out: norm.slice(0,10)}, (k,v)=> v===undefined ? "‹undefined›" : v));
} catch(e) { process.stdout.write(JSON.stringify({ok:false, error:String((e && e.message) || e)})); }
"""


def _has_node() -> bool:
    import shutil
    return shutil.which("node") is not None


def run_code_node(js: str, items: list, timeout: int = 12) -> dict:
    """Exécute le JS d'un node Code contre de vrais items, via `node`, SANS n8n.
    Renvoie {ran, ok, count, undef[], error, out}. Isolé: tmpfile + timeout.
    NOTE prod: à durcir avec un vrai bac à sable (isolated-vm / conteneur), ici on
    exécute du code généré, acceptable en dev local, pas en multi-tenant."""
    import tempfile
    src = _NODE_HARNESS % {"items": json.dumps(items), "code": js}
    fd, path = tempfile.mkstemp(suffix=".js")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(src)
        p = subprocess.run(["node", path], capture_output=True, text=True, timeout=timeout)
        try:
            r = json.loads(p.stdout or "{}")
        except json.JSONDecodeError:
            return {"ran": True, "ok": False, "error": (p.stderr or "sortie illisible")[:180]}
        r["ran"] = True
        return r
    except FileNotFoundError:
        return {"ran": False, "error": "node introuvable"}
    except subprocess.TimeoutExpired:
        return {"ran": True, "ok": False, "error": f"dépassement ({timeout}s), boucle infinie ?"}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


_BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
# Hôtes derrière une protection anti-robot (Cloudflare…) qui bloquent NOTRE UA de test
# mais que n8n lit très bien une fois déployé (signalé par Léo, 21/07). Un flux vide sur
# ces hôtes n'est PAS un workflow cassé -> statut « blocked / à confirmer », jamais rouge.
_ANTIROBOT_HOSTS = ("reddit.com", "ign.com", "linkedin.com", "x.com", "twitter.com",
                    "instagram.com", "nytimes.com", "facebook.com", "medium.com",
                    "quora.com", "bloomberg.com", "wsj.com", "ft.com", "producthunt.com")


def _antirobot_host(url: str) -> bool:
    """URL sur un hôte connu pour bloquer les User-Agents non-navigateur ? (pur, testable)"""
    from urllib.parse import urlparse
    h = (urlparse(url or "").hostname or "").lower()
    return any(h == d or h.endswith("." + d) for d in _ANTIROBOT_HOSTS)


def _fetch_items(url: str, is_rss: bool) -> list | None:
    """Récupération bornée par un timeout DUR (le .read d'un flux lent peut pendre sans que
    le timeout socket ne se déclenche). Au-delà de _NODE_EXEC_TIMEOUT -> None ; le probe de
    la branche RSS classe alors le nœud « timeout » via _ce_fetch (code -1)."""
    res, timed_out = _run_bounded(lambda: _fetch_items_inner(url, is_rss),
                                  _NODE_EXEC_TIMEOUT)
    return None if timed_out else res


def _fetch_items_inner(url: str, is_rss: bool) -> list | None:
    """Récupère la VRAIE donnée d'une source et la met en items n8n [{json:...}].

    UA NAVIGATEUR + Accept RSS (au lieu de « Fluxo/1.0 ») : beaucoup de flux (Reddit, IGN…)
    sont derrière Cloudflare qui bloque un UA non-navigateur au banc alors que n8n les lit
    en prod. Envoyer un UA réaliste évite le faux « flux illisible » (Léo, 21/07)."""
    import re
    import ssl
    import time
    import urllib.request
    _accept = ("application/rss+xml, application/atom+xml, application/xml, text/xml, "
               "text/html, */*" if is_rss else "application/json, text/xml, */*")
    raw = None
    for attempt in range(3):   # réessai des aléas transitoires (429, 5xx, timeout)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Accept": _accept})
            raw = urllib.request.urlopen(
                req, timeout=10, context=_verified_tls_context()
            ).read(500_000).decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(0.9 * (attempt + 1))
                continue
            return None
        except Exception:  # noqa: BLE001
            if attempt < 2:
                time.sleep(0.9 * (attempt + 1))
                continue
            return None
    if raw is None:
        return None
    # JSON d'abord (sauf si le node est explicitement un flux RSS)
    if not is_rss:
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [{"json": x if isinstance(x, dict) else {"value": x}} for x in data[:20]]
            return [{"json": data}]
        except Exception:  # noqa: BLE001
            pass   # pas du JSON -> peut-être du XML/RSS même via un node httpRequest
    # RSS / Atom / XML, par type OU détecté au contenu (httpRequest vers un flux)
    if not (is_rss or re.search(r"<(?:rss|feed|channel|item|entry)\b", raw[:3000], re.I)):
        return None
    # -> un item par entrée (parse basique, comme le node rssFeedRead)
    def grab(block, tag):
        m = re.search(r"<%s[^>]*>(.*?)</%s>" % (tag, tag), block, re.S)
        v = re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1)).strip() if m else ""
        return re.sub(r"<[^>]+>", "", v)
    out = []
    for it in re.findall(r"<(?:item|entry)>(.*?)</(?:item|entry)>", raw, re.S)[:20]:
        link = grab(it, "link")
        if not link:
            m = re.search(r'<link[^>]*href="([^"]+)"', it)
            link = m.group(1) if m else ""
        out.append({"json": {
            "title": grab(it, "title"), "link": link,
            "description": grab(it, "description") or grab(it, "summary") or grab(it, "content"),
            "pubDate": grab(it, "pubDate") or grab(it, "published") or grab(it, "updated"),
            "content": grab(it, "content") or grab(it, "description")}})
    return out or None


def _linear_code_chain(wf: dict, start: str) -> list:
    """Nodes Code sur le chemin linéaire à partir de `start` (on s'arrête au 1er
    node non-Code : service à compte, IF, etc., hors périmètre de micro-exécution)."""
    conns = wf.get("connections") or {}
    by_name = {n.get("name"): n for n in wf.get("nodes") or []}
    chain, cur, seen = [], start, set()
    while cur and cur not in seen:
        seen.add(cur)
        main = (conns.get(cur) or {}).get("main") or []
        nxt = main[0][0].get("node") if (main and main[0]) else None
        node = by_name.get(nxt) if nxt else None
        if node and (node.get("type", "").lower().endswith(".code")):
            chain.append(node)
            cur = nxt
        else:
            break
    return chain


def _micro_verify(wf: dict) -> list:
    """Exécute pour de vrai les chaînes fetch -> Code contre la donnée réelle."""
    if not _has_node():
        return []
    out = []
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not ("rssfeedread" in t or "httprequest" in t):
            continue
        params = n.get("parameters") or {}
        url = params.get("url")
        url = url.get("value") if isinstance(url, dict) else url
        url = (url or "").strip()
        auth = params.get("authentication") or "none"
        if not url or "{{" in url or "$" in url or auth != "none" or n.get("credentials"):
            continue
        chain = _linear_code_chain(wf, n.get("name"))
        if not chain:
            continue
        items = _fetch_items(url, "rssfeedread" in t)
        if not items:
            continue
        cur = items
        for cnode in chain:
            js = ((cnode.get("parameters") or {}).get("jsCode") or "").strip()
            name = cnode.get("name", "?")
            if not js:
                out.append({"node": name, "status": "empty", "msg": "aucun code à exécuter"})
                break
            r = run_code_node(js, cur)
            if not r.get("ran"):
                break
            if not r.get("ok"):
                out.append({"node": name, "status": "crash",
                            "msg": f"le code plante sur la vraie donnée : {r.get('error', '')}"[:170]})
                break
            if not r.get("count"):
                out.append({"node": name, "status": "empty",
                            "msg": "le code s'exécute mais ne renvoie AUCUN élément (sortie vide)"})
                break
            if r.get("undef"):
                out.append({"node": name, "status": "undefined",
                            "msg": "champ(s) vide(s) à l'exécution, le code lit une donnée absente : "
                                   + ", ".join(r["undef"][:5])})
            else:
                out.append({"node": name, "status": "ok",
                            "msg": f"exécuté sur données réelles : {r['count']} élément(s) produit(s), tous remplis"})
            cur = r.get("out") or cur
    return out


def _enforce_user_values(wf: dict, ask: str, answers: str, log=lambda m: None) -> int:
    """LES VALEURS DE L'UTILISATEUR FONT LOI. Le modèle ignore/invente parfois une
    valeur pourtant donnée (email « random », horaire oublié). Ici, DU CODE (pas un
    prompt) extrait les valeurs concrètes de la demande + des réponses et les IMPOSE
    dans les champs correspondants du workflow. Déterministe."""
    import re
    txt = f"{ask or ''}\n{answers or ''}"
    fixed = 0
    # 1) EMAIL : si l'utilisateur a donné exactement UNE adresse, tout destinataire
    #    d'email doit être cette adresse (vide, inventée ou différente -> corrigée)
    emails = list(dict.fromkeys(re.findall(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", txt)))
    if len(emails) == 1:
        target = emails[0]
        for n in wf.get("nodes") or []:
            t = (n.get("type") or "").lower()
            if not any(k in t for k in ("gmail", "emailsend", "sendemail", "outlook", "smtp")):
                continue
            p = n.setdefault("parameters", {})
            keys = [k for k in ("sendTo", "toEmail", "to", "toRecipients") if k in p] or ["sendTo"]
            for k in keys:
                cur = p.get(k)
                if isinstance(cur, str) and ("{{" in cur or "$" in cur):
                    continue   # expression dynamique -> on ne touche pas
                if not isinstance(cur, str) or cur.strip() != target:
                    p[k] = target
                    fixed += 1
                    log(f"Étape « {n.get('name')} » : destinataire fixé à {target} (votre valeur).")
    # 2) HORAIRE : « à 8h », « 18h30 » -> déclencheur réglé précisément
    m = re.search(r"(?:à|a)\s*(\d{1,2})\s*h(?:\s*(\d{2}))?", txt.lower())
    if m:
        hh, mm = int(m.group(1)), int(m.group(2) or 0)
        if 0 <= hh <= 23:
            for n in wf.get("nodes") or []:
                if "scheduletrigger" not in (n.get("type") or "").lower():
                    continue
                p = n.setdefault("parameters", {})
                iv = ((p.get("rule") or {}).get("interval")) or []
                cur = iv[0] if iv else {}
                if cur.get("triggerAtHour") == hh and cur.get("triggerAtMinute", 0) == mm:
                    continue
                p["rule"] = {"interval": [{"field": "days", "daysInterval": 1,
                                           "triggerAtHour": hh, "triggerAtMinute": mm}]}
                fixed += 1
                log(f"Étape « {n.get('name')} » : horaire réglé sur {hh}h{mm:02d} (votre valeur).")
    # 3) RESSOURCES CLIENT infillables (chat_id Telegram, phoneNumberId WhatsApp…) : le
    #    front les mémorise PAR CLIENT et les passe dans answers (« chat ID Telegram à
    #    utiliser: X »). On les IMPOSE dans le nœud — comme l'email — pour LIVRER un
    #    workflow déjà rempli avec SES valeurs (avant : laissé vide -> « à connecter »).
    #    Le banc les remplace par la ressource dorée sur SA copie ; le fichier livré garde
    #    la valeur du client. Généralisé au-delà de l'email (Léo 21/07 ; front = Telegram).
    _RES_RULES = (
        (r"chat[\s_]*id[^:\n]*t[ée]l[ée]gram[^:\n]*[:=]\s*([-@\w]+)", ".telegram", "chatId"),
        (r"t[ée]l[ée]gram[^:\n]*chat[\s_]*id[^:\n]*[:=]\s*([-@\w]+)", ".telegram", "chatId"),
        (r"phonenumberid[^:\n]*[:=]\s*(\d{6,})", ".whatsapp", "phoneNumberId"),
        (r"recipient[\s_]*phone[^:\n]*[:=]\s*(\+?\d{6,})", ".whatsapp", "recipientPhoneNumber"),
    )
    for pat, ntype, pkey in _RES_RULES:
        mm = re.search(pat, txt, re.I)
        if not mm:
            continue
        val = mm.group(1).strip()
        for n in wf.get("nodes") or []:
            if ntype not in (n.get("type") or "").lower():
                continue
            p = n.setdefault("parameters", {})
            cur = p.get(pkey)
            cur_v = cur.get("value") if isinstance(cur, dict) else cur
            if isinstance(cur_v, str) and ("{{" in cur_v or "$(" in cur_v):
                continue   # expression dynamique -> on ne touche pas
            if str(cur_v or "").strip() == val:
                continue
            p[pkey] = val
            fixed += 1
            log(f"Étape « {n.get('name')} » : {pkey} = {val} (votre valeur, mémorisée).")
    return fixed


_CLIENT_DOMAIN_SERVICES = (
    "shopify", "woocommerce", "wordpress", "prestashop", "magento", "zendesk",
    "salesforce",
)


def _malformed_http_origin(url: object) -> bool:
    """Return whether a literal HTTP URL has a scheme but no host.

    ``https:///admin/...`` looks superficially like an URL to a loose validator, but
    n8n rejects it at runtime.  Keep expressions alone unless they already contain
    this impossible literal prefix; their resolved value is checked during a run.
    """
    value = str(url or "").strip()
    if value.startswith("="):
        value = value[1:].lstrip()
    return bool(re.match(r"^https?://(?:/|$)", value, re.I))


def _needs_client_domain(node: dict) -> bool:
    """Whether a raw HTTP node targets a service whose hostname belongs to the client."""
    text = " ".join((str(node.get("name") or ""),
                     json.dumps(node.get("parameters") or {}, ensure_ascii=False))).lower()
    return any(service in text for service in _CLIENT_DOMAIN_SERVICES)


def _clear_malformed_http_origins(wf: dict) -> int:
    """Remove impossible HTTP origins instead of retrying them or inventing a tenant.

    A Shopify store, a Zendesk workspace or a Salesforce org has no universal domain.
    Clearing the malformed value deliberately leaves an honest configuration gap that
    the setup flow can collect from the customer.
    """
    fixed = 0
    for node in wf.get("nodes") or []:
        if "httprequest" not in (node.get("type") or "").lower():
            continue
        params = node.setdefault("parameters", {})
        value = params.get("url")
        raw = value.get("value") if isinstance(value, dict) else value
        if not _malformed_http_origin(raw):
            continue
        if isinstance(value, dict):
            value["value"] = ""
        else:
            params["url"] = ""
        fixed += 1
    return fixed


def _generation_attempts(model: str) -> int:
    """Keep one expensive full-workflow attempt, then let the ladder escalate.

    A timed-out large response can still consume thousands of tokens. Repeating the
    same provider immediately produced no new evidence in the ecommerce live run,
    whereas the next model is an independent recovery path. Flash remains cheap
    enough to merit its historical second formatting attempt.
    """
    return 2 if model == FLASH else 1


def _generation_cap(deadline: float | None) -> float:
    """Never let one provider call consume the whole adaptive build budget."""
    if deadline is None:
        return 450
    return max(1.0, min(450.0, deadline - time.time()))


def _generation_model_cap(model: str, policy: str,
                          deadline: float | None) -> float:
    """Bound model variance without judging difficulty by wall-clock time.

    The difficulty tier chooses the model. This cap only prevents a chosen provider
    from monopolising the whole build after it has shown no usable artefact. The
    thresholds are over twice the measured p50-like task durations from the local
    screen (Luna medium 46 s, Terra hard 79 s), then the independent ladder takes
    over. Historical policies keep their existing 450 s allowance unchanged.
    """
    base = _generation_cap(deadline)
    if policy not in _ADAPTIVE_POLICIES:
        return base
    if model == GPT56_LUNA:
        return min(base, 90.0)
    if model == GPT56_TERRA:
        return min(base, 180.0)
    if model == MUSE:
        return min(base, 120.0)
    return base


def _autofill_urls(wf: dict, sources: list) -> int:
    """Rebranche les URL de fetch laissées VIDES par la génération, depuis les
    sources DÉJÀ sondées/vérifiées par source_check. Déterministe et sûr : on ne
    pose que des URL réellement testées. Corrige l'aléa 'URL vide' du modèle."""
    import re
    verified = [s for s in (sources or [])
                if s.get("url") and s.get("status") in ("ok", "auth")]
    if not verified:
        return 0
    used, filled = set(), 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not ("rssfeedread" in t or "httprequest" in t):
            continue
        p = n.setdefault("parameters", {})
        url = p.get("url")
        url = url.get("value") if isinstance(url, dict) else url
        if url and str(url).strip() and not _malformed_http_origin(url):
            continue   # déjà remplie -> on ne touche pas
        # meilleure source : recouvrement de mots avec le nom du node, sinon 1re libre
        words = set(re.findall(r"\w+", (n.get("name") or "").lower()))
        cand = next((i for i, s in enumerate(verified) if i not in used
                     and words & set(re.findall(r"\w+", (s.get("need", "") + " "
                                                         + s.get("url", "")).lower()))), None)
        if cand is None:
            cand = next((i for i in range(len(verified)) if i not in used), None)
        if cand is None:
            break
        used.add(cand)
        p["url"] = verified[cand]["url"]
        filled += 1
    return filled


def _carry_context(wf: dict) -> int:
    """PORTAGE DU CONTEXTE (répare une classe de bug que les concurrents ne voient pas).
    Un node httpRequest REMPLACE l'item : en aval, {{ $json.champ }} pointe dans le vide
    si `champ` venait d'un node antérieur (siren, sheetId, driveFolderId...). On réécrit
    ces références en {{ $('Node source').item.json.champ }}, de façon déterministe, en
    retrouvant le node qui produit réellement le champ. Ne touche PAS aux champs fournis
    par le parent direct (là où $json marche déjà)."""
    import json as _j
    import re
    nodes = wf.get("nodes") or []
    conns = wf.get("connections") or {}
    parents: dict[str, list] = {n.get("name"): [] for n in nodes if n.get("name")}
    for src, c in conns.items():
        if src not in parents:
            continue
        for arr in (c.get("main") or []):
            for t in (arr or []):
                if t.get("node") in parents:
                    parents[t["node"]].append(src)
    read_fields = set(re.findall(r"\$json\.([A-Za-z_]\w*)", _j.dumps(wf, ensure_ascii=False)))
    produced: dict[str, set] = {}
    for n in nodes:
        js = (n.get("parameters") or {}).get("jsCode") or ""
        produced[n.get("name")] = set(re.findall(r"\b([A-Za-z_]\w*)\s*:", js)) & read_fields

    def parent_has(node: str, field: str) -> bool:
        return any(field in produced.get(p, set()) for p in parents.get(node, []))

    def definer(node: str, field: str):
        seen, stack = set(), list(parents.get(node, []))
        while stack:
            p = stack.pop(0)
            if p in seen:
                continue
            seen.add(p)
            if field in produced.get(p, set()):
                return p
            stack.extend(parents.get(p, []))
        return None

    pat = re.compile(r"\{\{\s*\$json\.([A-Za-z_]\w*)\s*\}\}")
    fixed = 0

    def walk(node: str, obj):
        nonlocal fixed
        if isinstance(obj, str):
            if "$json." not in obj:
                return obj
            def repl(m):
                nonlocal fixed
                f = m.group(1)
                if parent_has(node, f):
                    return m.group(0)
                d = definer(node, f)
                if d and d != node:
                    fixed += 1
                    return "{{ $('" + d + "').item.json." + f + " }}"
                return m.group(0)
            return pat.sub(repl, obj)
        if isinstance(obj, list):
            return [walk(node, x) for x in obj]
        if isinstance(obj, dict):
            return {k: walk(node, v) for k, v in obj.items()}
        return obj

    for n in nodes:
        n["parameters"] = walk(n.get("name"), n.get("parameters") or {})
    # extension : $json.champ NU dans le jsCode des Code nodes (pas seulement {{ }}).
    # Même logique sûre : on ne réécrit que si le champ vient d'un ANCÊTRE et PAS du
    # parent direct (là où $json est correct). N'affecte pas $('X').item.json ni
    # $input.first().json (qui ne commencent pas par "$json.").
    bare = re.compile(r"\$json\.([A-Za-z_]\w*)")
    for n in nodes:
        js = (n.get("parameters") or {}).get("jsCode")
        if not js or "$json." not in js:
            continue
        nm = n.get("name")

        def repl2(m, _nm=nm):
            nonlocal fixed
            f = m.group(1)
            if parent_has(_nm, f):
                return m.group(0)
            d = definer(_nm, f)
            if d and d != _nm:
                fixed += 1
                return "$('" + d + "').item.json." + f
            return m.group(0)
        n["parameters"]["jsCode"] = bare.sub(repl2, js)
    return fixed


def _fix_ofgl_urls(wf: dict) -> int:
    """OFGL : le modèle génère souvent un dataset tronqué (ofgl-...) et/ou un filtre
    where=field=value qui renvoie 400. On répare de façon déterministe : bon dataset
    (ofgl-base-communes/records) et syntaxe refine=exer:ANNEE&refine=siren:SIREN, en
    conservant l'année et le SIREN (littéraux ou expressions {{ }}) trouvés dans l'URL."""
    import re
    n = 0
    for node in wf.get("nodes") or []:
        if "httprequest" not in (node.get("type") or "").lower():
            continue
        p = node.get("parameters") or {}
        url = p.get("url")
        url = url.get("value") if isinstance(url, dict) else url
        if not url or "data.ofgl.fr" not in url:
            continue
        ok = ("/ofgl-base-" in url and "/records" in url and "refine=" in url
              and "where=" not in url)
        if ok:
            continue
        exer = (re.search(r"exer[:=]\s*[\"']?(\{\{.*?\}\}|\d{4})", url) or [None, "{{ $json.annee }}"])[1]
        siren = (re.search(r"siren[:=]\s*[\"']?(\{\{.*?\}\}|\d{6,9})", url) or [None, "{{ $json.siren }}"])[1]
        dataset = "ofgl-base-communes"
        for k in ("departement", "-departements", "region", "epci", "-ei"):
            if k in url.lower():
                dataset = {"departement": "ofgl-base-departements", "-departements": "ofgl-base-departements",
                           "region": "ofgl-base-regions", "epci": "ofgl-base-ei", "-ei": "ofgl-base-ei"}[k]
                break
        node["parameters"] = {
            "url": (f"https://data.ofgl.fr/api/explore/v2.1/catalog/datasets/{dataset}/records"
                    f"?refine=exer:{exer}&refine=siren:{siren}"
                    "&select=exer,com_name,siren,agregat,montant,euros_par_habitant,ptot&limit=100"),
            "options": {}}
        n += 1
    return n


_EXPR_SKIP_KEYS = {"jsCode", "functionCode", "pythonCode", "code"}


def _fix_expression_prefix(wf: dict) -> int:
    """n8n EXIGE le préfixe '=' devant toute valeur de paramètre contenant une expression
    {{ }} ; sans lui, n8n la traite comme du texte LITTÉRAL et ne la résout jamais. On
    garantit ce préfixe partout, déterministe. Corrige un bug qui passe la vérif locale (Set/
    IF/Gmail sont en skip) mais casserait l'exécution dans le vrai n8n (objet de mail figé,
    URL non résolue...). N'altère PAS le code des nœuds Code (c'est du JS, pas une expression)."""
    cnt = [0]

    def walk(o, key=None):
        if isinstance(o, dict):
            return {k: walk(v, k) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v, key) for v in o]
        if (isinstance(o, str) and key not in _EXPR_SKIP_KEYS
                and "{{" in o and not o.startswith("=")):
            cnt[0] += 1
            return "=" + o
        return o

    for node in wf.get("nodes") or []:
        if node.get("parameters"):
            node["parameters"] = walk(node["parameters"])
    return cnt[0]


def _fill_ofgl_years(wf: dict) -> int:
    """Multi-années OFGL : si un nœud OFGL a une URL valide (le motif) et que d'autres
    httpRequest ont une URL VIDE avec une année dans leur nom (« OFGL 2023 »), on clone le
    motif en changeant refine=exer:ANNEE. Déterministe (OFGL est sans clé, motif fixe) :
    garantit le cas multi-années quelle que soit la variance du modèle."""
    import re
    nodes = wf.get("nodes") or []
    template = None
    for n in nodes:
        if "httprequest" not in (n.get("type") or "").lower():
            continue
        u = (n.get("parameters") or {}).get("url")
        u = u.get("value") if isinstance(u, dict) else u
        if u and "data.ofgl.fr" in u and "refine=exer:" in u:
            template = u
            break
    if not template:
        return 0
    filled = 0
    for n in nodes:
        if "httprequest" not in (n.get("type") or "").lower():
            continue
        p = n.setdefault("parameters", {})
        u = p.get("url")
        u = u.get("value") if isinstance(u, dict) else u
        if u and str(u).strip():
            continue
        m = re.search(r"(20\d{2})", n.get("name") or "")
        if not m:
            continue
        p["url"] = re.sub(r"(refine=exer:)(\{\{.*?\}\}|\d{4})",
                          r"\g<1>" + m.group(1), template, count=1)
        filled += 1
    return filled


def _fix_rss_httprequest(wf: dict) -> int:
    """Bug fréquent : un flux RSS/Atom branché sur un node httpRequest -> n8n renvoie du
    XML BRUT (pas des articles). On CONVERTIT ces nodes en rssFeedRead (qui parse le flux
    en items title/link/content). On détecte le flux en SONDANT l'URL (is_feed)."""
    n = 0
    for node in wf.get("nodes") or []:
        t = (node.get("type") or "").lower()
        if "httprequest" not in t:
            continue
        p = node.get("parameters") or {}
        url = p.get("url")
        url = url.get("value") if isinstance(url, dict) else url
        url = (url or "").strip()
        if not url or "{{" in url or "$" in url:
            continue
        if probe_url(url).get("is_feed"):          # vrai flux RSS/Atom
            node["type"] = "n8n-nodes-base.rssFeedRead"
            node["typeVersion"] = 1.1
            node["parameters"] = {"url": url, "options": {}}
            n += 1
    return n


def _strip_code(raw: str) -> str:
    import re
    s = (raw or "").strip()
    m = re.search(r"```(?:js|javascript)?\s*(.*?)```", s, re.S)
    return (m.group(1).strip() if m else s)


_FIX_CODE_SYS = (
    "Tu répares le code d'un node Code n8n (mode 'run once for all items'). On te "
    "donne la VRAIE donnée d'entrée (items observés à l'exécution) et le PROBLÈME "
    "réel constaté. Corrige le code pour qu'il lise les VRAIS champs présents dans "
    "la donnée et renvoie un tableau d'items {json:{...}} REMPLIS. Utilise "
    "$input.all() puis return. N'invente aucun champ absent de la donnée réelle. "
    "Réponds UNIQUEMENT avec le code JavaScript corrigé, pas de markdown, pas de texte.")


def _llm_fix_code(js: str, items: list, problem: str, intent: str = "") -> str:
    """Renvoie au modèle le code + la VRAIE donnée + l'erreur RÉELLE -> code corrigé.
    Si le code est vide, `intent` (le nom/but du node) sert à l'écrire de zéro."""
    sample = json.dumps(items[:2], ensure_ascii=False)[:1500]
    cur = js.strip() or "(vide, à écrire entièrement)"
    intent_line = f"=== BUT DE L'ÉTAPE ===\n{intent}\n\n" if intent else ""
    prompt = (f"{_FIX_CODE_SYS}\n\n{intent_line}=== DONNÉE RÉELLE EN ENTRÉE ===\n{sample}\n\n"
              f"=== PROBLÈME OBSERVÉ À L'EXÉCUTION ===\n{problem}\n\n"
              f"=== CODE ACTUEL ===\n{cur}\n\n=== CODE CORRIGÉ ===")
    try:
        raw = _gen_capped(prompt, FLASH, cap=90)
    except Exception:  # noqa: BLE001
        return ""
    fixed = _strip_code(raw)
    return fixed if "return" in fixed else ""


def _is_credential_error(msg: str) -> bool:
    """Erreur qui exige une ACTION UTILISATEUR (connecter un compte), pas un fix de
    notre part : on ne tente PAS de la réparer, on la signale."""
    m = (msg or "").lower()
    return any(k in m for k in (
        "credential", "no credentials", "unauthorized", "authorization",
        "authenticate", "oauth", "access token", "forbidden", "permission denied",
        "401", "403", "invalid api key", "not connected", "please connect"))


_FIX_NODE_SYS = (
    "Tu répares la CONFIGURATION d'un node n8n qui a échoué à l'exécution réelle. On "
    "te donne le type du node, ses paramètres actuels, et l'ERREUR renvoyée par n8n. "
    "Corrige UNIQUEMENT ce qui cause l'erreur (ex: intervalle de planification "
    "invalide/vide, expression malformée, champ mal référencé, opération invalide). "
    "NE touche PAS aux valeurs opérationnelles propres au client que tu ne connais "
    "pas (email, id de document, URL), si l'erreur vient d'une valeur manquante "
    "inconnue, laisse-la vide. Réponds UNIQUEMENT avec le JSON de l'objet "
    "`parameters` corrigé (complet), rien d'autre.")


def _llm_fix_node(node: dict, error: str, on_usage=None,
                  should_cancel=None) -> dict | None:
    """Répare les PARAMÈTRES d'un node de service/déclencheur à partir de l'erreur
    RÉELLE renvoyée par n8n (ex: 'Invalid interval'). Best-effort : à revérifier en
    relançant, car on ne peut pas ré-exécuter dans n8n."""
    prompt = (f"{_FIX_NODE_SYS}\n\n=== TYPE ===\n{node.get('type', '')}\n\n"
              f"=== PARAMÈTRES ACTUELS ===\n"
              f"{json.dumps(node.get('parameters') or {}, ensure_ascii=False)[:1600]}\n\n"
              f"=== ERREUR RÉELLE n8n ===\n{error}\n\n=== PARAMÈTRES CORRIGÉS (JSON) ===")
    raw = _gen_capped(prompt, FLASH, on_usage=on_usage, cap=60,
                      should_cancel=should_cancel)
    if not raw:
        return None
    obj = extract_json(raw)
    return obj if isinstance(obj, dict) else None


def _verdict(name: str, r: dict) -> dict:
    if not r.get("ok"):
        return {"node": name, "status": "crash",
                "msg": f"le code plante sur la vraie donnée : {r.get('error', '')}"[:170]}
    if not r.get("count"):
        return {"node": name, "status": "empty",
                "msg": "le code s'exécute mais ne renvoie AUCUN élément (sortie vide)"}
    if r.get("undef"):
        return {"node": name, "status": "undefined",
                "msg": "champ(s) vide(s) à l'exécution, le code lit une donnée absente : "
                       + ", ".join(r["undef"][:5])}
    return {"node": name, "status": "ok",
            "msg": f"exécuté sur données réelles : {r['count']} élément(s) produit(s), tous remplis"}


def _verify_and_repair(wf: dict, log=lambda m: None, max_fix: int = 3) -> list:
    """Micro-exec + RÉPARATION AUTONOME guidée par l'exécution : si un node Code
    plante / renvoie undefined / vide, on renvoie au modèle l'erreur RÉELLE + la
    donnée RÉELLE -> il corrige -> on re-teste. Le « vérifier avant » autonome."""
    if not _has_node():
        return []
    report, fixes = [], 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not ("rssfeedread" in t or "httprequest" in t):
            continue
        params = n.get("parameters") or {}
        url = params.get("url")
        url = url.get("value") if isinstance(url, dict) else url
        url = (url or "").strip()
        auth = params.get("authentication") or "none"
        if not url or "{{" in url or "$" in url or auth != "none" or n.get("credentials"):
            continue
        chain = _linear_code_chain(wf, n.get("name"))
        if not chain:
            continue
        items = _fetch_items(url, "rssfeedread" in t)
        if not items:
            continue
        cur = items
        for cnode in chain:
            name = cnode.get("name", "?")
            js = ((cnode.get("parameters") or {}).get("jsCode") or "").strip()
            if not js:
                # node Code VIDE : on l'ÉCRIT depuis la vraie donnée + l'intention (son nom)
                gen = (_llm_fix_code("", cur, "le node Code est vide, écris son code",
                                     intent=name) if fixes < max_fix else "")
                r = run_code_node(gen, cur) if gen else {"ran": False}
                if gen and r.get("ok") and r.get("count"):
                    cnode.setdefault("parameters", {})["jsCode"] = gen
                    js, fixes = gen, fixes + 1
                    log(f"Étape « {name} » (vide) complétée automatiquement (testée sur données réelles).")
                else:
                    report.append({"node": name, "status": "empty",
                                   "msg": "aucun code, étape vide (logique à écrire)"})
                    break
            else:
                r = run_code_node(js, cur)
            if not r.get("ran"):
                break
            # boucle de réparation : jusqu'à 2 essais tant que le node est fautif
            attempts = 0
            while (attempts < 2 and fixes < max_fix
                   and (not r.get("ok") or not r.get("count") or r.get("undef"))):
                problem = (f"le code plante : {r.get('error')}" if not r.get("ok")
                           else "le code ne renvoie aucun élément (sortie vide)" if not r.get("count")
                           else f"champs undefined à l'exécution : {', '.join(r.get('undef', []))}")
                newjs = _llm_fix_code(js, cur, problem)
                attempts += 1
                if not newjs or newjs.strip() == js.strip():
                    break
                r2 = run_code_node(newjs, cur)
                better = r2.get("ok") and r2.get("count") and not r2.get("undef")
                # on ne garde le correctif que s'il améliore réellement l'exécution
                if better or (r2.get("ok") and not r.get("ok")):
                    cnode.setdefault("parameters", {})["jsCode"] = newjs
                    js, r, fixes = newjs, r2, fixes + 1
                    log(f"Étape « {name} » réparée automatiquement (testée sur données réelles).")
                    if better:
                        break
                else:
                    break
            report.append(_verdict(name, r))
            if report[-1]["status"] in ("crash", "empty"):
                break
            cur = r.get("out") or cur
    return report


# ── Exécuteur de CHAÎNE COMPLÈTE : fait tourner le workflow ENTIER sur vraie donnée
#    (URL dynamiques résolues, comportement n8n reproduit, http→code→http→code), pour
#    attraper ET réparer les bugs multi-étapes que la micro-exec simple ne voyait pas.
def _ce_ctx(node_outputs: dict, current_items: list) -> str:
    return (
        "const __NODES__ = %s;\nconst __CUR__ = %s;\nconst items = __CUR__;\n"
        "const $input = { all: () => items, first: () => items[0]||{json:{}}, "
        "last: () => items[items.length-1]||{json:{}}, item: items[0]||{json:{}} };\n"
        "const $json = (items[0] && items[0].json) || {};\n"
        "const $ = (n) => { const o = __NODES__[n]||[]; return { item: o[0]||{json:{}}, "
        "first: () => o[0]||{json:{}}, last: () => o[o.length-1]||{json:{}}, all: () => o }; };\n"
        "const $now = new Date(); const $today = new Date();\n"
    ) % (json.dumps(node_outputs), json.dumps(current_items))


def _ce_run_js(prelude: str, is_expr: bool, code: str) -> str:
    import tempfile
    if is_expr:
        src = prelude + ("try { process.stdout.write(String(%s)); } "
                         "catch(e){ process.stdout.write('__ERR__'); }") % code
    else:
        src = prelude + ("function __run__(){\n%s\n}\n"
            "try { let out=__run__(); if(out==null)out=[]; if(!Array.isArray(out))out=[out];\n"
            "  const norm=out.map(it=>(it&&it.json!==undefined)?it:{json:it});\n"
            "  const undef=new Set(); for(const it of norm){const j=it.json||{}; "
            "for(const k in j) if(j[k]===undefined)undef.add(k);}\n"
            "  process.stdout.write(JSON.stringify({ok:true,count:norm.length,undef:[...undef],"
            "out:norm.slice(0,20)},(k,v)=>v===undefined?null:v));\n"
            "} catch(e){ process.stdout.write(JSON.stringify({ok:false,error:String(e&&e.message||e)})); }") % code
    fd, p = tempfile.mkstemp(suffix=".js")
    try:
        os.write(fd, src.encode()); os.close(fd)
        r = subprocess.run(["node", p], capture_output=True, text=True, timeout=15)
        return r.stdout
    except subprocess.TimeoutExpired:
        return "__ERR__" if is_expr else '{"ok":false,"error":"timeout"}'
    finally:
        try:
            os.unlink(p)
        except OSError:
            pass


def _ce_resolve_url(url: str, node_outputs: dict, current_items: list) -> str:
    import re
    if url.startswith("="):
        url = url[1:]
    prelude = _ce_ctx(node_outputs, current_items)
    def repl(m):
        out = _ce_run_js(prelude, True, m.group(1).strip())
        return "" if (out.startswith("__ERR__")
                      or out.strip().lower() in ("undefined", "null")) else out
    return re.sub(r"\{\{(.*?)\}\}", repl, url)


def _auth_apply(url: str, style: str, key: str):
    """Applique le style d'auth détecté (header ou query) à une URL/entête. Renvoie
    (url, extra_headers), pour que l'exécuteur TRAVERSE un node à clé sur vraie donnée."""
    q = {"queryApikey": "apikey", "queryApiKey": "api_key", "queryKey": "key",
         "queryToken": "token", "queryAccessKey": "access_key"}
    if style == "headerBearer":
        return url, {"Authorization": f"Bearer {key}"}
    if style == "headerApiKey":
        return url, {"X-API-Key": key}
    if style == "headerApikey":
        return url, {"apikey": key}
    if style == "headerAuthorization":
        return url, {"Authorization": key}
    if style in q:
        return f"{url}{'&' if '?' in url else '?'}{q[style]}={key}", None
    return url, None


def _keyed_for(url: str, keyed: list):
    """La source à clé qui correspond à cette URL (même hôte)."""
    from urllib.parse import urlparse
    h = urlparse(url or "").hostname or ""
    for s in keyed or []:
        if s.get("apiKey") and s.get("authStyle") \
                and (urlparse(s.get("url", "")).hostname or "") == h:
            return s
    return None


def _run_bounded(fn, seconds: float):
    """Exécute fn() dans un thread démon et l'ABANDONNE au bout de `seconds` s. Renvoie
    (résultat, False) si fn a fini à temps, sinon (None, True). Les jobs build/modify
    tournent dans un thread worker : signal.alarm est impossible (hors thread principal),
    donc on isole l'appel bloquant (lecture socket au goutte-à-goutte, sous-processus…)
    dans un thread qu'on laisse mourir seul — on ne tue pas un thread Python proprement,
    mais le JOB, lui, continue. Garde-fou PAR NŒUD : un nœud qui pend ne fige plus toute
    la vérification (bug 22/07 : « Modification en cours » figée indéfiniment sur un flux
    lent). Rare -> les threads orphelins se libèrent quand le socket cède au niveau OS."""
    import threading
    box: dict = {}

    def _w():
        try:
            box["r"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["e"] = e

    th = threading.Thread(target=_w, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive():
        return None, True
    if "e" in box:
        raise box["e"]
    return box.get("r"), False


_NODE_EXEC_TIMEOUT = 30   # s : au-delà, un nœud (fetch qui pend, source muette…) est
#   ABANDONNÉ et marqué « timeout » ; jamais bloquant. Bien inférieur au budget de 150 s.


def _ce_fetch(url: str, extra_headers: dict | None = None):
    """GET réel avec garde SSRF (le workflow peut contenir n'importe quelle URL).
    RÉESSAIE les échecs TRANSITOIRES (429, 5xx, timeout). TIMEOUT DUR par appel
    (_NODE_EXEC_TIMEOUT), MÊME sur une réponse au goutte-à-goutte où le timeout socket ne
    se déclenche jamais -> code -1 = délai dépassé, au lieu de bloquer sur .read()."""
    def _do():
        import ssl
        import time
        import urllib.request
        from urllib.parse import quote, urlparse
        u = (url or "").strip()
        if not u.lower().startswith(("http://", "https://")):
            return None, 0
        if _is_private_host(urlparse(u).hostname or ""):
            return None, 0
        # n8n encode les URLs tout seul (espaces, accents) ; la sandbox fait pareil.
        u = quote(u, safe=":/?&=%(),'@+*[]$!;-_.~")
        headers = {"User-Agent": "Fluxo/1.0", "Accept": "application/json,*/*"}
        headers.update(extra_headers or {})
        raw, last = None, 0
        for attempt in range(3):
            try:
                req = urllib.request.Request(u, headers=headers)
                raw = urllib.request.urlopen(
                    req, timeout=12, context=_verified_tls_context()
                ).read(1_000_000).decode("utf-8", "replace")
                break
            except urllib.error.HTTPError as e:
                last = e.code
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(0.9 * (attempt + 1))
                    continue
                return None, e.code
            except Exception:  # noqa: BLE001  (timeout, DNS transitoire...)
                last = 0
                if attempt < 2:
                    time.sleep(0.9 * (attempt + 1))
                    continue
                return None, 0
        if raw is None:
            return None, last
        try:
            return json.loads(raw), 200
        except Exception:  # noqa: BLE001
            return {"__raw__": raw[:500]}, 200

    res, timed_out = _run_bounded(_do, _NODE_EXEC_TIMEOUT)
    return (None, -1) if timed_out else res


def _ce_order(wf: dict):
    """Ordre TOPOLOGIQUE de tout le graphe (gère fan-out/fan-in), + la map des parents
    de chaque node. Toutes les branches sont exécutées, pas seulement un chemin linéaire."""
    conns = wf.get("connections") or {}
    by = {n.get("name"): n for n in wf.get("nodes") or []}
    parents = {name: [] for name in by}
    children = {name: [] for name in by}
    for src, c in conns.items():
        if src not in by:
            continue
        for arr in (c.get("main") or []):
            for t in (arr or []):
                tgt = t.get("node")
                if tgt in by:
                    parents[tgt].append(src)
                    children[src].append(tgt)
    indeg = {n: len(set(parents[n])) for n in by}
    queue = [n for n in by if indeg[n] == 0]
    order, seen = [], set()
    while queue:
        n = queue.pop(0)
        if n in seen:
            continue
        seen.add(n); order.append(n)
        for ch in children.get(n, []):
            if ch in seen:
                continue
            indeg[ch] -= 1
            if indeg[ch] <= 0:
                queue.append(ch)
    for n in by:                      # cycles éventuels -> en fin
        if n not in seen:
            order.append(n)
    return order, by, {k: list(dict.fromkeys(v)) for k, v in parents.items()}


def _ce_execute(wf: dict, keyed: list | None = None, seed: dict | None = None):
    """Exécute le GRAPHE ENTIER sur vraie donnée (toutes branches, topologique).
    Renvoie (report, inputs, node_outputs). status: ok/crash/empty/undefined/
    empty_field/auth/error/skip. On ne s'arrête PAS au 1er échec (branches
    indépendantes) : un node fautif sort [] et on continue. `keyed`/`seed` : traverser
    les nodes à clé / à compte avec leur vraie donnée."""
    order, by, parents = _ce_order(wf)
    node_outputs, report, inputs = {}, [], {}
    for name in order:
        n = by[name]; t = (n.get("type") or "").lower()
        params = n.get("parameters") or {}
        current = []                              # entrée = fusion des sorties des parents
        for p in parents.get(name, []):
            current.extend(node_outputs.get(p) or [])
        if not current:
            current = [{"json": {}}]
        inputs[name] = current
        if seed and name in seed and not t.endswith(".code"):
            items = seed[name] or []              # sortie RÉELLE d'un run n8n (node à compte)
            node_outputs[name] = items
            report.append({"node": name, "status": "ok" if items else "empty",
                           "msg": f"{len(items)} item(s) (run n8n réel)"}); continue
        if t.endswith("trigger") and "rssfeed" not in t:
            node_outputs[name] = [{"json": {}}]
            report.append({"node": name, "status": "ok", "msg": "déclencheur"}); continue
        if t.endswith(".code"):
            # CASCADE DE COMPTE : si l'entrée est vide PARCE QU'un PARENT DIRECT à compte
            # (Podio, Drive, autre code déjà bloqué...) n'est pas exécutable ici, ce code
            # n'a rien à traiter — ce n'est pas un échec, c'est « vérifiable après
            # connexion ». Un code qui échoue sur une entrée RÉELLE reste une vraie erreur.
            _has_data = any((it.get("json") or {}) for it in (current or []))
            if not _has_data:
                _pstat = {r0["node"]: r0.get("status") for r0 in report}
                # parent bloquant = auth, OU n'importe quel nœud de SERVICE sauté
                # (Shopify, HubSpot, Stripe... — la sandbox ne saute que les nœuds à
                # compte). Les nœuds de flux (set/merge/if...) ne comptent pas.
                _flow = (".set", ".merge", ".if", ".filter", ".noop", ".splitinbatches",
                         ".wait", ".stickynote", ".code")
                _blk = next(
                    (p for p in parents.get(name, [])
                     if _pstat.get(p) == "auth"
                     or (_pstat.get(p) == "skip"
                         and not any((by[p].get("type") or "").lower().endswith(x)
                                     for x in _flow))),
                    None)
                if _blk:
                    node_outputs[name] = current or []
                    report.append({"node": name, "status": "auth",
                                   "msg": f"dépend de « {_blk} » (compte à connecter) ; "
                                          "vérifiable après connexion"}); continue
            out = _ce_run_js(_ce_ctx(node_outputs, current), False, params.get("jsCode") or "")
            try:
                r = json.loads(out)
            except Exception:  # noqa: BLE001
                r = {"ok": False, "error": out[:120]}
            if not r.get("ok"):
                node_outputs[name] = []
                report.append({"node": name, "status": "crash",
                               "msg": (r.get("error") or "le code échoue sur la donnée reçue "
                                       "ici (forme d'entrée inattendue)")[:150]}); continue
            items = r.get("out") or []
            if not items:
                node_outputs[name] = []
                report.append({"node": name, "status": "empty", "msg": "renvoie 0 élément"}); continue
            j0 = items[0].get("json", {}) if isinstance(items[0], dict) else {}
            empties = [k for k, v in j0.items() if isinstance(v, list) and len(v) == 0]
            if r.get("undef"):
                report.append({"node": name, "status": "undefined",
                               "msg": "champ(s) vide(s) à l'exécution : " + ", ".join(r["undef"][:6])})
            elif empties:
                # CASCADE DE COMPTE TRANSITIVE : listes vides parce qu'une SOURCE en amont
                # (HubSpot, Shopify… à compte non connecté) n'a rien renvoyé au banc ->
                # l'agrégation est vide À BON DROIT (vérifiable après connexion), pas un
                # défaut. On remonte TOUTE l'ascendance, au-delà du Merge/IF (classe
                # agrégation-vide, ag011/ag028). Sinon, vraie donnée manquante -> rouge.
                from dataflow_lint import _auth_ancestor as _aa
                _blk = _aa(name, parents, by,
                           {r0["node"]: r0.get("status") for r0 in report})
                if _blk:
                    report.append({"node": name, "status": "auth",
                                   "msg": f"agrégation vide car « {_blk} » (compte à "
                                          "connecter) n'a pas de données ici ; vérifiable "
                                          "après connexion"})
                else:
                    report.append({"node": name, "status": "empty_field",
                                   "msg": "donnée non récupérée (tableau vide) : "
                                          + ", ".join(empties[:5])})
            else:
                report.append({"node": name, "status": "ok", "msg": f"{len(items)} élément(s), tous remplis"})
            node_outputs[name] = items; continue
        if "httprequest" in t or "rssfeed" in t:
            url = params.get("url")
            url = url.get("value", "") if isinstance(url, dict) else (url or "")
            resolved = _ce_resolve_url(url, node_outputs, current)
            # URL DYNAMIQUE dont l'amont est un nœud à compte (non exécutable ici) : les
            # valeurs (nom, id...) n'existent pas encore -> ce n'est PAS une erreur, c'est
            # « vérifiable après connexion ». Une vraie URL cassée (amont AVEC données)
            # reste une erreur. Évite 9 fausses alertes en cascade sur un seul nœud Podio.
            if url and "{{" in url:
                import re as _reu
                refs = _reu.findall(r"\$\(\s*'([^']+)'\s*\)", url)
                blocked = [rn for rn in refs if not (node_outputs.get(rn) or [])]
                # données d'entrée réelles ? (un seed vide {json:{}} ne compte pas)
                has_data = any((it.get("json") or {}) for it in (current or []))
                # SANS données amont, une URL à expression est INVÉRIFIABLE ici quel que
                # soit son état de résolution (résolue « partielle » /item/app//filter/
                # comprise) : la juger en vraie requête fabrique des 404 fantômes.
                if blocked or not has_data:
                    node_outputs[name] = []
                    src = (f"« {blocked[0]} » (compte à connecter)" if blocked
                           else "du payload du déclencheur")
                    report.append({"node": name, "status": "auth",
                                   "msg": f"adresse construite avec des valeurs {src} ; "
                                          "vérifiable après connexion / au premier "
                                          "déclenchement réel"}); continue
            ks = _keyed_for(resolved, keyed)
            if not ks and ((params.get("authentication") or "none") != "none" or n.get("credentials")):
                node_outputs[name] = []
                report.append({"node": name, "status": "auth", "msg": "compte requis, non exécutable ici"}); continue
            if "rssfeed" in t:
                items = _fetch_items(resolved, True)
                if not items:
                    node_outputs[name] = []
                    # même logique que les 403 httpRequest : un flux vide au banc est le
                    # plus souvent une PROTECTION ANTI-ROBOT (Cloudflare bloque notre UA de
                    # test, pas celui de n8n). Hôte anti-robot connu OU code de blocage ->
                    # « blocked » (à confirmer au déploiement), JAMAIS « error » rouge.
                    _rc = _ce_fetch(resolved, {"User-Agent": _BROWSER_UA})[1]
                    if _rc == -1:     # TIMEOUT DUR du flux -> abandonné, jamais bloquant
                        report.append({"node": name, "status": "timeout",
                                       "msg": "le flux n'a pas répondu à temps (délai "
                                              "dépassé) ; non vérifié, à confirmer au "
                                              "déploiement"}); continue
                    if _antirobot_host(resolved) or _rc in (403, 429, 503, 999):
                        report.append({"node": name, "status": "blocked",
                                       "msg": "flux protégé anti-robot au test local — n8n "
                                              "le lit en production ; à confirmer au "
                                              "déploiement"}); continue
                    report.append({"node": name, "status": "error",
                                   "msg": f"flux illisible : {resolved[:60]}"}); continue
            else:
                u2, extra = (_auth_apply(resolved, ks["authStyle"], ks["apiKey"])
                             if ks else (resolved, None))
                body, code = _ce_fetch(u2, extra)
                if body is None:
                    node_outputs[name] = []
                    if code == -1:    # TIMEOUT DUR : le nœud a pendu (source muette, API qui
                        #               drip) -> abandonné, jamais bloquant pour le job.
                        report.append({"node": name, "status": "timeout",
                                       "msg": "le nœud n'a pas répondu à temps (délai "
                                              "dépassé) ; non vérifié, à confirmer au "
                                              "déploiement"}); continue
                    if code == 429:   # limite de débit = transitoire, PAS un échec du workflow
                        report.append({"node": name, "status": "ratelimit",
                                       "msg": "source vérifiée, limite de débit atteinte pendant "
                                       "la vérification (transitoire) ; fonctionne en production"})
                        continue
                    if code in (403, 999):
                        # PROTECTION ANTI-ROBOT (Reddit, LinkedIn...) : le test local est
                        # bloqué mais l'exécution réelle n8n passe (reproduit 18/07).
                        # On retente en navigateur ; sinon « blocked », JAMAIS « error ».
                        _b2, _c2 = _ce_fetch(u2, {**(extra or {}),
                            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                                          "Chrome/126.0 Safari/537.36"})
                        if _b2 is not None:
                            items = ([{"json": x} for x in _b2] if isinstance(_b2, list)
                                     else [{"json": _b2}])
                            report.append({"node": name, "status": "ok",
                                           "msg": f"{len(items)} item(s) reçus (accès navigateur)"})
                            node_outputs[name] = items
                            continue
                        report.append({"node": name, "status": "blocked",
                                       "msg": f"HTTP {code} : protection anti-robot au test "
                                              "local — l'exécution réelle n8n passe "
                                              "généralement ; à confirmer au déploiement"})
                        continue
                    report.append({"node": name, "status": "error", "msg": f"HTTP {code} : {resolved[:60]}"}); continue
                items = [{"json": x} for x in body] if isinstance(body, list) else [{"json": body}]
            report.append({"node": name, "status": "ok", "msg": f"{len(items)} item(s) reçus"})
            node_outputs[name] = items; continue
        node_outputs[name] = current              # autre node -> passe la donnée
        report.append({"node": name, "status": "skip", "msg": f"{t.split('.')[-1]} non exécuté"})
    return report, inputs, node_outputs


def _ce_llm_fix(js: str, input_items: list, problem: str, on_usage=None,
                should_cancel=None) -> str:
    import re
    sample = json.dumps(input_items[:1], ensure_ascii=False)[:1600]
    prompt = (
        "Tu répares le code d'un node Code n8n qui échoue à l'exécution RÉELLE. RÈGLE n8n "
        "clé : un node httpRequest qui reçoit un TABLEAU JSON l'ÉCLATE en items, donc $json "
        "est directement UN élément (jamais $json.data). Un objet JSON reste un item unique "
        "($json = l'objet). Pour porter des champs d'un nœud précédent (le httpRequest écrase "
        "l'item), référence-le via $('Nom du nœud').item.json.champ. On te donne la VRAIE "
        "donnée d'entrée et l'erreur réelle. Corrige pour lire les VRAIS champs présents et "
        "renvoyer des items {json:{...}} REMPLIS. Réponds UNIQUEMENT avec le code JS corrigé.\n\n"
        f"=== DONNÉE RÉELLE EN ENTRÉE ===\n{sample}\n\n=== PROBLÈME OBSERVÉ ===\n{problem}\n\n"
        f"=== CODE ACTUEL ===\n{js}\n\n=== CODE CORRIGÉ ===")
    raw = _gen_capped(
        prompt,
        FLASH,
        on_usage=on_usage,
        cap=60,
        should_cancel=should_cancel,
    )
    s = (raw or "").strip()
    m = re.search(r"```(?:js|javascript)?\s*(.*?)```", s, re.S)
    s = (m.group(1).strip() if m else s)
    return s if "return" in s else ""


def _upstream_http(wf: dict, name: str):
    """Le node httpRequest le plus proche EN AMONT de `name` (dont la sortie l'alimente)."""
    conns = wf.get("connections") or {}
    by = {n.get("name"): n for n in wf.get("nodes") or []}
    rev = {}
    for src, c in conns.items():
        for arr in (c.get("main") or []):
            for tgt in (arr or []):
                rev.setdefault(tgt["node"], src)
    cur, seen = rev.get(name), set()
    while cur and cur not in seen:
        seen.add(cur)
        if "httprequest" in (by.get(cur, {}).get("type", "") or "").lower():
            return by[cur]
        cur = rev.get(cur)
    return None


def _fix_empty_url(node: dict, node_outputs: dict, input_items: list) -> bool:
    """RÉPARATION EN CASCADE : si l'URL d'un httpRequest a une expression {{...}} qui
    résout à VIDE (un champ manquant à ce niveau), on re-source ce champ depuis le node
    AMONT qui l'a réellement -> `$('NodeAmont').item.json.champ`. Corrige la CAUSE."""
    import re
    params = node.get("parameters") or {}
    url = params.get("url")
    if not isinstance(url, str) or "{{" not in url:
        return False
    prelude = _ce_ctx(node_outputs, input_items or [{"json": {}}])
    changed = False
    for expr in re.findall(r"\{\{(.*?)\}\}", url):
        val = _ce_run_js(prelude, True, expr.strip())
        vs = (val or "").strip().lower()
        if val and not val.startswith("__ERR__") and vs \
                and vs not in ("undefined", "null", "[object object]", "nan"):
            continue   # l'expression résout à une vraie valeur -> on ne touche pas
        m = (re.search(r"\$json(?:\.|\[['\"])([a-zA-Z_]\w*)", expr)
             or re.search(r"\.json(?:\.|\[['\"])([a-zA-Z_]\w*)", expr))
        if not m:
            continue
        field = m.group(1)
        for up, items in node_outputs.items():   # un node amont a-t-il ce champ rempli ?
            j = (items[0].get("json") if items else {}) or {}
            if j.get(field) not in (None, "", [], {}):
                url = url.replace("{{" + expr + "}}",
                                  "{{ $('" + up + "').item.json." + field + " }}")
                changed = True
                break
    if changed:
        node.setdefault("parameters", {})["url"] = url
    return changed


_BAD = ("crash", "empty", "undefined", "empty_field", "error", "config")


def _chain_verify_repair(wf: dict, log=lambda m: None, max_fix: int = 10,
                         keyed: list | None = None, seed: dict | None = None,
                         meter=None, deadline: float | None = None,
                         cancelled=None) -> list:
    """Exécute le workflow ENTIER sur vraie donnée + répare les nœuds Code fautifs.
    2 essais par nœud (Flash est stochastique) puis on l'abandonne ; ce qui reste
    cassé est signalé HONNÊTEMENT au lieu de faire semblant que ça marche.
    `keyed` : sources à clé -> traverse les nodes à clé. `seed` : sorties réelles d'un
    run n8n -> traverse les nodes à compte (complétion OAuth post-connexion)."""
    if not _has_node():
        return []
    attempts, total, url_fixed = {}, 0, set()
    report: list = []
    node_outputs: dict = {}
    while total < max_fix:
        if cancelled and cancelled():
            return report
        if deadline and time.time() > deadline:
            log("Vérification : temps imparti atteint, on garde l'état actuel (honnête).")
            break
        report, inputs, node_outputs = _ce_execute(wf, keyed, seed)
        if cancelled and cancelled():
            return report
        bad = next((r for r in report if r["status"] in _BAD
                    and attempts.get(r["node"], 0) < 3), None)
        if not bad:
            break
        name = bad["node"]
        total += 1
        node = next((n for n in wf["nodes"] if n.get("name") == name), None)
        # Une clé OAuth absente et un fournisseur indisponible ne sont pas des bugs de
        # code. Les envoyer à un LLM de réparation coûteux ne peut pas les résoudre et
        # mélangeait auparavant problème moteur et frontière client/externe.
        try:
            from repair_router import history_class_stats, route_repair
            route = route_repair(bad, "runtime_code_repair", history_class_stats())
        except Exception:  # noqa: BLE001
            route = {"category": "unknown", "action": "deterministic_checks_then_targeted_llm"}
        if route["category"] == "client_resource":
            attempts[name] = 9
            log(f"Étape « {name} » attend un compte ou une ressource client ; "
                "aucune régénération LLM ne sera tentée.")
            continue
        if route["category"] == "external_dependency":
            attempts[name] = 9
            log(f"Étape « {name} » dépend d'un service externe indisponible ; "
                "le workflow reste en attente plutôt que d'être réécrit.")
            continue
        import copy as _cp
        _before_repair = _cp.deepcopy(wf)
        repair_cls = ""
        progressed = False
        # 1) VIDE -> la cause est souvent EN AMONT : on tente d'abord de re-sourcer une
        #    expression d'URL amont qui résout à vide (champ manquant récupéré du nœud
        #    qui l'a). On le fait AVANT le code : un code ne peut rien sur une entrée vide.
        if bad["status"] in ("empty", "empty_field", "undefined"):
            http = _upstream_http(wf, name)
            if http and http.get("name") not in url_fixed \
                    and _fix_empty_url(http, node_outputs, inputs.get(http["name"])):
                url_fixed.add(http["name"])
                log(f"Cause en amont corrigée : URL de « {http['name']} » re-sourcée "
                    f"(champ manquant récupéré du nœud qui l'a).")
                repair_cls = "runtime_empty_url_repair"
                progressed = True
        # 2) réparation LOCALE du code, VALIDÉE avant d'être gardée : on la lance sur
        #    l'entrée réelle et on ne la conserve QUE si elle produit vraiment des items
        #    (jamais un fix qui plante/vide -> robuste à la variance de Flash)
        if not progressed and node and node.get("type", "").lower().endswith(".code"):
            attempts[name] = attempts.get(name, 0) + 1
            js = (node.get("parameters") or {}).get("jsCode", "")
            newjs = _ce_llm_fix(js, inputs.get(name, [{"json": {}}]), bad["msg"],
                                on_usage=(meter.usage("fix", "runtime_code_repair")
                                          if meter else None),
                                should_cancel=cancelled)
            if cancelled and cancelled():
                return report
            if newjs and newjs.strip() != js.strip():
                test = _ce_run_js(_ce_ctx(node_outputs, inputs.get(name, [{"json": {}}])),
                                  False, newjs)
                try:
                    tr = json.loads(test)
                except Exception:  # noqa: BLE001
                    tr = {}
                if tr.get("ok") and tr.get("count") and not tr.get("undef"):
                    node.setdefault("parameters", {})["jsCode"] = newjs
                    log(f"Étape « {name} » réparée (exécutée sur vraie donnée).")
                    repair_cls = "runtime_code_repair"
                    progressed = True
        if progressed:
            try:
                from pair_log import record as _rec
                try:
                    _rec(_before_repair, wf, repair_cls or "runtime_repair",
                         issue=bad, node=name)
                except TypeError:
                    # Compatibility with older instrumentation adapters.
                    _rec(_before_repair, wf, repair_cls or "runtime_repair")
            except Exception:  # noqa: BLE001
                pass
        if not progressed and (not node or not node.get("type", "").lower().endswith(".code")):
            attempts[name] = 9   # nœud non-code non résolu -> on n'insiste pas
    if cancelled and cancelled():
        return report
    final, _, node_outputs = _ce_execute(wf, keyed, seed)
    for r in final:
        if r["status"] in _BAD:
            log(f"Étape « {r['node']} » : {r['msg']}, non résolu automatiquement, à revoir.")
        items = node_outputs.get(r["node"]) or []
        if items:
            try:
                r["sample"] = json.dumps(items[0].get("json", items[0]),
                                         ensure_ascii=False, indent=1)[:900]
                r["count"] = len(items)
            except Exception:  # noqa: BLE001
                pass
    return final


def substance_check(wf: dict) -> dict:
    """Vérif de substance sur DONNÉES RÉELLES : pour chaque étape qui récupère des
    données (RSS/HTTP sans compte), Fluxo appelle vraiment la source et prouve
    qu'elle renvoie de la substance (pas un tableau vide), avec un échantillon.
    Rapide, aucune sandbox, impossible à truquer. C'est le cœur du moat."""
    nodes, src_fields = [], set()
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        name = n.get("name", "?")
        params = n.get("parameters") or {}
        if not ("rssfeedread" in t or "httprequest" in t):
            continue
        url = params.get("url")
        if isinstance(url, dict):
            url = url.get("value")
        url = (url or "").strip()
        auth = params.get("authentication") or "none"
        if not url:
            nodes.append({"node": name, "status": "empty",
                          "msg": "aucune adresse renseignée, cette étape ne récupère rien"})
        elif "{{" in url or "$" in url:
            nodes.append({"node": name, "status": "dynamic",
                          "msg": "adresse calculée à l'exécution, vérifiable une fois lancée"})
        elif auth != "none" or n.get("credentials"):
            nodes.append({"node": name, "status": "auth",
                          "msg": "nécessite votre compte, vérifiable après connexion"})
        else:
            pr = probe_url(url)
            if not pr.get("reachable"):
                nodes.append({"node": name, "status": "empty",
                              "msg": f"la source ne répond pas (HTTP {pr.get('status')}), renverra du vide"})
            elif pr.get("count") == 0:
                nodes.append({"node": name, "status": "empty",
                              "msg": "la source répond mais renvoie 0 élément, sortie vide"})
            else:
                src_fields |= {f.lower() for f in (pr.get("fields") or [])}
                c = pr.get("count")
                nodes.append({"node": name, "status": "ok", "count": c,
                              "sample": pr.get("sample") or "",
                              "fields": (pr.get("fields") or [])[:8],
                              "msg": (f"renverra {c} élément(s) réel(s)" if c
                                      else "renvoie des données réelles")})
    # contrôle de contrat léger : champ lu mais absent de la source ET non créé
    warns = []
    if src_fields:
        for ref in _field_refs(wf):
            if ref.lower() not in src_fields and not _field_created(wf, ref):
                warns.append(ref)
    return {"nodes": nodes, "field_warnings": warns[:6],
            "source_fields": sorted(src_fields)[:12],
            "exec": _micro_verify(wf)}   # exécution réelle du traitement (fusion forte)


_N8N_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _public_n8n_host(hostname: str, port: int) -> None:
    """Resolve a BYO n8n host and reject every non-public destination.

    All resolved addresses must be globally routable.  This rejects loopback,
    RFC1918/ULA, link-local, metadata, multicast and DNS names that mix a public
    address with an internal one.  Resolution is repeated immediately before the
    request; redirects are separately disabled in :func:`n8n_api`.
    """
    import socket

    host = str(hostname or "").strip().rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("adresse n8n privée ou locale refusée")
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        addresses = {literal}
    else:
        try:
            answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = {ipaddress.ip_address(row[4][0].split("%", 1)[0]) for row in answers}
        except (OSError, ValueError) as exc:
            raise ValueError("hôte n8n public introuvable") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("adresse n8n privée ou locale refusée")


def n8n_base(url: str, *, allow_private: bool = False,
             resolve: bool = False) -> str:
    """Return a canonical n8n origin and enforce the server SSRF boundary.

    Customer-provided instances must use HTTPS and a public destination.  Private
    HTTP origins are accepted only for an exact server-managed configuration that
    opts in through ``FLUXO_ALLOW_PRIVATE_N8N``; browser input never sets this flag.
    Paths such as ``/home/workflows`` are intentionally discarded for usability.
    """
    from urllib.parse import urlsplit

    raw = str(url or "").strip()
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlsplit(raw)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("adresse n8n invalide")
    if parsed.scheme not in ({"https", "http"} if allow_private else {"https"}):
        raise ValueError("n8n doit utiliser HTTPS")
    if not parsed.hostname:
        raise ValueError("hôte n8n manquant")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("port n8n invalide") from exc
    if not 1 <= port <= 65535:
        raise ValueError("port n8n invalide")
    if not allow_private:
        host = parsed.hostname.rstrip(".").lower()
        try:
            literal = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            literal = None
        if (host == "localhost" or host.endswith((".localhost", ".local", ".internal"))
                or (literal is not None and not literal.is_global)):
            raise ValueError("adresse n8n privée ou locale refusée")
        if resolve:
            _public_n8n_host(host, port)
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def _private_n8n_pair_allowed(url: str, key: str) -> bool:
    """Allow one private destination only when URL *and* secret are server-owned."""
    import hmac

    if str(os.environ.get("FLUXO_ALLOW_PRIVATE_N8N") or "").lower() not in (
        "1", "true", "yes"
    ):
        return False
    requested_key = str(key or "")
    candidates = (
        (os.environ.get("FLUXO_MANAGED_N8N_URL"),
         os.environ.get("FLUXO_MANAGED_N8N_API_KEY") or os.environ.get("N8N_API_KEY")),
        (os.environ.get("N8N_URL") or os.environ.get("N8N_API_URL"),
         os.environ.get("N8N_API_KEY")),
    )
    for configured_url, configured_key in candidates:
        if not configured_url or not configured_key:
            continue
        try:
            same_url = hmac.compare_digest(
                n8n_base(url, allow_private=True).encode("utf-8"),
                n8n_base(str(configured_url), allow_private=True).encode("utf-8"),
            )
        except ValueError:
            continue
        if same_url and hmac.compare_digest(
            requested_key.encode("utf-8"), str(configured_key).encode("utf-8")
        ):
            return True
    return False


def _safe_n8n_api_path(path: str) -> str:
    """Validate and canonicalize the small n8n API surface Fluxo actually uses."""
    from urllib.parse import parse_qs, urlencode, urlsplit

    parsed = urlsplit(str(path or ""))
    if parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/"):
        raise ValueError("chemin API n8n invalide")
    segments = [segment for segment in parsed.path.split("/") if segment]
    if not segments or segments[0] not in {"workflows", "executions", "credentials"}:
        raise ValueError("chemin API n8n non autorisé")
    resource = segments[0]
    if len(segments) > 3 or (len(segments) >= 2 and not _N8N_OPAQUE_ID.fullmatch(segments[1])):
        raise ValueError("identifiant n8n invalide")
    if len(segments) == 3 and (resource != "workflows"
                               or segments[2] not in {"activate", "deactivate"}):
        raise ValueError("opération n8n non autorisée")
    try:
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise ValueError("paramètres API n8n invalides") from exc
    if any(len(values) != 1 for values in query.values()):
        raise ValueError("paramètres API n8n dupliqués")
    if resource in {"workflows", "credentials"} and len(segments) == 1:
        if set(query) - {"limit"}:
            raise ValueError("paramètre API n8n non autorisé")
    elif resource == "executions" and len(segments) == 1:
        if set(query) - {"workflowId", "limit", "includeData"}:
            raise ValueError("paramètre API n8n non autorisé")
        if "workflowId" in query and not _N8N_OPAQUE_ID.fullmatch(query["workflowId"][0]):
            raise ValueError("identifiant n8n invalide")
    elif resource == "executions" and len(segments) == 2:
        if set(query) - {"includeData"}:
            raise ValueError("paramètre API n8n non autorisé")
    elif query:
        raise ValueError("paramètre API n8n non autorisé")
    if "limit" in query:
        try:
            limit = int(query["limit"][0])
        except ValueError as exc:
            raise ValueError("limite n8n invalide") from exc
        if not 1 <= limit <= 200:
            raise ValueError("limite n8n invalide")
        query["limit"] = [str(limit)]
    if "includeData" in query and query["includeData"][0] != "true":
        raise ValueError("paramètre includeData invalide")
    clean_query = urlencode([(key, values[0]) for key, values in sorted(query.items())])
    return parsed.path + (f"?{clean_query}" if clean_query else "")


def _open_n8n_no_redirect(request, *, timeout: int = 30):
    """Open one already-validated n8n URL without following any redirect."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(context=_verified_tls_context()),
        _NoRedirect(),
    )
    return opener.open(request, timeout=timeout)


def n8n_api(url: str, key: str, method: str, path: str, body=None):
    """Call the reviewed n8n API surface without permitting server-side pivots."""
    import urllib.error
    import urllib.request
    allow_private = _private_n8n_pair_allowed(url, key)
    try:
        base = n8n_base(url, allow_private=allow_private, resolve=not allow_private)
        safe_path = _safe_n8n_api_path(path)
    except ValueError:
        return 0, {"message": "adresse ou chemin n8n refusé par la politique de sécurité"}
    verb = str(method or "").upper()
    if verb not in {"GET", "POST", "PUT", "DELETE"}:
        return 0, {"message": "méthode n8n non autorisée"}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + "/api/v1" + safe_path, data=data,
        headers={"Content-Type": "application/json", "X-N8N-API-KEY": key},
        method=verb)
    try:
        with _open_n8n_no_redirect(req, timeout=30) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw or "{}")
        except json.JSONDecodeError:
            return e.code, {"message": raw[:300]}
    except Exception as e:  # noqa: BLE001
        return 0, {"message": str(e)[:200]}


_MANAGED_GOOGLE_CREDENTIALS = (
    ("gmailOAuth2", "Gmail"),
    ("googleSheetsOAuth2Api", "Google Sheets"),
    ("googleDriveOAuth2Api", "Google Drive"),
    ("googleCalendarOAuth2Api", "Google Agenda"),
)
_MANAGED_GOOGLE_CREDENTIALS_BY_TYPE = {credential_type for credential_type, _ in _MANAGED_GOOGLE_CREDENTIALS}


def managed_n8n_config(env: dict | None = None) -> dict | None:
    """Return Fluxo's server-managed n8n config, or ``None`` when disabled.

    This mode is opt-in.  A benchmark key must never silently become a customer
    deployment target merely because it exists in the environment.
    """
    values = os.environ if env is None else env
    if str(values.get("FLUXO_MANAGED_N8N_ENABLED") or "").lower() not in ("1", "true", "yes"):
        return None
    url = str(values.get("FLUXO_MANAGED_N8N_URL") or "").strip()
    key = str(values.get("FLUXO_MANAGED_N8N_API_KEY") or values.get("N8N_API_KEY") or "").strip()
    if not url.startswith(("https://", "http://")) or not key:
        return None
    allow_private = str(values.get("FLUXO_ALLOW_PRIVATE_N8N") or "").lower() in (
        "1", "true", "yes"
    )
    try:
        base = n8n_base(url, allow_private=allow_private)
    except ValueError:
        return None
    return {"url": base, "key": key, "managed": True}


def _managed_google_state_path(data_dir: pathlib.Path | None = None) -> pathlib.Path:
    """Path for n8n credential IDs only; tokens stay exclusively in encrypted vaults."""
    return (data_dir or DATA) / "managed_google_n8n_credentials.json"


def _load_managed_google_state(data_dir: pathlib.Path | None = None) -> dict:
    try:
        raw = json.loads(_managed_google_state_path(data_dir).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_managed_google_state(state: dict, data_dir: pathlib.Path | None = None) -> None:
    """Atomically store n8n IDs/names, never OAuth material."""
    path = _managed_google_state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, separators=(",", ":")) + "\n", encoding="utf-8")
    tmp.replace(path)


def sync_google_pilot_to_managed_n8n(config: dict | None = None,
                                      data_dir: pathlib.Path | None = None) -> dict:
    """Create/update native n8n Google credentials from Fluxo's encrypted pilot.

    n8n encrypts the submitted data with its own configured encryption key.  The
    return value intentionally contains labels and IDs only, never credential data.
    """
    config = config or managed_n8n_config()
    if not config:
        return {"ok": False, "reason": "managed_n8n_not_configured"}
    try:
        data = google_local_pilot_n8n_credential_data(data_dir=data_dir)
    except OAuthConfigurationError as exc:
        return {"ok": False, "reason": "google_not_connected", "error": str(exc)[:160]}

    state = _load_managed_google_state(data_dir)
    known = state.get("credentials") if isinstance(state.get("credentials"), dict) else {}
    created: list[dict] = []
    for credential_type, label in _MANAGED_GOOGLE_CREDENTIALS:
        previous = known.get(credential_type) if isinstance(known, dict) else None
        name = f"Fluxo Google · {label}"
        payload = {"name": name, "type": credential_type, "data": data}
        if isinstance(previous, dict) and previous.get("id"):
            status, response = n8n_api(config["url"], config["key"], "PUT",
                                        f"/credentials/{previous['id']}", payload)
        else:
            status, response = n8n_api(config["url"], config["key"], "POST",
                                        "/credentials", payload)
        if status not in (200, 201):
            # Do not reflect provider responses: an implementation must never turn
            # an unexpected response body into a token leak through Fluxo's API.
            return {"ok": False, "reason": "n8n_credential_write_failed",
                    "status": status, "label": label}
        row = response.get("data") or response
        cid = row.get("id") if isinstance(row, dict) else None
        if not cid:
            return {"ok": False, "reason": "n8n_credential_id_missing", "label": label}
        known[credential_type] = {"id": str(cid), "name": name}
        created.append({"type": credential_type, "label": label, "id": str(cid)})
    _save_managed_google_state({"v": 1, "credentials": known}, data_dir)
    return {"ok": True, "credentials": created}


def _workspace_fingerprint(workspace_id: str) -> str:
    """Return a stable non-reversible label for server-managed n8n records."""
    return hashlib.sha256(str(workspace_id).encode("utf-8")).hexdigest()[:16]


def _managed_workspace_google_credentials(workspace_id: str,
                                          data_dir: pathlib.Path | None = None) -> dict:
    """Read one workspace's n8n IDs only; OAuth data never enters this state."""
    state = _load_managed_google_state(data_dir)
    spaces = state.get("workspaces") if isinstance(state.get("workspaces"), dict) else {}
    entry = spaces.get(_workspace_fingerprint(workspace_id)) if isinstance(spaces, dict) else None
    credentials = entry.get("credentials") if isinstance(entry, dict) else None
    return credentials if isinstance(credentials, dict) else {}


def _managed_workspace_entry(workspace_id: str, data_dir: pathlib.Path | None = None) -> dict:
    """Return the private state record for one workspace, creating no token data."""
    state = _load_managed_google_state(data_dir)
    spaces = state.get("workspaces") if isinstance(state.get("workspaces"), dict) else {}
    entry = spaces.get(_workspace_fingerprint(workspace_id)) if isinstance(spaces, dict) else None
    return entry if isinstance(entry, dict) else {}


def managed_workspace_owns_workflow(workspace_id: str, workflow_id: str,
                                    data_dir: pathlib.Path | None = None) -> bool:
    """Prevent one Fluxo session from updating another workspace's workflow."""
    return str(workflow_id) in set(_managed_workspace_entry(workspace_id, data_dir).get("workflow_ids") or [])


def record_managed_workspace_workflow(workspace_id: str, workflow_id: str,
                                      data_dir: pathlib.Path | None = None) -> None:
    """Persist an opaque n8n workflow ownership mapping for managed delivery."""
    if not workspace_id or not workflow_id:
        return
    state = _load_managed_google_state(data_dir)
    spaces = state.setdefault("workspaces", {})
    if not isinstance(spaces, dict):
        spaces = {}
        state["workspaces"] = spaces
    entry = spaces.setdefault(_workspace_fingerprint(workspace_id), {})
    if not isinstance(entry, dict):
        entry = {}
        spaces[_workspace_fingerprint(workspace_id)] = entry
    workflow_ids = entry.setdefault("workflow_ids", [])
    if not isinstance(workflow_ids, list):
        workflow_ids = []
        entry["workflow_ids"] = workflow_ids
    if str(workflow_id) not in workflow_ids:
        workflow_ids.append(str(workflow_id))
    state["v"] = max(int(state.get("v") or 1), 2)
    _save_managed_google_state(state, data_dir)


def workflow_uses_managed_google(wf: dict) -> bool:
    """Whether a native Google credential is required by the workflow."""
    for node in wf.get("nodes") or []:
        schema = _SCHEMAS.get(node.get("type", "")) or {}
        accepted = set(schema.get("credentials") or [])
        existing = set((node.get("credentials") or {}).keys())
        if (accepted | existing) & _MANAGED_GOOGLE_CREDENTIALS_BY_TYPE:
            return True
    return False


def sync_google_workspace_to_managed_n8n(workspace_id: str, config: dict | None = None,
                                         data_dir: pathlib.Path | None = None) -> dict:
    """Write Google credentials for one Fluxo workspace to managed n8n.

    The mapping is keyed by a one-way workspace fingerprint.  Crucially, no
    browser-supplied workspace id reaches this function: handlers take it from
    the verified server session.
    """
    config = config or managed_n8n_config()
    if not config:
        return {"ok": False, "reason": "managed_n8n_not_configured"}
    try:
        data = google_workspace_n8n_credential_data(workspace_id, data_dir=data_dir)
    except OAuthConfigurationError as exc:
        return {"ok": False, "reason": "google_not_connected", "error": str(exc)[:160]}

    fingerprint = _workspace_fingerprint(workspace_id)
    state = _load_managed_google_state(data_dir)
    workspaces = state.setdefault("workspaces", {})
    if not isinstance(workspaces, dict):
        workspaces = {}
        state["workspaces"] = workspaces
    entry = workspaces.setdefault(fingerprint, {"credentials": {}})
    if not isinstance(entry, dict):
        entry = {"credentials": {}}
        workspaces[fingerprint] = entry
    known = entry.setdefault("credentials", {})
    if not isinstance(known, dict):
        known = {}
        entry["credentials"] = known

    created: list[dict] = []
    for credential_type, label in _MANAGED_GOOGLE_CREDENTIALS:
        previous = known.get(credential_type) if isinstance(known.get(credential_type), dict) else None
        name = f"Fluxo Google · {label} · {fingerprint}"
        payload = {"name": name, "type": credential_type, "data": data}
        if previous and previous.get("id"):
            status, response = n8n_api(config["url"], config["key"], "PUT",
                                        f"/credentials/{previous['id']}", payload)
            # A manually deleted n8n credential must not permanently block an
            # otherwise valid workspace connection.
            if status == 404:
                status, response = n8n_api(config["url"], config["key"], "POST",
                                            "/credentials", payload)
        else:
            status, response = n8n_api(config["url"], config["key"], "POST",
                                        "/credentials", payload)
        if status not in (200, 201):
            return {"ok": False, "reason": "n8n_credential_write_failed",
                    "status": status, "label": label}
        row = response.get("data") or response
        credential_id = row.get("id") if isinstance(row, dict) else None
        if not credential_id:
            return {"ok": False, "reason": "n8n_credential_id_missing", "label": label}
        known[credential_type] = {"id": str(credential_id), "name": name}
        created.append({"type": credential_type, "label": label, "id": str(credential_id)})
    state["v"] = 2
    _save_managed_google_state(state, data_dir)
    return {"ok": True, "credentials": created}


def attach_managed_workspace_google_credentials(wf: dict, workspace_id: str,
                                                data_dir: pathlib.Path | None = None) -> list[dict]:
    """Force native Google nodes to this workspace's own n8n credentials.

    This deliberately overwrites an incoming Google credential ID, because a
    workflow posted by a browser must never be able to select another
    workspace's credential by ID. Non-Google credentials are left untouched.
    """
    credentials = _managed_workspace_google_credentials(workspace_id, data_dir)
    if not credentials:
        return []
    actions: list[dict] = []
    for node in wf.get("nodes") or []:
        schema = _SCHEMAS.get(node.get("type", "")) or {}
        accepted = [credential_type for credential_type in (schema.get("credentials") or [])
                    if credential_type in credentials]
        existing = [credential_type for credential_type in (node.get("credentials") or {})
                    if credential_type in _MANAGED_GOOGLE_CREDENTIALS_BY_TYPE]
        candidates = accepted or existing
        if not candidates:
            continue
        credential_type = next((value for value in candidates if value in credentials), None)
        if not credential_type:
            continue
        credential = credentials[credential_type]
        if not isinstance(credential, dict) or not credential.get("id"):
            continue
        node["credentials"] = {credential_type: {
            "id": str(credential["id"]), "name": str(credential.get("name") or "Google"),
        }}
        _align_native_auth(node, credential_type)
        actions.append({"node": node.get("name"), "type": credential_type,
                        "action": "compte Google de cet espace Fluxo rattaché"})
    return actions


def bind_managed_workspace_credentials(wf: dict, workspace_id: str,
                                       data_dir: pathlib.Path | None = None) -> dict:
    """Bind only credentials explicitly owned by one managed Fluxo workspace.

    A managed n8n instance contains credentials for several customers.  Its global
    ``GET /credentials`` inventory is therefore *not* a client inventory and must
    never be used for reconciliation.  Every browser-supplied credential reference
    is discarded first, then replaced only when its type is present in the private
    workspace ownership record.  Today that record is populated by Fluxo's Google
    OAuth bridge; future providers must register their credential IDs in the same
    workspace entry before they can be attached.

    The return value is deliberately metadata-only.  Missing entries are a client
    resource boundary, not a signal to search the shared n8n inventory.
    """
    owned = _managed_workspace_google_credentials(workspace_id, data_dir)
    owned = {
        str(credential_type): credential
        for credential_type, credential in owned.items()
        if isinstance(credential, dict) and credential.get("id")
    }
    actions: list[dict] = []
    missing: list[dict] = []

    for node in wf.get("nodes") or []:
        schema = _SCHEMAS.get(node.get("type", "")) or {}
        params = node.setdefault("parameters", {})
        existing_types = list((node.get("credentials") or {}).keys())
        node_type = str(node.get("type") or "").lower()

        if any(marker in node_type for marker in ("httprequest", "webhook", "graphql")):
            authentication = str(params.get("authentication") or "none")
            configured_type = (params.get("nodeCredentialType")
                               or params.get("genericAuthType"))
            requested = ([str(configured_type)] if authentication != "none"
                         and configured_type else existing_types)
        else:
            accepted = [str(value) for value in (schema.get("credentials") or []) if value]
            requested = existing_types + [value for value in accepted
                                          if value not in existing_types]

        # A posted workflow is untrusted.  Even a syntactically valid credential ID
        # may belong to a different company on the shared n8n instance.
        node.pop("credentials", None)

        selected_type = next((value for value in requested if value in owned), None)
        if selected_type:
            credential = owned[selected_type]
            node["credentials"] = {selected_type: {
                "id": str(credential["id"]),
                "name": str(credential.get("name") or _svc_name(selected_type)),
            }}
            _align_native_auth(node, selected_type)
            if node_type.endswith(".httprequest"):
                params["authentication"] = "predefinedCredentialType"
                params["nodeCredentialType"] = selected_type
                params.pop("genericAuthType", None)
            actions.append({
                "node": node.get("name"), "type": selected_type,
                "action": "compte explicitement possédé par cet espace Fluxo rattaché",
            })
            continue

        # No credential is required for an unauthenticated HTTP/webhook node or for
        # a node whose schema has no credential contract.
        if requested:
            missing.append({
                "node": str(node.get("name") or "étape sans nom")[:120],
                "credential_types": sorted(set(requested))[:8],
                "category": "client_resource",
            })

    return {"ok": not missing, "actions": actions, "missing": missing}


def managed_n8n_public_status(workspace_id: str | None = None) -> dict:
    """Return safe managed-mode readiness for the browser, without any secrets."""
    config = managed_n8n_config()
    credentials = (_managed_workspace_google_credentials(workspace_id)
                   if workspace_id else
                   (_load_managed_google_state().get("credentials") or {}))
    return {
        "enabled": bool(config),
        "google_connected": (google_workspace_connected(workspace_id)
                             if workspace_id else google_local_pilot_connected()),
        "google_synced": len(credentials) == len(_MANAGED_GOOGLE_CREDENTIALS),
        "credential_types": sorted(credentials),
    }


# User-Agent de navigateur : le WAF Cloudflare de Make renvoie 403 (erreur 1010,
# browser_signature_banned) sur les requêtes API dont l'UA n'est pas un navigateur,
# notamment les POST. Ce n'est pas de l'évasion : appel légitime, compte de l'utilisateur,
# son propre jeton ; Cloudflare bloque à tort les UA non-navigateur (ex : python-urllib).
_MAKE_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def _make_api(zone: str, token: str, path: str, method: str = "GET", body=None):
    """Appel de l'API Make (v2). Zone = eu1/eu2/us1/us2 (ou base collée telle quelle)."""
    import re
    import ssl
    import urllib.request
    # zone STRICTEMENT alphanumérique : garantit que l'hôte reste *.make.com et que le
    # jeton ne puisse pas fuir vers un autre hôte via un '@'/'#' injecté dans la zone.
    z = re.sub(r"[^a-z0-9]", "", (zone or "eu2").strip().lower()) or "eu2"
    base = f"https://{z}.make.com/api/v2"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={
        "Authorization": f"Token {token}", "Accept": "application/json",
        "Content-Type": "application/json", "User-Agent": _MAKE_UA})
    ctx = _verified_tls_context()
    try:
        with urllib.request.urlopen(req, timeout=25, context=ctx) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw or "{}")
        except json.JSONDecodeError:
            return e.code, {"message": raw[:200]}
    except Exception as e:  # noqa: BLE001
        return 0, {"message": str(e)[:200]}


def platform_verify(kind: str, cfg: dict) -> dict:
    """Valide POUR DE VRAI la connexion à une plateforme d'automatisation, en appelant
    sa vraie API. On ne renvoie 'connecté' que si le service répond 200 aux identifiants.
    ok=True connecté, ok=False refusé/erreur, ok=None non déployable (Zapier)."""
    kind = (kind or "").lower()
    if kind == "n8n":
        url = (cfg.get("url") or "").strip()
        key = (cfg.get("key") or "").strip()
        if not url or not key:
            return {"ok": False, "error": "Adresse et clé API n8n requises."}
        st, d = n8n_api(url, key, "GET", "/workflows?limit=1")
        if st == 200:
            n = len(d.get("data") or [])
            return {"ok": True, "label": "n8n",
                    "detail": f"Connecté. {n} workflow(s) accessibles."}
        if st in (401, 403):
            return {"ok": False, "error": "Clé API n8n refusée (401). Vérifiez la clé."}
        if st == 0:
            return {"ok": False, "error": "n8n injoignable. Vérifiez l'adresse "
                    "(https://votre-espace.app.n8n.cloud)."}
        return {"ok": False, "error": (str(d.get("message") or f"HTTP {st}"))[:180]}
    if kind == "make":
        zone = cfg.get("zone") or "eu2"
        token = (cfg.get("token") or "").strip()
        if not token:
            return {"ok": False, "error": "Jeton d'API Make requis (Make : Profil → API)."}
        st, d = _make_api(zone, token, "/users/me")
        if st == 200:
            au = d.get("authUser") or d.get("data") or d or {}
            who = au.get("name") or au.get("email") or "compte Make"
            return {"ok": True, "label": "Make", "detail": f"Connecté : {who}."}
        if st in (401, 403):
            return {"ok": False, "error": "Jeton Make refusé (401). Vérifiez le jeton "
                    "et la zone (eu1/eu2/us1/us2)."}
        if st == 0:
            return {"ok": False, "error": "Zone Make injoignable. Choisissez la bonne "
                    "zone (eu1/eu2/us1/us2)."}
        return {"ok": False, "error": (str(d.get("message") or f"HTTP {st}"))[:180]}
    if kind == "zapier":
        # HONNÊTE : Zapier n'expose PAS d'API publique pour lister/créer les Zaps d'un
        # utilisateur. Le déploiement automatique y est donc impossible. On l'assume.
        return {"ok": None, "label": "Zapier",
                "detail": "Zapier ne permet pas le déploiement automatique (aucune API "
                          "publique de création de Zap). Fluxo fournira un guide de "
                          "montage pas à pas, et un déclencheur par webhook si besoin."}
    return {"ok": False, "error": "Plateforme inconnue."}


# l'API publique n8n rejette tout champ non prévu, on ne garde que les autorisés
_NODE_KEYS = {"id", "name", "type", "typeVersion", "position", "parameters",
              "credentials", "disabled", "notes", "notesInFlow", "color",
              "continueOnFail", "alwaysOutputData", "executeOnce", "retryOnFail",
              "maxTries", "waitBetweenTries", "onError", "webhookId"}
_SETTINGS_KEYS = {"saveExecutionProgress", "saveManualExecutions",
                  "saveDataErrorExecution", "saveDataSuccessExecution",
                  "executionTimeout", "errorWorkflow", "timezone", "executionOrder"}


def sanitize_wf(wf: dict) -> dict:
    nodes = [{k: v for k, v in (n or {}).items() if k in _NODE_KEYS}
             for n in wf.get("nodes", [])]
    settings = {k: v for k, v in (wf.get("settings") or {}).items()
                if k in _SETTINGS_KEYS}
    return {"name": wf.get("name") or "Automatisation Fluxo",
            "nodes": nodes, "connections": wf.get("connections") or {},
            "settings": settings}


def n8n_run_outputs(url: str, key: str, workflow_id: str) -> dict:
    """Lit la dernière exécution du workflow et renvoie, PAR node, ses items de SORTIE
    réels {node: [items]}. Sert à la complétion OAuth : après connexion + run, on
    récupère la vraie donnée d'un node à compte pour réparer le traitement d'après."""
    st, data = n8n_api(url, key, "GET",
                       f"/executions?workflowId={workflow_id}&limit=1&includeData=true")
    if st != 200:
        return {}
    lst = (data.get("data") or []) if isinstance(data, dict) else []
    if not lst:
        return {}
    run = ((lst[0].get("data") or {}).get("resultData") or {}).get("runData") or {}
    out = {}
    for name, runs in run.items():
        r0 = (runs or [{}])[0] if runs else {}
        try:
            out[name] = r0["data"]["main"][0]
        except Exception:  # noqa: BLE001
            pass
    return out


def n8n_latest_execution(url: str, key: str, workflow_id: str) -> dict:
    """Lit la DERNIÈRE exécution d'un workflow dans le n8n du client (LECTURE SEULE,
    on ne déclenche RIEN) et renvoie l'état par node : ok / erreur (+message) / vide.
    C'est la vérif des nodes à COMPTE (Gmail, Sheets…) qu'on ne peut pas micro-
    exécuter : on lit ce que le VRAI run n8n a produit. Complète le « faire le reste
    après connexion » : l'utilisateur lance son workflow dans n8n, on lit le résultat."""
    st, data = n8n_api(url, key, "GET",
                       f"/executions?workflowId={workflow_id}&limit=1&includeData=true")
    if st != 200:
        return {"ok": False, "error": f"n8n a répondu HTTP {st}"}
    lst = (data.get("data") or []) if isinstance(data, dict) else []
    if not lst:
        return {"ok": True, "ran": False, "nodes": [],
                "msg": "Aucune exécution enregistrée, lancez le workflow une fois dans n8n."}
    e = lst[0]
    rd = ((e.get("data") or {}).get("resultData")) or {}
    run = rd.get("runData") or {}
    top = rd.get("error") or {}
    fail = (top.get("node") or {}).get("name") if isinstance(top.get("node"), dict) else None
    nodes = []
    for name, runs in run.items():
        r0 = (runs or [{}])[0] if runs else {}
        if r0.get("error"):
            nodes.append({"node": name, "status": "error",
                          "msg": (r0["error"].get("message") or "erreur").strip()[:160]})
        else:
            try:
                items = len(((r0.get("data") or {}).get("main") or [[]])[0])
            except Exception:  # noqa: BLE001
                items = 0
            sample = ""
            try:
                first = ((r0.get("data") or {}).get("main") or [[]])[0][0]
                sample = json.dumps((first or {}).get("json", first),
                                    ensure_ascii=False, indent=1)[:900]
            except Exception:  # noqa: BLE001
                sample = ""
            nodes.append({"node": name,
                          "status": "ok" if items else "empty",
                          "count": items, "sample": sample,
                          "msg": (f"{items} élément(s) produit(s)" if items
                                  else "0 élément (sortie vide)")})
    return {"ok": True, "ran": True, "status": e.get("status"),
            "started": e.get("startedAt"), "failing_node": fail,
            "error": (top.get("message") or "").strip()[:160], "nodes": nodes}


# Hôtes d'API -> service (pour un httpRequest en auth générique vers un service connu).
_HOST_SERVICE = {
    "api.hubapi.com": "hubspot", "api.airtable.com": "airtable",
    "slack.com": "slack", "api.notion.com": "notion",
    "api.stripe.com": "stripe", "api.telegram.org": "telegram",
    "api.pipedrive.com": "pipedrive",
}
# Service -> types de credentials ACCEPTÉS, par ordre de préférence.
_SERVICE_CRED = {
    "hubspot": ["hubspotApi", "hubspotAppToken", "hubspotOAuth2Api"],
    "airtable": ["airtableTokenApi", "airtableApi", "airtableOAuth2Api"],
    "slack": ["slackApi", "slackOAuth2Api"], "notion": ["notionApi", "notionOAuth2Api"],
    "stripe": ["stripeApi"], "telegram": ["telegramApi"],
    "pipedrive": ["pipedriveApi", "pipedriveOAuth2Api"],
}


def _client_dry_run(wf: dict, url: str, key: str, ask: str = "",
                    managed_workspace_id: str | None = None) -> dict:
    """TEST À BLANC chez le client : lectures réelles avec SES comptes, envois
    capturés, jugé par le MÊME juge que le réel. Utilisé par /api/dry-run ET par
    le build automatiquement quand le n8n client est connecté (décision 19/07 :
    les « conditionnels » doivent se vider aussi pour un client random)."""
    import sys as _s
    import time as _t
    import uuid as _u
    _s.path.insert(0, str(EVAL))
    from sandbox import extraire_captures, sandboxifier
    raw_url = (url or "").strip()
    if not (wf.get("nodes") and raw_url and key):
        return {"ok": False, "error": "workflow, n8n_url et api_key requis"}
    # L'utilisateur colle souvent l'URL visible de l'éditeur
    # (https://hote/home/workflows). L'API était déjà normalisée par n8n_api, mais le
    # webhook était appelé sur /home/workflows/webhook/... -> 404 systématique.
    allow_private = _private_n8n_pair_allowed(raw_url, key)
    try:
        url = n8n_base(raw_url, allow_private=allow_private,
                        resolve=not allow_private)
    except ValueError:
        return {"ok": False, "error": "adresse n8n refusée par la politique de sécurité"}
    if managed_workspace_id:
        # The n8n authority is shared: a global inventory would expose another
        # company's account. Bind solely from Fluxo's workspace ownership map and
        # stop before importing anything when a required account is absent.
        binding = bind_managed_workspace_credentials(wf, managed_workspace_id)
        if not binding["ok"]:
            return {
                "ok": False,
                "statut": "client_resource_missing",
                "category": "client_resource",
                "error": "un ou plusieurs comptes requis ne sont pas connectés à cet espace Fluxo",
                "missing_resources": binding["missing"],
            }
    else:
        try:
            _idx = _client_cred_index(url, key)
            _fix_service_substitution(wf, _idx)
            reconcile_credentials(url, key, wf)
        except Exception:  # noqa: BLE001
            pass
    _wfs, _caps = sandboxifier(wf)
    _path = f"fluxo-dry-{_u.uuid4().hex[:10]}"
    _trigs = [n for n in _wfs["nodes"]
              if "trigger" in (n.get("type") or "").lower()
              or (n.get("type") or "").endswith(".webhook")]
    _roots = []
    for _tg in _trigs:
        for arr in (_wfs.get("connections", {}).pop(_tg["name"], {})
                    .get("main") or []):
            _roots += [l["node"] for l in (arr or []) if l.get("node")]
    _wfs["nodes"] = [n for n in _wfs["nodes"] if n not in _trigs]
    _wfs["nodes"].insert(0, {"id": "dry-wh", "name": "Fluxo Dry Webhook",
        "type": "n8n-nodes-base.webhook", "typeVersion": 2,
        "position": [-300, 0], "webhookId": str(_u.uuid4()),
        "parameters": {"httpMethod": "GET", "path": _path,
                       "responseMode": "lastNode", "options": {}}})
    _wfs.setdefault("connections", {})["Fluxo Dry Webhook"] = {
        "main": [[{"node": r, "type": "main", "index": 0} for r in _roots]]}
    _clean = {k: _wfs[k] for k in ("name", "nodes", "connections", "settings")
              if k in _wfs}
    _clean.setdefault("name", "Fluxo test à blanc")
    _clean.setdefault("settings", {})
    _st, _d = n8n_api(url, key, "POST", "/workflows", _clean)
    if _st not in (200, 201):
        return {"ok": False, "error": f"création refusée HTTP {_st}: " + str(_d)[:160]}
    _wid = (_d.get("data") or _d).get("id")
    try:
        _sa, _da = n8n_api(url, key, "POST", f"/workflows/{_wid}/activate")
        if _sa not in (200, 201):
            return {"ok": False, "statut": "activation_refusee",
                    "error": f"activation refusée HTTP {_sa}: " + str(_da)[:160],
                    "envois_neutralises": _caps, "captures": []}
        import ssl as _ssl
        import urllib.error as _ue
        import urllib.request as _ur
        _triggered, _trigger_error = False, ""
        for _attempt in range(6):
            if _attempt:
                _t.sleep(min(0.75 * _attempt, 2.5))
            try:
                with _open_n8n_no_redirect(f"{url}/webhook/{_path}", timeout=60):
                    _triggered = True
                    break
            except _ue.HTTPError as _exc:
                # Un HTTP 5xx peut être le résultat du workflow : l'exécution existe
                # alors et sera lue ci-dessous. Un 404 juste après activate signifie
                # que n8n n'a pas encore enregistré le webhook : on retente.
                _trigger_error = f"webhook HTTP {_exc.code}"
                if _exc.code != 404:
                    _triggered = True
                    break
            except Exception as _exc:  # noqa: BLE001
                _trigger_error = str(_exc)[:120]
        _t.sleep(2)
        _se, _ex = n8n_api(url, key, "GET", f"/executions?workflowId={_wid}&limit=1")
        _run, _caps_out, _status, _detail = {}, [], "inconnu", {}
        if _se == 200 and (_ex.get("data") or []):
            _eid = _ex["data"][0]["id"]
            _sd, _dd = n8n_api(url, key, "GET", f"/executions/{_eid}?includeData=true")
            _detail = _dd
            _status = _dd.get("status") or _ex["data"][0].get("status")
            _run = (((_dd.get("data") or {}).get("resultData") or {}).get("runData") or {})
            _caps_out = extraire_captures(_run)
        _verdict = None
        if ask:
            try:
                from validator_client import validate as _vc
                _fake_exec = [{"node": c.get("noeud"), "status": "ok"} for c in _caps_out]
                _out_txt = " | ".join(str(c.get("contenu") or "")[:600]
                                      for c in _caps_out)[:2500]
                _verdict = _vc(ask, wf, _fake_exec, _out_txt)
            except Exception:  # noqa: BLE001
                _verdict = None
        result = {"ok": _status == "success", "statut": _status,
                  "captures": _caps_out, "envois_neutralises": _caps,
                  "verdict_client": _verdict,
                  "message": f"{len(_caps_out)} envoi(s) capturé(s) — rien n'est "
                             "parti, voici ce qui SERAIT arrivé, jugé comme si "
                             "c'était reçu."}
        if _status != "success":
            _runtime_error = (((_detail.get("data") or {}).get("resultData") or {})
                              .get("error") or {})
            _runtime_text = " ".join(str(_runtime_error.get(k) or "")
                                     for k in ("message", "description")).lower()
            _quota_block = any(h in _runtime_text for h in (
                "quota exceeded", "too many requests", "rate limit",
                "resource_exhausted", "resource exhausted",
            ))
            if _quota_block:
                # Le graphe n'est pas rouge : le fournisseur a refusé l'appel pour ce
                # compte précis. C'est re-testable après réinitialisation/augmentation
                # du quota et doit être séparé des défauts de code dans les métriques.
                result["environment_blocked"] = True
                result["error"] = ("quota/rate-limit du fournisseur atteint pendant "
                                   "le test ; workflow à revalider dès le retour du quota, "
                                   "sans erreur structurelle attribuée au graphe")
            else:
                result["error"] = ("le test à blanc n'a pas produit une exécution n8n "
                                   f"réussie (statut : {_status})")
            if not _triggered and _trigger_error:
                result["error"] += f" ; déclenchement : {_trigger_error}"
        if isinstance(_verdict, dict) and _verdict.get("verdict") == "echec":
            result["ok"] = False
            result["error"] = "le juge client a rejeté le résultat du test à blanc"
        return result
    finally:
        try:
            n8n_api(url, key, "POST", f"/workflows/{_wid}/deactivate")
            n8n_api(url, key, "DELETE", f"/workflows/{_wid}")
        except Exception:  # noqa: BLE001
            pass


def _client_cred_index(url: str, key: str) -> dict:
    """type de credential -> [{id, name}] présents dans le n8n DU CLIENT. Ne lit que
    les ÉTIQUETTES (l'API n8n ne renvoie jamais les secrets : data est en écriture
    seule). Lecture éphémère, aucun stockage."""
    st, d = n8n_api(url, key, "GET", "/credentials?limit=200")
    idx: dict = {}
    if st == 200:
        # LE PLUS RÉCENT D'ABORD (workflow Léo 19/07 : à types égaux, la réconciliation
        # prenait un vieux bot Telegram mort au lieu du compte frais — le credential le
        # plus récemment mis à jour est le plus probablement vivant).
        rows = sorted((d.get("data") or []),
                      key=lambda c: str(c.get("updatedAt") or ""), reverse=True)
        for c in rows:
            t = c.get("type")
            if t:
                idx.setdefault(t, []).append({"id": c.get("id"), "name": c.get("name")})
    return idx


def _svc_name(cred_type: str) -> str:
    """Type de credential n8n -> nom de service lisible (gmailOAuth2 -> Gmail)."""
    special = {"googlePalmApi": "Gemini", "hubspotAppToken": "HubSpot",
               "hubspotApi": "HubSpot", "slackApi": "Slack", "notionApi": "Notion",
               "telegramApi": "Telegram", "airtableTokenApi": "Airtable",
               "stripeApi": "Stripe", "quickBooksOAuth2Api": "QuickBooks",
               "openAiApi": "OpenAI"}
    if cred_type in special:
        return special[cred_type]
    base = (cred_type or "").replace("OAuth2Api", "").replace("OAuth2", "") \
        .replace("TokenApi", "").replace("AppToken", "").replace("Api", "")
    base = base.replace("google", "Google ") if base.lower().startswith("google") else base
    return base[:1].upper() + base[1:] if base else cred_type


def _available_accounts_block(url: str, key: str,
                              credential_index: dict | None = None) -> str:
    """Contexte de GÉNÉRATION : les services que l'utilisateur a DÉJÀ connectés dans son
    n8n (étiquettes seulement). Le générateur préfère ces outils quand la demande
    n'impose rien. C'est l'adaptation à sa stack, sans jamais voir un secret."""
    try:
        # Dedicated/BYO n8n: its inventory belongs to this customer. Managed n8n:
        # callers must pass the workspace-owned subset and never enumerate the
        # shared instance when preparing generation context.
        idx = (_client_cred_index(url, key) if credential_index is None
               else credential_index)
    except Exception:  # noqa: BLE001
        return ""
    if not idx:
        return ""
    # on ignore les types d'AUTH génériques (pas des services) : httpHeaderAuth,
    # httpQueryAuth, httpMultipleHeadersAuth, oAuth2Api nu...
    _noise = ("httpheaderauth", "httpqueryauth", "httpmultipleheadersauth",
              "httpbasicauth", "httpdigestauth", "httpcustomauth", "oauth2api")
    names = sorted({_svc_name(t) for t in idx
                    if t and t.lower() not in _noise})
    return ("\n\n=== COMPTES DÉJÀ CONNECTÉS DANS LE n8n DE L'UTILISATEUR ===\n"
            + ", ".join(names)
            + "\nQuand la demande n'impose PAS un outil précis (canal de notification, "
            "stockage, tableur...), PRÉFÈRE ces services-là. N'utilise pas un service "
            "que l'utilisateur n'a pas si l'un de ceux-ci fait le travail.")


def _align_native_auth(n: dict, credential_type: str) -> None:
    """Align a native service node's auth selector with its credential variant."""
    node_type = str(n.get("type") or "").lower()
    params = n.setdefault("parameters", {})
    if node_type.endswith(".hubspot"):
        mode = {
            "hubspotApi": "apiKey",
            "hubspotAppToken": "appToken",
            "hubspotOAuth2Api": "oAuth2",
        }.get(credential_type)
        if mode:
            params["authentication"] = mode
    elif node_type.endswith(".notion"):
        mode = {
            "notionApi": "apiKey",
            "notionOAuth2Api": "oAuth2",
        }.get(credential_type)
        if mode:
            params["authentication"] = mode


def reconcile_credentials(url: str, key: str, wf: dict) -> list:
    """AU DÉPLOIEMENT : on connaît enfin le n8n DU CLIENT. Pour chaque nœud à compte
    non branché, si le client possède déjà un compte du bon type — ou d'un type
    ÉQUIVALENT pour le même service (ex : nœud en auth générique httpHeaderAuth vers
    api.hubapi.com alors que le client a un hubspotAppToken) — on l'attache/échange
    AUTOMATIQUEMENT, sans IA, avant de pousser. Renvoie la liste des actions faites."""
    idx = _client_cred_index(url, key)
    if not idx:
        return []
    actions = []

    def _present(types):
        for t in types:
            if idx.get(t):
                return t, idx[t][0]
        return None, None

    for n in wf.get("nodes") or []:
        if any((v or {}).get("id") for v in (n.get("credentials") or {}).values()):
            continue                                  # déjà branché
        t = str(n.get("type") or "").lower()
        p = n.setdefault("parameters", {})
        # 1) HTTP exceptionnel vers un service connu : rattacher le compte dédié en
        # auth générique OU prédéfinie. La porte native_node interdit séparément les
        # HTTP que le node natif sait faire ; ce chemin reste pour ses vraies lacunes.
        if t.endswith(".httprequest") and str(p.get("authentication")) in (
                "genericCredentialType", "predefinedCredentialType"):
            url_field = str(p.get("url") or "")
            svc = next((s for h, s in _HOST_SERVICE.items() if h in url_field), None)
            if svc:
                ct, cred = _present(_SERVICE_CRED.get(svc, []))
                if ct:
                    was_generic = p.get("authentication") == "genericCredentialType"
                    p["authentication"] = "predefinedCredentialType"
                    p["nodeCredentialType"] = ct
                    p.pop("genericAuthType", None)
                    # Supprime uniquement les en-têtes d'auth écrits à la main ; garde
                    # Notion-Version/Content-Type et les autres en-têtes métier.
                    if was_generic:
                        hp = p.get("headerParameters")
                        if isinstance(hp, dict) and isinstance(hp.get("parameters"), list):
                            hp["parameters"] = [h for h in hp["parameters"]
                                if str((h or {}).get("name") or "").lower() not in
                                ("authorization", "x-api-key", "apikey", "api-key")]
                    n["credentials"] = {ct: {"id": cred["id"], "name": cred["name"]}}
                    actions.append({"node": n.get("name"), "type": ct,
                                    "action": f"compte {svc} du client rattaché "
                                              "(HTTP exceptionnel authentifié)"})
                continue
        # 2) nœud de service standard : type accepté par son schéma, présent chez le client
        s = _SCHEMAS.get(n.get("type", "")) or {}
        accepted = list(s.get("credentials") or [])
        # préférer OAuth2 pour les comptes perso (gmail...) comme _node_cred_types
        oauth = [c for c in accepted if "oauth2" in c.lower()]
        ordered = (oauth + [c for c in accepted if c not in oauth]) or []
        ct, cred = _present(ordered)
        if ct:
            n["credentials"] = {ct: {"id": cred["id"], "name": cred["name"]}}
            _align_native_auth(n, ct)
            actions.append({"node": n.get("name"), "type": ct,
                            "action": "compte existant du client rattaché"})
    return actions


def deploy_to_n8n(url: str, key: str, wf: dict,
                  managed_workspace_id: str | None = None) -> dict:
    """Pousse le workflow vérifié dans le n8n du client, l'active, renvoie le lien."""
    allow_private = _private_n8n_pair_allowed(url, key)
    try:
        origin = n8n_base(url, allow_private=allow_private,
                           resolve=not allow_private)
    except ValueError:
        return {"ok": False, "error": "adresse n8n refusée par la politique de sécurité"}
    # LE DÉTERMINISTE A LE DERNIER MOT — AUSSI AU DÉPLOIEMENT. L'artefact arrive du
    # NAVIGATEUR (le front garde le workflow d'un build antérieur et le poste tel quel) :
    # un artefact généré AVANT une réparation corrective peut être redéployé périmé (vu en
    # réel : build #15 = redéploiement d'un artefact d'avant le fix $input.item, 10 min
    # après le déploiement du fix). Toutes les réparations sont idempotentes -> sans effet
    # sur un artefact déjà propre.
    try:
        if _deterministic_reheal(wf):
            pass   # réparations appliquées silencieusement (le résultat reste identique
                   # pour un artefact propre ; un artefact périmé est mis à niveau)
    except Exception:  # noqa: BLE001
        pass
    # GARDIEN : si le client a installé « Fluxo Gardien », chaque workflow déployé
    # lui est relié (settings.errorWorkflow) -> les erreurs en production remontent
    # et les classes connues se réparent automatiquement. Idée utilisateur 18/07.
    try:
        _st, _gl = n8n_api(url, key, "GET", "/workflows?limit=100")
        for _w in ((_gl.get("data") or []) if _st == 200 else []):
            if str(_w.get("name")) == "Fluxo Gardien":
                wf.setdefault("settings", {})["errorWorkflow"] = str(_w.get("id"))
                break
    except Exception:  # noqa: BLE001
        pass
    if managed_workspace_id:
        # Never inspect/reconcile against the global credential inventory of a
        # shared managed n8n instance. It contains accounts from other companies.
        binding = bind_managed_workspace_credentials(wf, managed_workspace_id)
        if not binding["ok"]:
            return {
                "ok": False,
                "category": "client_resource",
                "error": "un ou plusieurs comptes requis ne sont pas connectés à cet espace Fluxo",
                "missing_resources": binding["missing"],
            }
        reconciled = binding["actions"]
    else:
        try:
            _idx = _client_cred_index(url, key)
            if _fix_service_substitution(wf, _idx):
                pass   # service substitué selon les comptes RÉELS du client
            if _fix_cred_variant(wf, _idx):
                pass   # variante de credential alignée sur l'inventaire réel
        except Exception:  # noqa: BLE001
            pass
        # A dedicated/BYO n8n inventory belongs entirely to this customer.
        reconciled = reconcile_credentials(url, key, wf)
    # la réconciliation peut n'attacher qu'UN nœud d'un type : les frères héritent
    # (vu Pilotage : 1er Slack équipé, les 2 autres vides -> activation refusée)
    try:
        _fix_missing_sibling_credential(wf)
    except Exception:  # noqa: BLE001
        pass
    payload = sanitize_wf(wf)
    st, d = n8n_api(url, key, "POST", "/workflows", payload)
    if st not in (200, 201):
        return {"ok": False, "error": (d.get("message") or f"HTTP {st}")[:200]}
    wid = str((d.get("data") or d).get("id") or "")
    if not _N8N_OPAQUE_ID.fullmatch(wid):
        return {"ok": False, "error": "n8n a renvoyé un identifiant de workflow invalide"}
    st2, _ = n8n_api(url, key, "POST", f"/workflows/{wid}/activate")
    result = {"ok": True, "id": wid, "active": st2 == 200,
              "reconciled": reconciled}
    if managed_workspace_id is None:
        result["editor"] = origin + f"/workflow/{wid}"
    return result

# ═══════════════ Export multi-plateforme : Make (blueprint) + Zapier (guide) ═══════════════
# Identifiants de modules Make VÉRIFIÉS sur de vrais exports (repo officiel integromat/
# make-skills + exports communautaires). Ceux inférés du nommage Make sont signalés
# comme "flag" et remontés à l'utilisateur comme points à vérifier après import.
def _mk_short(t: str) -> str:
    return (t or "").lower().split(".")[-1]


def _make_module_for(node: dict):
    """(module, version, flag) pour un node n8n. module=None -> pas d'équivalent module
    (déclencheur horaire, passage). flag signale un cas à remonter à l'utilisateur."""
    t = (node.get("type") or "").lower()
    op = str((node.get("parameters") or {}).get("operation") or "").lower()
    if "scheduletrigger" in t or t.endswith(".cron"):
        return None, None, "sched"
    if "manualtrigger" in t or "noop" in t or "merge" in t:
        return None, None, None
    if "webhook" in t:
        return "gateway:CustomWebHook", 1, None
    if "httprequest" in t:
        return "http:ActionSendData", 3, None
    if "gmail" in t:
        return "google-email:ActionSendEmail", 2, None
    if "emailsend" in t or _mk_short(t) == "emailsend":
        return "email:ActionSendEmail", 7, None
    if "slack" in t:
        return "slack:CreateMessage", 4, None
    if "googlesheets" in t:
        if op in ("append", "appendorupdate", "create"):
            return "google-sheets:addRow", 2, None
        if op == "update":
            return "google-sheets:updateRow", 2, None
        if op in ("read", "lookup", "get", "getall"):
            return "google-sheets:watchRows", 2, "sheets_read"
        return "google-sheets:watchRows", 2, None
    if "rssfeedread" in t:
        # Make n'a pas de module RSS : on lit le flux en HTTP (l'URL du flux est le param url)
        return "http:ActionSendData", 3, "rss_http"
    if _mk_short(t) == "set":
        return "util:SetVariable2", 1, None
    if "code" in t or "function" in t:
        return "util:SetVariable2", 1, "code"
    if _mk_short(t) in ("if", "switch"):
        return "builtin:BasicRouter", 1, "branch"
    return "util:SetVariable2", 1, "unknown"


def _make_mapper(node: dict, module: str) -> dict:
    """Mapper Make = entrées dynamiques. On y porte les VRAIES valeurs du node n8n
    (URL, destinataire...) ; le reste (connexions, feuille) se choisit dans Make."""
    p = node.get("parameters") or {}
    if module == "http:ActionSendData":
        method = str(p.get("method") or "get").lower()
        m = {"url": p.get("url") or "", "method": method, "headers": [], "qs": [],
             "parseResponse": True}
        body = p.get("jsonBody") or p.get("body")
        if body and method != "get":
            m["bodyType"] = "raw"
            m["contentType"] = "application/json"
            m["data"] = body if isinstance(body, str) else json.dumps(body)
        return m
    if module in ("google-email:ActionSendEmail", "email:ActionSendEmail"):
        to = p.get("sendTo") or p.get("toEmail") or p.get("to") or ""
        return {"to": [to] if to else [], "subject": p.get("subject") or "",
                "content": p.get("message") or p.get("text") or p.get("html") or ""}
    if module == "slack:CreateMessage":
        return {"channel": p.get("channel") or p.get("channelId") or "",
                "text": p.get("text") or p.get("message") or ""}
    if module == "util:SetVariable2":
        return {"name": (node.get("name") or "variable")[:40], "scope": "roundtrip",
                "value": ""}
    return {}


def wf_to_make_blueprint(wf: dict, zone: str = "eu2.make.com"):
    """Transpile un workflow (format n8n) en blueprint Make IMPORTABLE {name, flow, metadata}.
    Renvoie (blueprint, caveats). Linéaire par ordre topologique ; les branchements sont
    posés en routeur et signalés (Make les reconstruit à la main)."""
    order, by, _ = _ce_order(wf)
    flow: list[dict] = []
    caveats: list[str] = []
    x = 0
    for name in order:
        node = by.get(name) or {}
        mod, ver, flag = _make_module_for(node)
        nm = node.get("name") or "Étape"
        if mod is None:
            if flag == "sched":
                caveats.append("Déclencheur horaire : réglez la fréquence sur l'horloge "
                               "du scénario dans Make après l'import.")
            continue
        if flag == "code":
            caveats.append(f"« {nm} » exécutait du code (JavaScript). Make n'a pas de "
                           "module code sur les forfaits standard : reproduisez cette "
                           "étape avec les fonctions Make (ou passez par Zapier, qui a "
                           "un module Code).")
        elif flag == "rss_http":
            caveats.append(f"« {nm} » (RSS) : Make n'a pas de module RSS, le flux est lu "
                           "en HTTP. Vous récupérez le XML brut, à parser dans Make.")
        elif flag == "sheets_read":
            caveats.append(f"« {nm} » (lecture Google Sheets) : posé en « Watch Rows », "
                           "ajustez selon que vous voulez surveiller ou rechercher.")
        elif flag == "branch":
            caveats.append(f"« {nm} » est un branchement conditionnel : l'export le pose "
                           "en routeur vide, reconstruisez les conditions dans Make.")
        elif flag == "unknown":
            caveats.append(f"« {nm} » n'a pas d'équivalent Make direct : posé en variable, "
                           "à remplacer par le bon module.")
        mid = len(flow) + 1
        item = {
            "id": mid, "module": mod, "version": ver,
            "parameters": ({"handleErrors": False, "useNewZLibDeCompress": True}
                           if mod == "http:ActionSendData" else {}),
            "mapper": _make_mapper(node, mod),
            "metadata": {"designer": {"x": x, "y": 0, "name": nm}},
        }
        if mod == "builtin:BasicRouter":
            item["mapper"] = None
            item["routes"] = []
        flow.append(item)
        x += 300
    z = zone if ".make.com" in zone else f"{zone}.make.com"
    bp = {
        "name": wf.get("name") or "Automatisation Fluxo",
        "flow": flow,
        "metadata": {
            "instant": bool(flow) and flow[0]["module"] == "gateway:CustomWebHook",
            "version": 1,
            "scenario": {"roundtrips": 1, "maxErrors": 3, "autoCommit": True,
                         "autoCommitTriggerLast": True, "sequential": False, "slots": None,
                         "confidential": False, "dataloss": False, "dlq": False,
                         "freshVariables": False},
            "designer": {"orphans": []}, "zone": z,
        },
    }
    return bp, list(dict.fromkeys(caveats))


def _zapier_for(node: dict):
    """(app, event, role, config, note) pour un node n8n. app=None -> étape ignorée."""
    t = (node.get("type") or "").lower()
    p = node.get("parameters") or {}
    op = str(p.get("operation") or "").lower()
    if "scheduletrigger" in t or t.endswith(".cron"):
        return ("Schedule by Zapier", "Every Day / Hour / Week", "trigger",
                {"réglage": "choisissez l'intervalle le plus proche de votre horaire"},
                "Zapier planifie par intervalle (jour/heure), pas en cron exact.")
    if "manualtrigger" in t or "noop" in t or "merge" in t:
        return None, None, None, None, None
    if "webhook" in t:
        return ("Webhooks by Zapier", "Catch Hook", "trigger",
                {"URL": "Zapier vous donne une URL à coller dans l'outil déclencheur"}, None)
    if "httprequest" in t:
        return ("Webhooks by Zapier", "Custom Request", "action",
                {"URL": p.get("url") or "", "méthode": str(p.get("method") or "GET").upper()},
                None)
    if "gmail" in t or "emailsend" in t:
        return ("Gmail", "Send Email", "action",
                {"à": p.get("sendTo") or p.get("toEmail") or p.get("to") or "",
                 "objet": p.get("subject") or ""}, None)
    if "slack" in t:
        return ("Slack", "Send Channel Message", "action",
                {"canal": p.get("channel") or p.get("channelId") or ""}, None)
    if "googlesheets" in t:
        ev = "Create Spreadsheet Row"
        if op == "update":
            ev = "Update Spreadsheet Row"
        elif op in ("read", "lookup", "get", "getall"):
            ev = "Lookup Spreadsheet Row"
        return "Google Sheets", ev, "action", {}, None
    if "rssfeedread" in t:
        return ("RSS by Zapier", "New Item in Feed", "trigger",
                {"flux": p.get("url") or ""}, None)
    if "code" in t or "function" in t:
        code = p.get("jsCode") or p.get("functionCode") or ""
        return ("Code by Zapier", "Run JavaScript", "action",
                {"code": code[:2500] if isinstance(code, str) else ""},
                "Zapier a un module Code (contrairement à Make) : votre code s'y "
                "transpose, adaptez les inputData.")
    if _mk_short(t) == "set":
        return ("Formatter by Zapier", "Utilities", "action", {},
                "Souvent inutile : mappez ces champs directement dans l'étape suivante.")
    if _mk_short(t) in ("if", "switch"):
        return ("Filter by Zapier", "Only continue if…", "filter", {},
                "Zapier filtre (arrête si non conforme). Pour de vraies branches, "
                "« Paths » est requis (forfait payant).")
    return ("à définir", "à définir", "action", {},
            f"« {node.get('name') or 'Étape'} » : pas de correspondance Zapier évidente.")


def wf_to_zapier_guide(wf: dict) -> dict:
    """Transpile un workflow en guide de montage Zapier (Zapier n'a PAS d'API de création
    de Zap : c'est un guide déterministe étape par étape, pas un déploiement)."""
    order, by, _ = _ce_order(wf)
    steps, caveats = [], []
    for name in order:
        node = by.get(name) or {}
        app, event, role, cfg, note = _zapier_for(node)
        if app is None:
            continue
        steps.append({"order": len(steps) + 1, "app": app, "event": event,
                      "role": role, "name": node.get("name") or app, "config": cfg or {}})
        if note:
            caveats.append(note)
    return {"steps": steps, "caveats": list(dict.fromkeys(caveats))}


# identifiants VÉRIFIÉS EN DIRECT contre l'API Make (l'API rejette à la création tout
# module inexistant). Ne contient QUE des id confirmés acceptés par Make.
_MAKE_KNOWN_MODULES = {
    "gateway:CustomWebHook", "http:ActionSendData", "http:ActionSendDataBasicAuth",
    "http:ActionSendDataAPIKeyAuth", "http:ActionGetFile", "json:ParseJSON",
    "google-sheets:addRow", "google-sheets:watchRows", "google-sheets:updateRow",
    "google-email:ActionSendEmail", "email:ActionSendEmail", "slack:CreateMessage",
    "util:SetVariable2", "util:SetVariable", "util:GetVariable", "util:TextAggregator",
    "builtin:BasicRouter", "builtin:BasicAggregator", "builtin:BasicFeeder",
}
# identifiants fabriqués / rejetés par Make -> vrai identifiant accepté (testé en direct).
# rss:* et google-sheets:searchRows N'EXISTENT PAS dans l'API Make : la boucle de
# déploiement les retire si le modèle les produit malgré tout.
_MAKE_FAKE_FIX = {
    "slack:SendMessage": "slack:CreateMessage",
    "slack:ActionPostMessage": "slack:CreateMessage",
    "google-sheets:ActionAddRow": "google-sheets:addRow",
    "google-sheets:TriggerWatchRows": "google-sheets:watchRows",
    "gmail:ActionSendEmail": "google-email:ActionSendEmail",
    "gmail:SendEmail": "google-email:ActionSendEmail",
}
_MAKE_DEFAULT_VER = {
    "gateway:CustomWebHook": 1, "http:ActionSendData": 3, "json:ParseJSON": 1,
    "google-sheets:addRow": 2, "google-sheets:watchRows": 2, "google-sheets:updateRow": 2,
    "google-sheets:searchRows": 2, "google-email:ActionSendEmail": 2,
    "email:ActionSendEmail": 7, "slack:CreateMessage": 4, "util:SetVariable2": 1,
    "builtin:BasicRouter": 1,
}


def _make_zone_host(zone: str) -> str:
    import re
    if ".make.com" in (zone or ""):
        return zone
    z = re.sub(r"[^a-z0-9]", "", (zone or "eu2").lower()) or "eu2"
    return f"{z}.make.com"


def _repair_make_blueprint(bp, zone: str, wf: dict | None = None):
    """Valide/normalise un blueprint généré. Renvoie (bp, caveats), ou (None, caveats)
    si irrécupérable (le caller retombe sur le transpileur déterministe)."""
    caveats: list[str] = []
    if not isinstance(bp, dict):
        return None, caveats
    flow = bp.get("flow")
    if not isinstance(flow, list) or not flow:
        return None, caveats
    seen: set[int] = set()
    norm: list[dict] = []
    for i, m in enumerate(flow):
        if not isinstance(m, dict):
            return None, caveats
        mod = m.get("module")
        if not isinstance(mod, str) or ":" not in mod:
            return None, caveats
        if mod in _MAKE_FAKE_FIX:
            caveats.append(f"Module « {mod} » corrigé en « {_MAKE_FAKE_FIX[mod]} ».")
            mod = _MAKE_FAKE_FIX[mod]
        elif mod not in _MAKE_KNOWN_MODULES:
            caveats.append(f"Module « {mod} » non vérifié : à contrôler après import.")
        mid = m.get("id")
        if not isinstance(mid, int) or mid in seen:
            mid = i + 1
        seen.add(mid)
        ver = m.get("version") if isinstance(m.get("version"), int) \
            else _MAKE_DEFAULT_VER.get(mod, 1)
        md = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
        dz = md.get("designer") if isinstance(md.get("designer"), dict) else {}
        name = dz.get("name") or mod.split(":")[-1]
        item = {
            "id": mid, "module": mod, "version": ver,
            "parameters": m.get("parameters") if isinstance(m.get("parameters"), dict) else {},
            "mapper": m.get("mapper") if isinstance(m.get("mapper"), dict) else {},
            "metadata": {"designer": {"x": 300 * i, "y": 0, "name": name}},
        }
        if mod == "builtin:BasicRouter":
            item["mapper"] = None
            item["routes"] = m.get("routes") if isinstance(m.get("routes"), list) else []
        norm.append(item)
    out = {
        "name": bp.get("name") or (wf.get("name") if isinstance(wf, dict) else None)
        or "Automatisation Fluxo",
        "flow": norm,
        "metadata": {
            "instant": norm[0]["module"] == "gateway:CustomWebHook", "version": 1,
            "scenario": {"roundtrips": 1, "maxErrors": 3, "autoCommit": True,
                         "autoCommitTriggerLast": True, "sequential": False, "slots": None,
                         "confidential": False, "dataloss": False, "dlq": False,
                         "freshVariables": False},
            "designer": {"orphans": []}, "zone": _make_zone_host(zone),
        },
    }
    return out, list(dict.fromkeys(caveats))


def _wf_compact(wf: dict) -> str:
    """Résumé compact du workflow n8n pour le prompt (ordre + type + params clés)."""
    order, by, _ = _ce_order(wf)
    lines = []
    for name in order:
        n = by.get(name) or {}
        t = (n.get("type") or "").split(".")[-1]
        p = n.get("parameters") or {}
        keys = {k: p[k] for k in ("url", "method", "operation", "sendTo", "toEmail",
                                  "subject", "channel", "documentId") if p.get(k)}
        lines.append(f"- {name} [{t}]"
                     + (" " + json.dumps(keys, ensure_ascii=False) if keys else ""))
    return "\n".join(lines)


def build_make_native(wf: dict, goal: str = "", zone: str = "eu2"):
    """Génère un scénario Make NATIF (le modèle conçoit à la Make, pas une transposition
    1:1). Replie sur le transpileur déterministe si la sortie est inexploitable.
    Renvoie (blueprint, caveats, mode) où mode ∈ {'native','transpile'}."""
    host = _make_zone_host(zone)
    prompt = (_MAKE_BUILD_SYS.replace("<ZONE>", host)
              + "\n\nOBJECTIF: "
              + (goal or (wf.get("name") if isinstance(wf, dict) else "") or "automatisation")
              + "\n\nWORKFLOW n8n DE RÉFÉRENCE (nœuds dans l'ordre):\n" + _wf_compact(wf)
              + "\n\nBLUEPRINT MAKE:")
    bp = None
    try:
        raw = _gen_capped(prompt, FLASH, cap=90)
        bp = extract_json(raw)
    except Exception:  # noqa: BLE001
        bp = None
    fixed, caveats = _repair_make_blueprint(bp, zone, wf)
    if fixed is None:
        tbp, tcav = wf_to_make_blueprint(wf, zone)
        return tbp, tcav + ["Généré en mode traduction : la génération native n'a pas "
                             "abouti, on est retombé sur la transposition directe."], "transpile"
    return fixed, caveats, "native"


def _make_team_id(zone: str, token: str):
    """Résout le teamId Make (nécessaire pour créer un scénario) sans le demander à
    l'utilisateur : première organisation -> première équipe."""
    st, d = _make_api(zone, token, "/organizations")
    orgs = (d or {}).get("organizations") or []
    if not orgs:
        return None
    org = orgs[0].get("id")
    st2, d2 = _make_api(zone, token, f"/teams?organizationId={org}")
    teams = (d2 or {}).get("teams") or []
    return teams[0].get("id") if teams else None


def deploy_to_make(zone: str, token: str, wf: dict, team_id=None, goal: str = "") -> dict:
    """Crée le scénario dans le Make de l'utilisateur (comme deploy_to_n8n pour n8n).
    Génère en NATIF Make, puis crée le scénario INACTIF (Make l'exige) : l'utilisateur
    connecte ses apps et l'active. blueprint ET scheduling en JSON STRINGIFIÉ."""
    if not token:
        return {"ok": False, "error": "Jeton d'API Make requis (connectez Make dans votre profil)."}
    bp, caveats, mode = build_make_native(wf, goal, zone)
    if not bp.get("flow"):
        return {"ok": False, "error": "Aucune étape transposable vers Make."}
    if team_id is None:
        team_id = _make_team_id(zone, token)
    if not team_id:
        return {"ok": False, "error": "Équipe Make introuvable (vérifiez le jeton)."}
    # VÉRIFICATION RÉELLE : l'API Make valide le blueprint à la création et rejette tout
    # module inexistant (« Module not found 'X' »). On retire le module fautif, on note,
    # et on retente, jusqu'à ce que Make accepte le scénario (ou qu'il ne reste rien).
    import re as _re
    dropped: list[str] = []
    sc, err = {}, ""
    for _ in range(6):
        if not bp.get("flow"):
            err = "Aucun module accepté par Make."
            break
        body = {"teamId": team_id,
                "scheduling": json.dumps({"type": "indefinitely", "interval": 900}),
                "blueprint": json.dumps(bp, ensure_ascii=False)}
        st, d = _make_api(zone, token, "/scenarios?confirmed=true", "POST", body)
        if st in (200, 201):
            sc = (d or {}).get("scenario") or {}
            break
        err = str(d.get("detail") or d.get("message") or f"HTTP {st}")
        m = _re.search(r"Module not found '([^']+)'", err)
        if m and len([x for x in bp["flow"] if x.get("module") == m.group(1)]) < len(bp["flow"]):
            bad = m.group(1)
            bp["flow"] = [x for x in bp["flow"] if x.get("module") != bad]
            dropped.append(bad)
            continue
        break
    if not sc.get("id"):
        return {"ok": False, "error": err[:200], "caveats": caveats, "dropped": dropped}
    if dropped:
        caveats.append("Modules refusés par Make et retirés (à rajouter à la main dans "
                       "Make) : " + ", ".join(dict.fromkeys(dropped)) + ".")
    editor = f"https://{_make_zone_host(zone)}/{team_id}/scenarios/{sc.get('id')}/edit"
    return {"ok": True, "id": sc.get("id"), "active": bool(sc.get("isActive")),
            "editor": editor, "caveats": caveats, "mode": mode, "dropped": dropped}


# crédits: 1 crédit ~ 0,0005 $ ; barème lisible pour l'utilisateur
COST = {"gen": 240, "verif": 90, "fix": 70}  # par unité (ancien barème fixe, remplacé)

# ─────────────────── Modèle de crédits RÉEL (variable, honnête) ───────────────────
# Un crédit reflète le VRAI travail : jetons réellement consommés, pondérés par le
# modèle utilisé. Un build simple (Flash) coûte peu ; un cas difficile escaladé
# (Sonnet/Opus) coûte plus — d'où la variation d'un build à l'autre, calculée et non
# forfaitaire. Barème choisi pour une marge saine sur l'abonnement (voir MEMORY pricing).
# Les modèles hors trio historique sont tarifés dans une classe CONSERVATRICE : un
# budget de campagne peut surestimer, jamais les compter au tarif Flash par accident.
CR_PER_1K_OUT = {
    FLASH: 8,
    MUSE: 20,
    MUSE_CONTRIBUTOR: 9,
    GPT56_LUNA: 8,
    GPT56_TERRA: 20,
    GPT56_SOL: 70,
    SONNET: 34,
    OPUS: 70,
    K27_CODE: 34,
    K25: 70,
    GLM: 70,
    DSPRO: 34,
    KIMI_K3: 70,
}   # crédits / 1000 jetons de SORTIE
CR_IN_FACTOR = 0.2                                  # les jetons d'ENTRÉE pèsent 1/5
CR_PER_NODE_VERIF = 3                               # exécution réelle d'un nœud (données)
CR_BASE_PLAN = 20                                   # analyse + plan (forfait d'entrée)
_MODEL_LABEL = {
    FLASH: "Rapide",
    MUSE: "Spécialiste (Muse via OpenRouter)",
    MUSE_CONTRIBUTOR: "Spécialiste (Muse Contributor)",
    GPT56_LUNA: "Rapide raisonné (Luna medium)",
    GPT56_TERRA: "Renforcé équilibré (Terra medium)",
    GPT56_SOL: "Maximal raisonné (Sol medium)",
    SONNET: "Renforcé (Sonnet)",
    OPUS: "Maximal (Opus)",
    K27_CODE: "Renforcé (Kimi Code)",
    K25: "Maximal (Kimi 2.5)",
    GLM: "Maximal (GLM-5.2)",
    DSPRO: "Renforcé (DeepSeek Pro)",
    KIMI_K3: "Maximal (Kimi K3)",
}

# USD par million de jetons (entrée, sortie). Cette estimation de fournisseur est
# distincte des crédits Fluxo. Les deux routes contrôlées ici sont vérifiées auprès
# de leurs fournisseurs ; les autres valeurs sont le snapshot du banc versionné.
_USD_PER_M_FALLBACK = {
    FLASH: (0.08, 0.18),
    MUSE: (1.25, 4.25),
    MUSE_CONTRIBUTOR: (0.10, 0.20),
    GPT56_LUNA: (0.10, 0.60),
    GPT56_TERRA: (1.00, 6.00),
    GPT56_SOL: (5.00, 30.00),
    SONNET: (2.00, 10.00),
    OPUS: (5.00, 25.00),
    K27_CODE: (0.72, 3.50),
    K25: (0.57, 2.85),
    GLM: (0.50, 3.15),
    DSPRO: (0.435, 0.87),
    KIMI_K3: (3.00, 15.00),
    GPT_OSS_120B: (0.037, 0.17),
    MINIMAX_M3: (0.30, 1.20),
    LAGUNA_S: (0.10, 0.20),
    NEMOTRON_NANO: (0.05, 0.20),
}

# Price refresh is data only: it may update the cost estimate of an exact,
# already-reviewed model identifier, but it can never add a model or change the
# routing cascade. A private cache keeps startup deterministic when OpenRouter
# is unavailable.
try:
    from model_pricing import live_prices as _live_model_prices

    _USD_PER_M, _MODEL_PRICE_SOURCE = _live_model_prices(
        _USD_PER_M_FALLBACK,
        cache_path=DATA / "openrouter_prices.json",
        ttl_seconds=max(60, int(os.environ.get("OPENROUTER_PRICE_TTL_SECONDS", "21600"))),
    )
except Exception:  # pricing telemetry must never prevent a server start
    _USD_PER_M = dict(_USD_PER_M_FALLBACK)
    _MODEL_PRICE_SOURCE = "reviewed-fallback"


def _provider_for(model: str) -> str:
    """Return the billable provider route used by a model."""
    return "meta-direct" if model == MUSE_CONTRIBUTOR else "openrouter"


def _provider_usd(model: str, pin: int, pout: int) -> float | None:
    """Estimate provider cost from measured tokens, or None if price is unknown."""
    price = _USD_PER_M.get(model)
    if price is None:
        return None
    return (max(0, pin) * price[0] + max(0, pout) * price[1]) / 1_000_000


def _credits_llm(model: str, pin: int, pout: int) -> int:
    """Crédits d'un appel LLM = jetons réels pondérés par le modèle (sortie + 1/5 entrée)."""
    w = CR_PER_1K_OUT.get(model, max(CR_PER_1K_OUT.values()))
    return int(round((pout + CR_IN_FACTOR * pin) / 1000.0 * w))


class BuildMeter:
    """Compteur crédits/jetons TEMPS RÉEL, agrégé par phase, écrit en direct dans j['costs'].
    Le client lit j['costs'] à chaque poll -> les lignes se cochent et le total monte au fur
    et à mesure du VRAI travail (pas d'estimation forfaitaire)."""

    def __init__(self, j: dict, *, base_credits: int = CR_BASE_PLAN):
        self.j = j
        self.base_credits = max(0, int(base_credits))
        self.tok = {"gen": 0, "verif": 0, "fix": 0}
        self.cr = {"gen": 0, "verif": 0, "fix": 0}
        self.calls = {"gen": 0, "verif": 0, "fix": 0}
        self.node_verif = 0
        self.model_id = FLASH
        self.model = _MODEL_LABEL[FLASH]
        self.trace: list[dict] = []
        self.done = {"gen": False, "verif": False, "fix": False}
        self._live = 0                # jetons vus arriver pendant le streaming (estimés)
        self._flush()

    def _flush(self):
        live_credits = _credits_llm(self.model_id, 0, self._live)
        generation_credits = self.cr["gen"] + live_credits
        verification_credits = self.cr["verif"] + self.node_verif
        total_credits = (
            self.base_credits
            + generation_credits
            + verification_credits
            + self.cr["fix"]
        )
        self.j["costs"] = {
            "plan": self.base_credits,
            "gen": generation_credits,
            "verif": verification_credits,
            "fix": self.cr["fix"],
            "gen_done": self.done["gen"], "verif_done": self.done["verif"],
            "fix_done": self.done["fix"],
            "gen_tok": self.tok["gen"] + self._live,
            "verif_tok": self.tok["verif"],
            "fix_tok": self.tok["fix"],
            "fix_n": self.calls["fix"], "model": self.model,
            "model_trace": list(self.trace),
            "provider_usd_estimate": round(sum(
                row["usd_estimate"] for row in self.trace
                if row.get("usd_estimate") is not None
            ), 6),
            "price_source": _MODEL_PRICE_SOURCE,
            "total": total_credits,
        }
        # The browser balance is informational only.  The server reservation is
        # the hard authority and stops the cascade at its next safe boundary.
        # A single provider call may cross the boundary before reporting exact
        # usage; settlement charges at most the amount reserved for this job.
        budget = int(self.j.get("credit_budget") or 0)
        if budget and total_credits >= budget and not self.j.get("credit_exhausted"):
            self.j["credit_exhausted"] = True
            self.j["cancel"] = True
            self.j["error"] = "budget de crédits atteint"
            self.j["log"] = str(self.j.get("log") or "") + (
                "Budget de crédits atteint : arrêt à la prochaine étape sûre.\n"
            )

    def usage(self, phase: str, role: str | None = None):
        """Callback usage lié à une phase et au rôle exact joué dans la cascade."""
        def cb(model, pin, pout):
            self._live = 0                       # les jetons réels remplacent l'estimation
            self.tok[phase] += pin + pout
            self.cr[phase] += _credits_llm(model, pin, pout)
            self.calls[phase] += 1
            self.trace.append({
                "phase": phase,
                "role": role or "unspecified",
                "model_id": model,
                "label": _MODEL_LABEL.get(model, model),
                "provider": _provider_for(model),
                "input_tokens": int(pin or 0),
                "output_tokens": int(pout or 0),
                "usd_estimate": _provider_usd(model, int(pin or 0), int(pout or 0)),
            })
            self._flush()
        return cb

    def live_gen(self, nchars: int):
        """Jetons de génération VUS ARRIVER (streaming) : progression réelle pendant
        l'écriture du workflow, remplacée par le décompte exact à la fin de l'appel."""
        self._live = nchars // 4
        self._flush()

    def set_model(self, model: str):
        self.model_id = model
        self.model = _MODEL_LABEL.get(model, self.model)
        self._flush()

    def verif_nodes(self, n: int):
        self.node_verif = int(n) * CR_PER_NODE_VERIF
        self._flush()

    def mark(self, phase: str, done: bool = True):
        self.done[phase] = done
        self._flush()


def describe_modules(wf: dict) -> list[dict]:
    """Description humaine de chaque node (déterministe, depuis le type)."""
    labels = {
        "webhook": "Reçoit le déclenchement (un appel entrant lance l'automatisation).",
        "scheduletrigger": "Déclenche l'automatisation à l'horaire choisi.",
        "manualtrigger": "Point de départ de l'automatisation.",
        "httprequest": "Va chercher ou envoie des données à un service en ligne.",
        "code": "Transforme les données (tri, calcul, mise en forme).",
        "if": "Choisit un chemin selon une condition.",
        "switch": "Aiguille les données selon plusieurs cas.",
        "set": "Prépare et renomme les champs de données.",
        "agent": "Fait analyser ou rédiger le contenu par l'IA.",
        "lmchat": "Le modèle d'IA qui alimente l'analyse.",
        "readwritefile": "Écrit le résultat dans un fichier.",
        "gmail": "Envoie ou lit des mails Gmail.",
        "slack": "Envoie un message sur Slack.",
        "googlesheets": "Lit ou écrit dans un Google Sheets.",
        "telegram": "Envoie un message sur Telegram.",
        "rssfeedread": "Lit les derniers articles d'un flux d'actualité.",
        "noop": "Étape de passage (ne modifie rien).",
    }
    out = []
    for n in wf.get("nodes", []):
        t = n.get("type", "").lower()
        desc = next((v for k, v in labels.items() if k in t), "Traite les données.")
        out.append({"name": n.get("name", "Étape"), "desc": desc})
    return out


def _short(v) -> str:
    s = str(v)
    return s if len(s) <= 60 else s[:57] + "..."


def diff_workflows(base_wf: dict, wf: dict) -> list[str]:
    """Diff lisible base -> modifié : étapes ajoutées/supprimées + champs
    UTILISATEUR changés. N'expose jamais les rouages internes."""
    def by_name(w):
        return {n.get("name", ""): n for n in w.get("nodes", [])}
    a, b = by_name(base_wf), by_name(wf)
    out = []
    for name in b:
        if name and name not in a:
            out.append(f"Étape « {name} » ajoutée.")
    for name in a:
        if name and name not in b:
            out.append(f"Étape « {name} » supprimée.")
    for name in a:
        if name not in b:
            continue
        pa = a[name].get("parameters") or {}
        pb = b[name].get("parameters") or {}
        for k in set(pa) | set(pb):
            if k.lower() in _INTERNAL_FIELDS:
                continue
            va, vb = pa.get(k), pb.get(k)
            if va == vb:
                continue
            label = _FIELD_LABELS.get(k.lower(), k)
            empty = (None, "", [], {})
            if va in empty and vb not in empty:
                out.append(f"Étape « {name} » : {label} renseigné → {_short(vb)}")
            elif va not in empty and vb in empty:
                out.append(f"Étape « {name} » : {label} vidé (à renseigner).")
            elif va not in empty and vb not in empty:
                out.append(f"Étape « {name} » : {label} modifié → {_short(vb)}")
            # (va vide ET vb vide) -> pas de changement réel, on ignore
    return out[:25]


def _node_cred_types(n: dict, s: dict) -> list[str]:
    """Types de credentials qu'un node utilise VRAIMENT (respecte sa config)."""
    if n.get("credentials"):
        return list(n["credentials"].keys())
    t = str(n.get("type", "")).lower()
    params = n.get("parameters") or {}
    if any(g in t for g in ("httprequest", "webhook", "graphql")):
        if (params.get("authentication") or "none") == "none":
            return []
        chosen = params.get("nodeCredentialType") or params.get("genericAuthType")
        return [chosen] if chosen else []
    cands = s.get("credentials") or []
    if not cands:
        return []
    # préférer la variante OAuth2 (connexion d'un compte perso, ex: gmailOAuth2)
    # plutôt que le premier type listé (souvent un compte de service, ex: googleApi)
    oauth = [c for c in cands if "oauth2" in c.lower()]
    return [oauth[0] if oauth else cands[0]]


def cred_plan(wf: dict) -> dict:
    """Plan de connexion : sépare les comptes à CLÉ API (Fluxo les branche
    lui-même) des comptes OAuth (connexion côté n8n/fournisseur, inévitable)."""
    apikey: dict[str, set] = {}
    oauth: dict[str, set] = {}
    other: dict[str, set] = {}
    for n in wf.get("nodes") or []:
        s = _SCHEMAS.get(n.get("type", "")) or {}
        nm = n.get("name", "?")
        for ct in _node_cred_types(n, s):
            if not ct:
                continue
            if ct in CRED_META:
                apikey.setdefault(ct, set()).add(nm)
            elif "oauth" in ct.lower():
                oauth.setdefault(ct, set()).add(nm)
            else:
                other.setdefault(ct, set()).add(nm)
    oauth_status = {
        row["provider"]: row for row in public_oauth_status().get("providers", [])
    }
    return {
        "apikey": [{"type": ct, "label": CRED_META[ct]["label"],
                    "link": CRED_META[ct]["link"],
                    "fields": [{"name": f[0], "label": f[1], "secret": f[2]}
                               for f in CRED_META[ct]["fields"]],
                    "nodes": sorted(v)} for ct, v in apikey.items()],
        "oauth": [{"type": ct,
                   "label": OAUTH_LABEL.get(ct, ct.replace("OAuth2Api", "").replace("OAuth2", "")),
                   "nodes": sorted(v),
                   "provider": provider_for_credential(ct),
                   # Public readiness only.  The browser never receives an OAuth
                   # client id/secret; the actual direct flow is added after
                   # supplier apps and n8n embedded licensing are settled.
                   "connection_mode": (oauth_status.get(provider_for_credential(ct)) or {}).get(
                       "mode", "n8n_credential"),
                   } for ct, v in oauth.items()],
        "other": [{"type": ct, "nodes": sorted(v)} for ct, v in other.items()],
    }


def export_client(wf: dict) -> dict:
    """LIVRAISON CLIENT (vente de missions) : version du workflow SANS AUCUN credential
    du vendeur (ses comptes de test n'y figurent plus), plus la checklist en français de
    ce que le client doit connecter chez lui, en 1 clic par compte. Le vendeur teste avec
    SES comptes, livre ce paquet, le client branche les siens : personne ne partage de
    clé, la marge horaire du vendeur tient."""
    import copy
    clean = copy.deepcopy(wf)
    stripped = []
    for n in clean.get("nodes") or []:
        if n.pop("credentials", None) is not None:
            stripped.append(n.get("name", "?"))
        # ids d'instance du vendeur : inutiles / trompeurs chez le client
        for k in ("webhookId",):
            n.pop(k, None)
    for k in ("id", "versionId", "meta", "pinData", "active", "tags", "shared"):
        clean.pop(k, None)
    plan = cred_plan(clean)
    lines = ["CHECKLIST DE MISE EN SERVICE (5 minutes)", "",
             "1. Dans votre n8n : menu Workflows -> Import from File -> ce fichier JSON."]
    step = 2
    for o in plan.get("oauth") or []:
        lines.append(f"{step}. Connectez votre compte {o['label']} : ouvrez un nœud "
                     f"{', '.join(o['nodes'][:3])}, cliquez « Create new credential » "
                     "puis « Sign in » (1 clic, chez vous, rien à copier).")
        step += 1
    for a in plan.get("apikey") or []:
        lines.append(f"{step}. Renseignez votre clé {a['label']} (obtention : {a['link']}) "
                     f"sur : {', '.join(a['nodes'][:3])}.")
        step += 1
    for o in plan.get("other") or []:
        lines.append(f"{step}. Connectez le compte « {o['type']} » sur : "
                     f"{', '.join(o['nodes'][:3])}.")
        step += 1
    lines += [f"{step}. Ouvrez le déclencheur, vérifiez l'horaire/le lien, puis activez "
              "le workflow (interrupteur en haut à droite).",
              "", "Ce workflow a été exécuté et vérifié sur données réelles avant "
              "livraison. En cas de souci après connexion de vos comptes : relancez une "
              "exécution manuelle et envoyez-nous le message d'erreur exact, correction "
              "sous 24 h."]
    return {"workflow": clean, "stripped_nodes": stripped, "plan": plan,
            "guide": "\n".join(lines)}


def _shape_block(sources: list) -> str:
    """Forme RÉELLE des données observée en sondant les sources (source_check) :
    on la donne au générateur pour qu'il écrive le traitement contre les VRAIS
    champs, pas des champs devinés. C'est le principe : vérifier l'extraction
    AVANT d'écrire la suite."""
    lines = []
    for s in sources or []:
        if s.get("status") == "ok" and s.get("fields"):
            f = ", ".join(s["fields"][:10])
            ech = f" | échantillon: {s['sample']}" if s.get("sample") else ""
            lines.append(f"- Source « {s.get('need', '?')[:50]} » ({s.get('url', '')}) "
                         f"renvoie les champs: [{f}]{ech}")
    if not lines:
        return ""
    return ("\n\n=== FORME RÉELLE DES DONNÉES (sources sondées en vrai) ===\n"
            + "\n".join(lines)
            + "\nRÈGLE: les étapes de traitement (Code, Set, expressions) doivent lire "
              "EXACTEMENT ces champs (ex: item.json.title). N'invente AUCUN nom de "
              "champ absent de cette liste pour ces sources.")


# une étape en échec RÉEL (à réparer) ; 'auth' = clé/compte manquant = seul échec toléré
def _exec_split(report: list) -> tuple[list, list]:
    bad = [r for r in report if r.get("status") in _BAD]
    keymiss = [r for r in report if r.get("status") == "auth"]
    return bad, keymiss


_CONFIRM_STATUSES = ("auth", "needs_account", "to_confirm", "blocked")
_CONFIRM_HINTS = ("captcha", "anti-bot", "antibot", "cloudflare", "robot check",
                  "bot protection", "quota exceeded", "too many requests",
                  "rate limit", "resource_exhausted", "resource exhausted")


def _live_delivery_split(report: list) -> tuple[list, list]:
    """Separate hard live failures from legitimate client-side confirmations.

    OAuth/account connection and an anti-bot challenge cannot be completed on the
    golden bench.  Every other explicit live error remains a hard delivery blocker.
    """
    hard, confirm = [], []
    for issue in report or []:
        status = str(issue.get("status") or "").lower()
        msg = str(issue.get("msg") or "").lower()
        if status in _CONFIRM_STATUSES or any(hint in msg for hint in _CONFIRM_HINTS):
            confirm.append(issue)
        elif status == "error":
            hard.append(issue)
    return hard, confirm


def _assess_delivery(report: list, live: dict | None,
                     static_issues: list | None = None,
                     node_unavailable: str | None = None,
                     client_dry_run: dict | None = None) -> dict:
    """Return the single final delivery decision used by the server and tests."""
    local_bad, local_confirm = _exec_split(report)
    hard = list(local_bad)
    confirmations = list(local_confirm)
    incident = ""
    if not isinstance(live, dict) or live.get("bench_incident"):
        incident = ((live or {}).get("msg") if isinstance(live, dict) else "") \
            or "banc n8n indisponible"
    elif live.get("activation_refused"):
        hard.append({"node": "workflow", "status": "error",
                     "msg": live.get("msg") or "activation n8n refusée"})
    elif not live.get("ran"):
        incident = live.get("msg") or "le banc n8n n'a pas exécuté le workflow"
    else:
        live_hard, live_confirm = _live_delivery_split(live.get("nodes") or [])
        hard.extend(live_hard)
        confirmations.extend(live_confirm)
    hard.extend(static_issues or [])
    if node_unavailable:
        hard.append({"node": "workflow", "status": "error", "msg": node_unavailable})
    if client_dry_run is not None:
        client_verdict = client_dry_run.get("verdict_client")
        verdict_name = (client_verdict.get("verdict")
                        if isinstance(client_verdict, dict) else None)
        dry_ok = (client_dry_run.get("ok") is True
                  and client_dry_run.get("statut") == "success"
                  and verdict_name != "echec")
        if not dry_ok and client_dry_run.get("environment_blocked"):
            confirmations.append({
                "node": "test à blanc client",
                "status": "to_confirm",
                "msg": (client_dry_run.get("error")
                        or "quota fournisseur à revalider")[:180],
            })
        elif not dry_ok:
            hard.append({"node": "test à blanc client", "status": "error",
                         "msg": (client_dry_run.get("error")
                                 or "les lectures réelles avec les comptes du client "
                                    "n'ont pas été prouvées")[:180]})
    # A local and a live pass can report the same node/message. The product metric is
    # a count of known red nodes, not a count of duplicated observations.
    hard = list({(str(x.get("node") or "workflow"), str(x.get("msg") or "")): x
                 for x in hard}.values())
    confirmations = list({
        (str(x.get("node") or "workflow"), str(x.get("msg") or "")): x
        for x in confirmations
    }.values())
    return {
        "deliverable": not hard and not incident,
        "hard_errors": hard,
        "confirmations": confirmations,
        "bench_incident": incident,
    }


def _route_build_issue(issue: dict) -> str:
    """Route a failure to deterministic lint, user input, environment or logic."""
    status = str(issue.get("status") or "").lower()
    msg = str(issue.get("msg") or "").lower()
    if status in _CONFIRM_STATUSES or _is_credential_error(msg):
        return "environment"
    if any(word in msg for word in (
            "valeur client manquante", "url manquante", "adresse manquante",
            "identifiant manquant", "placeholder client")):
        return "user_value"
    if status in ("config", "undefined", "empty_field"):
        return "lint"
    return "logic"


def _escalation_directive(issues: list, counts: dict[str, int]) -> str:
    """Count repeated node failures and require a genuinely different approach."""
    repeated = []
    for issue in issues or []:
        name = str(issue.get("node") or "workflow")
        signature = name + "|" + _route_build_issue(issue)
        counts[signature] = counts.get(signature, 0) + 1
        if counts[signature] == 2:
            repeated.append((name, _route_build_issue(issue)))
    if not repeated:
        return ""
    nodes = ", ".join(name for name, _ in repeated[:4])
    return ("\n\n=== CHANGEMENT D'APPROCHE OBLIGATOIRE ===\nLes étapes suivantes "
            f"ont échoué deux fois : {nodes}. Ne répète PAS la même configuration. "
            "Choisis un autre type de nœud ou une autre source/API ; si la branche "
            "est optionnelle, retire-la proprement ; si une valeur propre au client "
            "manque, signale-la comme question ouverte au lieu de l'inventer.")


def _gate_off_reason(report: list) -> str | None:
    """PROMESSE « exécuté et prouvé » (Léo 21/07) : des builds partaient avec un exec
    VIDE (ou 100 % skip/auth) sans aucun signal — « non testé » silencieux, et ça casse
    chez le client. Ici on nomme la raison ; le caller la pose dans gate_off SI l'exécution
    réelle (banc n8n) n'a pas prouvé le build par ailleurs. Pur, testable.
    - exec [] : le banc local n'a pas tourné du tout (runtime `node` absent/HS côté
      serveur — c'est le seul chemin qui renvoie [], via _has_node()).
    - aucun nœud réellement exécuté : tout est skip/auth (workflow 100 % comptes), le
      déclencheur seul ne prouve rien.
    None dès qu'au moins un nœud a VRAIMENT produit au banc local."""
    if not report:
        return ("aucune vérification n'a pu tourner (banc local indisponible côté "
                "serveur) — build NON exécuté")
    if not any(r.get("status") == "ok" and r.get("msg") != "déclencheur"
               for r in report):
        return ("aucun nœud n'a pu être exécuté au banc local (tous demandent des "
                "comptes) — à prouver au premier run après connexion de vos comptes")
    return None


# nodes « inertes » exclus du contrôle de configuration
_GAP_EXEMPT = (".stickynote", ".noop", ".merge", ".splitinbatches", ".wait",
               ".manualtrigger", ".executeworkflowtrigger")


def _rl_empty(v) -> bool:
    """Un resourceLocator {'__rl':True,'mode':'list','value':''} vide, ou une valeur vide."""
    if isinstance(v, dict):
        return (v.get("value") or "") == ""
    return v in (None, "")


def _config_gaps(wf: dict, context_text: str = "") -> list[dict]:
    """Contrôle de configuration COMPLET, déterministe, sur les nodes que l'exécution
    sandbox ne couvre pas (nodes à compte = skip/auth). Un node à compte livré avec des
    parameters vides est un squelette : n8n le refuse au run. Ces manques sont traités
    comme des ÉCHECS de vérification (feedback -> régénération), pas comme des clés.
    `context_text` : demande+réponses du client (sert à distinguer une année historique
    voulue d'une date figée qui périme)."""
    gaps = []
    conns = wf.get("connections") or {}
    parents: dict[str, list[str]] = {}
    for src, c in conns.items():
        for arr in (c.get("main") or []):
            for l in (arr or []):
                if isinstance(l, dict) and l.get("node"):
                    parents.setdefault(l["node"], []).append(src)
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        name = n.get("name", "?")
        p = n.get("parameters") or {}
        if any(t.endswith(x) for x in _GAP_EXEMPT) or "trigger" in t:
            continue
        if t.endswith(".gmail") or "emailsend" in t:
            op = str(p.get("operation") or "send").lower()
            # seul un ENVOI exige sujet+corps ; markAsRead/addLabels/get n'en ont pas
            if op in ("send", "reply", "sendanddwait", "sendandwait") and (
                    _rl_empty(p.get("subject"))
                    or _rl_empty(p.get("message") or p.get("text"))):
                gaps.append({"node": name, "status": "config",
                             "msg": "sujet et/ou corps de l'email vides : compose-les avec "
                                    "les données amont (l'email partirait vide)"})
        elif t.endswith(".googlesheets"):
            op = str(p.get("operation") or "")
            if op == "create":
                if _rl_empty(p.get("title")):
                    gaps.append({"node": name, "status": "config",
                                 "msg": "création de feuille sans titre"})
            elif _rl_empty(p.get("documentId")):
                gaps.append({"node": name, "status": "config",
                             "msg": "aucune feuille ciblée (documentId vide) : crée-la "
                                    "(operation create) et porte son spreadsheetId"})
        elif t.endswith(".googledrive"):
            if not p or (_rl_empty(p.get("name")) and _rl_empty(p.get("operation"))):
                gaps.append({"node": name, "status": "config",
                             "msg": "node Drive sans opération ni nom : définis "
                                    "operation (createFolder/upload) et un nom réel"})
        elif t.endswith(".googlecalendar"):
            if not p or _rl_empty(p.get("calendar")):
                gaps.append({"node": name, "status": "config",
                             "msg": "agenda non configuré : operation getAll, calendar "
                                    "'primary', bornes du jour en expressions"})
        elif t.endswith(".if") or t.endswith(".filter"):
            conds = p.get("conditions") or {}
            lst = conds.get("conditions") if isinstance(conds, dict) else conds
            if not lst:
                gaps.append({"node": name, "status": "config",
                             "msg": "condition absente : cet IF ne décide rien, écris la "
                                    "vraie condition (booléen calculé en amont)"})
        elif t.endswith(".code"):
            code = (p.get("jsCode") or p.get("pythonCode") or "").strip()
            if not code:
                gaps.append({"node": name, "status": "config",
                             "msg": "node Code vide : la logique n'est pas écrite"})
            else:
                # plusieurs branches convergent ici mais le code n'en lit qu'une
                srcs = [s for s in set(parents.get(name) or [])]
                if len(srcs) > 1 and "$input.all()" not in code \
                        and sum(1 for s in srcs if f"$('{s}')" in code) < 2:
                    gaps.append({"node": name, "status": "config",
                                 "msg": f"{len(srcs)} sources arrivent ici mais le code "
                                        "n'en lit qu'une : lis $input.all() et traite "
                                        "chaque source (les autres sont perdues)"})
        elif not p:
            gaps.append({"node": name, "status": "config",
                         "msg": "configuration vide : ce node ne ferait rien dans n8n"})
    # ── GÉNÉRAL 1 : champs REQUIS vides selon le VRAI schéma n8n (536 types de nodes,
    # pas seulement les familles ci-dessus). Couvre Slack, Notion, Airtable, Telegram...
    flagged = {g["node"] for g in gaps}
    try:
        by_field: dict[str, list[str]] = {}
        for c in config_issues(wf):
            if c.startswith("CRED:"):
                continue        # les comptes se connectent au déploiement, pas ici
            nname = c.split(":")[0].strip()
            if nname in flagged:
                continue
            node = next((n for n in wf.get("nodes") or []
                         if n.get("name") == nname), None)
            tt = (node.get("type") or "").lower() if node else ""
            if not node or any(tt.endswith(x) for x in _GAP_EXEMPT) or "trigger" in tt:
                continue
            import re as _re2
            mfield = _re2.search(r"'([^']+)'", c)
            field = (mfield.group(1) if mfield else "").strip()
            if field.lower() in _INTERNAL_FIELDS:
                continue        # rouage cosmétique (couleur, taille...), pas bloquant
            by_field.setdefault(nname, []).append(
                _FIELD_LABELS.get(field.lower(), field) or "champ requis")
        for nname, fields in by_field.items():
            gaps.append({"node": nname, "status": "config",
                         "msg": "champ(s) requis vide(s) : " + ", ".join(fields[:4])
                                + " — remplis avec les vraies valeurs (n8n refuse de "
                                  "lancer un node incomplet)"})
    except Exception:  # noqa: BLE001
        pass
    # ── GÉNÉRAL 1quater : URL LITTÉRALE à segment vide (/collections//items) = un
    # identifiant manquant écrit en dur -> 404 garanti en production. (Les URLs à
    # expression sont jugées à l'exécution, pas ici.)
    for n in wf.get("nodes") or []:
        name = n.get("name", "?")
        if name in {g["node"] for g in gaps}:
            continue
        u = (n.get("parameters") or {}).get("url")
        u = u.get("value", "") if isinstance(u, dict) else (u or "")
        if isinstance(u, str) and u and "{{" not in u:
            path = u.split("://", 1)[-1]
            if "//" in path:
                gaps.append({"node": name, "status": "config",
                             "msg": "segment vide dans l'adresse (« // ») : un "
                                    "identifiant manque, porte-le depuis le nœud amont "
                                    "qui l'a"})
    # ── GÉNÉRAL 1quinquies : TYPE DE NŒUD INVENTÉ ou exotique — le catalogue du
    # validateur est plus laxiste que les vraies instances n8n (vu : quickBooks accepté
    # ici, « Unrecognized node type » à l'activation chez le client). Les 536 schémas
    # vérifiés sont la référence : hors liste = à remplacer (httpRequest ou node connu).
    # On ne flague STATIQUEMENT que les types de nœuds VRAIMENT inventés (absents des ~1000
    # nœuds n8n réels). Un nœud réel MAIS peut-être pas installé sur l'instance (ex:
    # quickBooks) n'est PAS mangé en httpRequest ici (ça casserait son OAuth) : on le laisse
    # aller à la barrière live, seul oracle de ce qui est réellement installé, qui livrera un
    # message honnête « installez ce nœud » si l'instance ne le reconnaît pas.
    try:
        _real = _catalog()
    except Exception:  # noqa: BLE001
        _real = set()
    if _real:
        for n in wf.get("nodes") or []:
            t0 = n.get("type") or ""
            if t0 and t0 not in _real \
                    and not any(t0.lower().endswith(x) for x in _GAP_EXEMPT):
                gaps.append({"node": n.get("name", "?"), "status": "config",
                             "msg": f"type de nœud « {t0.split('.')[-1]} » INVENTÉ "
                                    "(n'existe dans aucun nœud n8n connu) : remplace par "
                                    "un node réel ou un httpRequest"})
    # ── GÉNÉRAL 1ter : service à nœud DÉDIÉ appelé en httpRequest brut -> n8n a un node
    # avec OAuth intégré (Drive/Sheets/Docs/Gmail/OpenAI) ; l'appel HTTP brut échoue en
    # production (auth impossible à bricoler proprement). Classe vue sur le process réel.
    _DEDICATED = {"googleapis.com": "le node Google dédié (googleDrive / googleSheets / "
                                    "googleDocs / gmail, compte OAuth)",
                  "docs.google.com": "le node googleDrive (operation download + "
                                     "googleFileConversion pour exporter xlsx/pdf)",
                  "sheets.google.com": "le node googleSheets (compte OAuth)",
                  "api.openai.com": "le node OpenAI dédié (credentials au déploiement)",
                  "openrouter.ai": "le node OpenAI dédié (credentials au déploiement)"}
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if "httprequest" not in t:
            continue
        u = (n.get("parameters") or {}).get("url")
        u = u.get("value", "") if isinstance(u, dict) else (u or "")
        for host, node_msg in _DEDICATED.items():
            if host in u:
                gaps.append({"node": n.get("name", "?"), "status": "config",
                             "msg": f"appel HTTP brut vers {host} : utilise {node_msg}, "
                                    "un httpRequest ne peut pas porter l'authentification "
                                    "de ce service"})
                break
    # ── GÉNÉRAL 1bis : PLACEHOLDER inventé par le générateur (<ID_...>, VOTRE_..., YOUR_...)
    # -> la config a l'air remplie mais la valeur est factice. Signalé « à choisir au
    # déploiement » (le remplissage ne doit PAS tenter de l'inventer : c'est un choix client).
    import re as _reph
    def _scan_ph(name, obj):
        if isinstance(obj, str):
            # MAJUSCULES uniquement : <ID_DU_MODELE> est un placeholder, <h3>/<strong>
            # sont du HTML légitime dans un corps d'email
            if _reph.search(r"<[A-Z0-9_ÉÈÀ]{3,}>", obj) or \
               _reph.search(r"\b(VOTRE_|YOUR_|REPLACE_?ME|CHANGEZ|A_REMPLACER)", obj):
                return obj
        elif isinstance(obj, dict):
            for v in obj.values():
                r = _scan_ph(name, v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = _scan_ph(name, v)
                if r:
                    return r
        return ""
    for n in wf.get("nodes") or []:
        name = n.get("name", "?")
        if name in {g["node"] for g in gaps}:
            continue
        ph = _scan_ph(name, n.get("parameters") or {})
        if ph:
            gaps.append({"node": name, "status": "config",
                         "msg": f"valeur d'exemple « {ph[:40]} » laissée par le "
                                "générateur : à choisir au déploiement (1 clic), "
                                "pas une vraie valeur"})
    # ── GÉNÉRAL 2 : date/année FIGÉE dans une adresse ou un filtre, non demandée par le
    # client -> elle périme (une IA écrit spontanément son année d'entraînement). On la
    # signale pour TOUTE source ; le remplissage la rend dynamique et la vérification
    # ré-exécute sur donnée réelle (filet de sécurité contre les faux positifs).
    import re as _re3
    cur_year = time.localtime().tm_year
    ctx = (context_text or "").lower()
    for n in wf.get("nodes") or []:
        name = n.get("name", "?")
        if name in {g["node"] for g in gaps}:
            continue
        p = n.get("parameters") or {}
        for key in ("url", "query", "filters", "range"):
            v = p.get(key)
            if not isinstance(v, str) or "{{" in v:
                continue
            for y in _re3.findall(r"(?:^|[/=&?_:, -])(20\d{2})(?:[/=&?_:, -]|$)", v):
                if y in ctx:
                    break       # année demandée par le client (historique) : légitime
                if int(y) != cur_year or f"/{y}/" in v or f"={y}" in v or f":{y}" in v:
                    gaps.append({"node": name, "status": "config",
                                 "msg": f"année {y} figée dans « {key} » : elle périme. "
                                        "Rends-la dynamique ({{ new Date().getFullYear() "
                                        "}}) sauf si une année précise est voulue"})
                    break
            else:
                continue
            break
    return gaps


_FILL_NODE_SYS = (
    "Tu configures UN node n8n laissé incomplet. On te donne le node (type + parameters "
    "actuels), le but du workflow, les nodes AMONT (noms exacts) et le manque précis. "
    "Renvoie UNIQUEMENT le JSON complet des parameters corrigés (pas le node entier).\n"
    "PATRONS EXACTS (suis-les à la lettre) :\n"
    "- gmail : garde sendTo s'il est rempli ; subject réel ; message en HTML simple construit "
    "avec les données amont via ={{ $('Nom amont').item.json.champ }}. JAMAIS vide.\n"
    "- googleCalendar : {\"resource\":\"event\",\"operation\":\"getAll\",\"calendar\":"
    "{\"__rl\":true,\"mode\":\"list\",\"value\":\"primary\"},\"returnAll\":true,\"options\":"
    "{\"timeMin\":\"={{ $now.startOf('day').toISO() }}\","
    "\"timeMax\":\"={{ $now.endOf('day').toISO() }}\"}}\n"
    "- googleDrive créer dossier : {\"resource\":\"folder\",\"name\":\"<nom demandé>\","
    "\"driveId\":{\"__rl\":true,\"mode\":\"list\",\"value\":\"My Drive\"},\"folderId\":"
    "{\"__rl\":true,\"mode\":\"list\",\"value\":\"root\"},\"options\":{}}\n"
    "- googleDrive déposer un texte/JSON : {\"operation\":\"createFromText\",\"content\":"
    "\"={{ JSON.stringify($json) }}\",\"name\":\"<nom>.json\",\"driveId\":{\"__rl\":true,"
    "\"mode\":\"list\",\"value\":\"My Drive\"},\"folderId\":\"={{ $('Nom du node qui crée le "
    "dossier').item.json.id }}\",\"options\":{}}\n"
    "- googleSheets nouvelle feuille : {\"resource\":\"spreadsheet\",\"operation\":\"create\","
    "\"title\":\"<titre réel>\",\"options\":{}} ; puis les nodes aval utilisent documentId="
    "{\"__rl\":true,\"mode\":\"id\",\"value\":\"={{ $('Nom du create').item.json."
    "spreadsheetId }}\"}\n"
    "- googleSheets écrire : {\"operation\":\"append\",\"documentId\":{\"__rl\":true,"
    "\"mode\":\"id\",\"value\":\"={{ $('Nom du create').item.json.spreadsheetId }}\"},"
    "\"sheetName\":{\"__rl\":true,\"mode\":\"list\",\"value\":\"gid=0\","
    "\"cachedResultName\":\"Feuille 1\"},\"columns\":{\"mappingMode\":\"autoMapInputData\"},"
    "\"options\":{}}\n"
    "- IF v2 : {\"conditions\":{\"combinator\":\"and\",\"conditions\":[{\"leftValue\":"
    "\"={{ $json.estRepos }}\",\"rightValue\":\"\",\"operator\":{\"type\":\"boolean\","
    "\"operation\":\"true\",\"singleValue\":true}}],\"options\":{}}} — adapte leftValue au "
    "booléen réellement produit en amont.\n"
    "- node LLM Gemini (type \"@n8n/n8n-nodes-langchain.googleGemini\") : {\"resource\":"
    "\"text\",\"operation\":\"message\",\"modelId\":{\"__rl\":true,\"mode\":\"id\","
    "\"value\":\"models/gemini-3.6-flash\"},\"messages\":{\"values\":[{\"content\":"
    "\"=<consigne précise + les données via {{ $('Nom amont').item.json.champ }}>\"}]},"
    "\"options\":{}} — compose une vraie consigne, jamais vide.\n"
    "- googleDocs (mettre à jour un doc) : {\"operation\":\"update\",\"documentURL\":"
    "\"={{ $('Nom du node qui a le lien').item.json.lienNote }}\",\"actionsUi\":"
    "{\"actionFields\":[{\"action\":\"insert\",\"text\":\"={{ ... }}\"}]}}\n"
    "- notion créer une page de base : {\"resource\":\"databasePage\",\"operation\":"
    "\"create\",\"databaseId\":{\"__rl\":true,\"mode\":\"id\",\"value\":\"\"},\"title\":"
    "\"={{ $json.titre }}\",\"propertiesUi\":{\"propertyValues\":[{\"key\":"
    "\"Nom du champ|rich_text\",\"textValue\":\"={{ $json.champ }}\"}]},\"options\":{}} "
    "— JAMAIS de forme 'columns' (c'est du Google Sheets, n8n refuse l'activation).\n"
    "- gmail lire un email complet : {\"operation\":\"get\",\"messageId\":"
    "\"={{ $json.id }}\",\"simple\":false,\"options\":{}} ; avec pièces jointes : "
    "options={\"downloadAttachments\":true,\"dataPropertyAttachmentsPrefixName\":"
    "\"attachment_\"} — il n'existe NI paramètre attachmentId NI option "
    "dataPropertyAttachments, le binaire arrive attaché à l'item.\n"
    "Toute expression commence par '='. Ne renvoie QUE le JSON des parameters.")


_SCHEMAS_CACHE: dict | None = None


_BANK_CACHE: tuple | None = None


def _node_bank_block(ask_text: str, k: int = 8) -> str:
    """« Ne jamais écrire un nœud qu'on possède déjà » : configurations de nœuds
    extraites des squelettes CERTIFIÉS (exécutés verts au banc), servies au modèle
    comme patrons à COPIER tels quels. Auto-générée, grandit avec la certification.
    Cache sur le mtime de la bibliothèque."""
    global _BANK_CACHE
    import re as _re
    store = EVAL.parent / "data" / "skeletons.jsonl"
    try:
        mt = store.stat().st_mtime
    except Exception:  # noqa: BLE001
        return ""
    if not (_BANK_CACHE and _BANK_CACHE[0] == mt):
        bank: dict = {}
        try:
            for line in open(store):
                if not line.strip():
                    continue
                wf = (json.loads(line).get("workflow") or {})
                for n in wf.get("nodes") or []:
                    t = n.get("type") or ""
                    p = n.get("parameters") or {}
                    if not t or t.endswith((".code", ".stickyNote", ".merge", ".if",
                                            ".noOp", ".set")):
                        continue     # le code/l'aiguillage sont métier, pas patron
                    key = (t, str(p.get("resource") or ""), str(p.get("operation") or ""))
                    blob = json.dumps({"type": t, "typeVersion": n.get("typeVersion"),
                                       "parameters": p}, ensure_ascii=False)
                    if len(blob) > 700:
                        continue
                    cur = bank.get(key)
                    if cur is None or len(blob) < len(cur[0]):
                        bank[key] = (blob, (cur[1] + 1) if cur else 1)
                    else:
                        bank[key] = (cur[0], cur[1] + 1)
        except Exception:  # noqa: BLE001
            return ""
        _BANK_CACHE = (mt, bank)
    bank = _BANK_CACHE[1]
    a = (ask_text or "").lower()
    scored = []
    for (t, res, op), (blob, cnt) in bank.items():
        svc = t.split(".")[-1].lower()
        # Pertinence AVANT popularité. L'ancien ``cnt + 10`` laissait un nœud très
        # fréquent sans rapport évincer l'intégration explicitement demandée ; le
        # générateur recevait alors les mauvais patrons.
        mentioned = 1 if _re.search(_re.escape(svc[:6]), a) else 0
        scored.append((mentioned, cnt, blob))
    scored.sort(reverse=True)
    top = [b for _, _, b in scored[:k]]
    if not top:
        return ""
    return ("\n\n=== CONFIGURATIONS DE NŒUDS PROUVÉES (banque certifiée) ===\n"
            "Ces nœuds ont été EXÉCUTÉS VERTS au banc. Quand ton workflow a besoin "
            "d'un nœud de ce type, COPIE cette configuration TELLE QUELLE (types, "
            "structure, typeVersion) et ne change que les valeurs métier :\n"
            + "\n".join(top))


def _node_schema_hint(ntype: str) -> str:
    """Extrait du VRAI schéma n8n du node (536 types connus) : champs + requis + choix.
    Injecté dans le prompt de remplissage -> le remplissage marche pour N'IMPORTE quel
    type de node, pas seulement les familles à patron écrit à la main."""
    global _SCHEMAS_CACHE
    if _SCHEMAS_CACHE is None:
        try:
            _SCHEMAS_CACHE = json.load(open(EVAL / "schemas.json"))
        except Exception:  # noqa: BLE001
            _SCHEMAS_CACHE = {}
    s = _SCHEMAS_CACHE.get(ntype)
    if not s:
        return ""
    lines = []
    for pr in s.get("properties", [])[:24]:
        opts = pr.get("options")
        opt_txt = (" (choix: " + ", ".join(str(o) for o in opts[:8]) + ")") if opts else ""
        req = " REQUIS" if pr.get("required") else ""
        cond = (" [si " + ", ".join(f"{k}={v}" for k, v in
                (pr.get("showWhen") or {}).items() if not k.startswith("@")) + "]"
                ) if pr.get("showWhen") else ""
        lines.append(f"- {pr.get('name')}: {pr.get('type', '?')}{req}{opt_txt}{cond}")
    return "\n=== SCHÉMA RÉEL DU NODE (champs n8n) ===\n" + "\n".join(lines)


def _repair_native_http_nodes(wf: dict, issues: list[dict], ask: str, plan: str,
                              log, meter=None, deadline: float | None = None,
                              cancelled=None,
                              role_policy: str = "current") -> list[str]:
    """Replace covered HubSpot/Notion HTTP calls node-by-node, never full-graph.

    ``_fill_config_gaps`` deliberately edits parameters only. A ``native_node`` defect
    requires changing the node type as well, so feeding it to that repairer could never
    converge and caused an expensive full regeneration. This specialist receives the
    real n8n schema and certified examples, then replaces only the offending node while
    preserving its identity, position and graph connections.
    """
    import copy as _cp

    byname = {n.get("name"): n for n in wf.get("nodes") or []}
    native_issues = [g for g in issues
                     if g.get("cls") == "native_node"
                     or "appel HTTP brut vers" in str(g.get("msg") or "")]
    repaired: list[str] = []
    on_usage = meter.usage("fix", "native_node_repair") if meter else None
    # Un petit appel spécialiste coûte très peu face à une nouvelle génération de tout
    # le graphe. Muse garde ce rôle quand sa politique expérimentale est sélectionnée.
    repair_model = _role_model(role_policy, "config_repair", DSPRO)
    for issue in native_issues:
        if cancelled and cancelled():
            break
        if deadline and time.time() > deadline:
            break
        name = issue.get("node")
        node = byname.get(name)
        if not node or not str(node.get("type") or "").lower().endswith(".httprequest"):
            continue
        url_l = str((node.get("parameters") or {}).get("url") or "").lower()
        if "api.hubapi.com" in url_l:
            target = "n8n-nodes-base.hubspot"
        elif "api.notion.com" in url_l:
            target = "n8n-nodes-base.notion"
        else:
            continue
        target_example = (
            "HubSpot contact natif : {\"type\":\"n8n-nodes-base.hubspot\","
            "\"typeVersion\":2.1,\"parameters\":{\"authentication\":\"appToken\","
            "\"resource\":\"contact\",\"operation\":\"getAll\","
            "\"returnAll\":true,\"additionalFields\":{}}}"
            if target.endswith(".hubspot") else
            "Notion natif : recherche page/base => resource page/database + operation "
            "search + text ; lignes d'une base => resource databasePage + operation "
            "getAll + databaseId + filters ; création/mise à jour => resource "
            "databasePage + operation create/update + databaseId/pageId + "
            "propertiesUi.propertyValues (clé 'Nom|type')."
        )
        prompt = (
            "Tu remplaces UN appel HTTP par le node NATIF n8n équivalent, sans "
            "modifier le reste du workflow. Renvoie UNIQUEMENT un objet JSON "
            "{\"type\":...,\"typeVersion\":...,\"parameters\":...}. Conserve "
            "exactement le comportement métier, les expressions et le mapping des "
            "champs. N'utilise JAMAIS httpRequest. N'invente aucun identifiant : "
            "conserve les expressions dynamiques. Les credentials seront rattachés "
            "ensuite, ne les renvoie pas.\n\n"
            f"=== BUT ===\n{ask[:700]}\n{(plan or '')[:350]}\n"
            f"=== NODE HTTP « {name} » ===\n"
            f"{json.dumps(node, ensure_ascii=False)[:3500]}\n"
            f"=== TYPE NATIF OBLIGATOIRE ===\n{target}\n"
            f"=== PATRON NATIF ===\n{target_example}\n"
            f"{_node_schema_hint(target)}\n"
        )
        raw = _gen_capped(prompt, repair_model, on_usage=on_usage, cap=80,
                          should_cancel=cancelled)
        obj = extract_json(raw) if raw else None
        if isinstance(obj, dict) and isinstance(obj.get("node"), dict):
            obj = obj["node"]
        if not isinstance(obj, dict) or obj.get("type") != target \
                or not isinstance(obj.get("parameters"), dict) \
                or not obj.get("parameters"):
            log(f"Étape « {name} » : conversion native non concluante, brouillon "
                "conservé sans régénérer tout le graphe.")
            continue
        before = _cp.deepcopy(wf)
        node["type"] = target
        node["typeVersion"] = obj.get("typeVersion") or (2.2 if target.endswith(".notion") else 2.1)
        node["parameters"] = obj["parameters"]
        node.pop("credentials", None)
        repaired.append(str(name))
        try:
            from pair_log import record as _rec
            try:
                _rec(before, wf, "http_to_native_node", issue=issue, node=str(name))
            except TypeError:
                # Compatibility with older instrumentation adapters.
                _rec(before, wf, "http_to_native_node")
        except Exception:  # noqa: BLE001
            pass
        log(f"Étape « {name} » : appel HTTP remplacé par le node natif "
            f"{target.rsplit('.', 1)[-1]} (réparation ciblée).")
    return repaired


def _fill_config_gaps(wf: dict, gaps: list, ask: str, plan: str, log,
                      meter=None, deadline: float | None = None,
                      cancelled=None, role_policy: str = "current") -> tuple[int, bool]:
    """Remplit les configurations incomplètes NŒUD PAR NŒUD (micro-appel ciblé avec les
    patrons exacts + noms des nodes amont), au lieu de régénérer tout le workflow (ce qui
    échoue : le modèle retombe dans les mêmes trous et abîme ce qui marchait). Renvoie
    (nb_remplis, code_modifié). Les manques restants seront signalés honnêtement."""
    byname = {n.get("name"): n for n in wf.get("nodes") or []}
    parents: dict[str, list[str]] = {}
    for src, c in (wf.get("connections") or {}).items():
        for arr in (c.get("main") or []):
            for l in (arr or []):
                if isinstance(l, dict) and l.get("node"):
                    parents.setdefault(l["node"], []).append(src)
    config_usage = meter.usage("fix", "config_repair") if meter else None
    code_usage = meter.usage("fix", "code_repair") if meter else None
    config_model = _role_model(role_policy, "config_repair", FLASH)
    code_model = _role_model(role_policy, "code_repair", DSPRO)
    nfill, code_changed = 0, False
    for g in gaps:
        if cancelled and cancelled():
            break
        if deadline and time.time() > deadline:
            log("Temps imparti : les configurations restantes seront signalées.")
            break
        node = byname.get(g["node"])
        if not node:
            continue
        if "à choisir au déploiement" in (g.get("msg") or ""):
            continue    # choix du CLIENT (fichier, base...) : on n'invente pas, on signale
        t = (node.get("type") or "").lower()
        ups = ", ".join(f"« {p} »" for p in dict.fromkeys(parents.get(g["node"]) or []))
        if "httprequest" in t:
            # Les services multi-tenant n'ont pas d'URL publique universelle : une
            # tentative de remplissage par LLM fabrique typiquement https:///admin/… .
            # On attend le domaine réel du compte, au lieu de livrer un faux workflow.
            current_url = (node.get("parameters") or {}).get("url")
            current_url = (current_url.get("value", "") if isinstance(current_url, dict)
                           else (current_url or ""))
            if _needs_client_domain(node) and (not current_url
                                               or _malformed_http_origin(current_url)):
                log(f"Étape « {g['node']} » : domaine du compte requis (Shopify, Zendesk, "
                    "Salesforce…); aucune URL n'est inventée.")
                continue
            # remplissage AUTORISÉ mais VALIDÉ PAR EXÉCUTION : on ne garde une URL que
            # si elle est dynamique (jugée ensuite sur donnée réelle) ou si elle répond
            # vraiment (données, ou 401/403 = auth attendue). Jamais de garbage muet
            # (vu : une URL Podio hallucinée dans un nœud OFGL).
            prompt = (f"{_FILL_NODE_SYS}\n\n=== BUT DU WORKFLOW ===\n{ask[:600]}\n"
                      f"=== NODE httpRequest À COMPLÉTER ===\nnom: {g['node']}\n"
                      f"parameters actuels: "
                      f"{json.dumps(node.get('parameters') or {}, ensure_ascii=False)[:800]}\n"
                      f"nodes amont: {ups or '(aucun)'}\n=== MANQUE ===\n{g['msg']}\n\n"
                      "Renvoie UNIQUEMENT le JSON des parameters, avec l'URL COMPLÈTE de "
                      "la bonne API publique (parties dynamiques en expression ={{ }}), "
                      "cohérente avec le RÔLE de ce node (son nom).")
            raw = _gen_capped(
                prompt,
                config_model,
                on_usage=config_usage,
                cap=60,
                should_cancel=cancelled,
            )
            obj = extract_json(raw) if raw else None
            u = (obj or {}).get("url")
            u = u.get("value", "") if isinstance(u, dict) else (u or "")
            keep = False
            if u and "{{" in u and not _malformed_http_origin(u):
                keep = True          # dynamique : la vérification tranchera sur donnée réelle
            elif u:
                body_, code_ = _ce_fetch(u)
                keep = (body_ is not None) or code_ in (401, 403, 405, 429)
            if keep and isinstance(obj, dict):
                node["parameters"] = obj
                nfill += 1
                log(f"Étape « {g['node']} » : adresse complétée"
                    + (" et validée par un appel réel." if "{{" not in u else
                       " (dynamique, jugée à l'exécution)."))
            continue
        if t.endswith(".code"):
            js = (node.get("parameters") or {}).get("jsCode", "")
            prompt = (
                "Corrige ce code de node n8n Code. PROBLÈME : " + g["msg"] + ".\n"
                "RÈGLE : lis l'entrée avec $input.all() et traite CHAQUE source (détecte-la "
                "par ses champs présents) pour produire des sections séparées ; renvoie "
                "[{json:{...}}] rempli. Aucun réseau.\n"
                "PIÈGE n8n : une API qui répond un TABLEAU arrive en UN SEUL item "
                "(item.json = le tableau entier) — commence par l'éclater : "
                "if (Array.isArray(j)) { for (const e of j) ... } sinon les items sont "
                "silencieusement ignorés.\n"
                f"Nodes amont reliés : {ups or '(aucun)'}\n"
                f"But du workflow : {ask[:600]}\n\n=== CODE ACTUEL ===\n{js}\n\n"
                "=== CODE CORRIGÉ (UNIQUEMENT le JS) ===")
            raw = _gen_capped(
                prompt,
                code_model,
                on_usage=code_usage,
                cap=60,
                should_cancel=cancelled,
            )
            if not raw:
                continue
            s = raw.strip()
            import re as _re
            m = _re.search(r"```(?:js|javascript)?\s*(.*?)```", s, _re.S)
            s = (m.group(1).strip() if m else s)
            if "return" in s and "$input.all()" in s:
                node.setdefault("parameters", {})["jsCode"] = s
                nfill += 1
                code_changed = True
                log(f"Étape « {g['node']} » : code refait pour traiter toutes les sources.")
            continue
        prompt = (f"{_FILL_NODE_SYS}\n\n=== BUT DU WORKFLOW ===\n{ask[:600]}\n"
                  f"{(plan or '')[:400]}\n\n=== NODE À CONFIGURER ===\ntype: "
                  f"{node.get('type')}\nnom: {g['node']}\nnodes amont: {ups or '(aucun)'}\n"
                  f"parameters actuels: "
                  f"{json.dumps(node.get('parameters') or {}, ensure_ascii=False)[:1200]}"
                  f"{_node_schema_hint(node.get('type') or '')}\n\n"
                  f"=== MANQUE PRÉCIS ===\n{g['msg']}\n\n=== PARAMETERS CORRIGÉS (JSON) ===")
        # Banc rôles 27/07 : Flash égale GPT-OSS sur le code/JSON, mais répond ~4x plus
        # vite. GPT-OSS reste seulement un repli si le JSON Flash est inexploitable.
        raw = _gen_capped(prompt, config_model, on_usage=config_usage, cap=45,
                          should_cancel=cancelled)
        obj = extract_json(raw) if raw else None
        if not isinstance(obj, dict) or not obj:
            raw = _gen_capped(prompt, GPT_OSS_120B, on_usage=config_usage, cap=45,
                              should_cancel=cancelled)
            obj = extract_json(raw) if raw else None
        if not obj:
            continue
        if isinstance(obj, dict):
            node["parameters"] = obj
            nfill += 1
            log(f"Étape « {g['node']} » : configuration complétée (patron vérifié).")
    if nfill:
        _fix_expression_prefix(wf)
    return nfill, code_changed


def _fix_drive_defaults(wf: dict) -> int:
    """Uploads Google Drive sans driveId/folderId (classe p77, campagne) : n8n refuse
    l'activation. Défauts sûrs : My Drive / racine — le client peut recibler en 1 clic,
    mais le workflow s'active et s'exécute. Réparation déterministe."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".googledrive"):
            continue
        p = n.setdefault("parameters", {})
        op = str(p.get("operation") or "")
        # 'create' inclus : création de DOSSIER (resource=folder) qui exige aussi un driveId.
        if op in ("upload", "createFromText", "copy", "move", "create"):
            if not p.get("driveId"):
                p["driveId"] = {"__rl": True, "mode": "list", "value": "My Drive",
                                "cachedResultName": "My Drive"}
                nfix += 1
            if not p.get("folderId"):
                p["folderId"] = {"__rl": True, "mode": "list", "value": "root",
                                 "cachedResultName": "/ (Root folder)"}
                nfix += 1
    return nfix


def _fix_filter_options(wf: dict) -> int:
    """IF/Filter v2 : n8n exige conditions.options.caseSensitive à l'EXÉCUTION —
    son absence plante en runtime (« Cannot read properties of undefined (reading
    'caseSensitive') », vu 4×/12 sur la campagne live). Réparation déterministe."""
    nfix = 0
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if not (t.endswith(".if") or t.endswith(".filter")):
            continue
        conds = (n.get("parameters") or {}).get("conditions")
        if isinstance(conds, dict):
            opts = conds.setdefault("options", {})
            if "caseSensitive" not in opts:
                opts.update({"caseSensitive": True, "leftValue": "",
                             "typeValidation": "loose", "version": 2})
                nfix += 1
    return nfix


def _fix_switch_rules_schema(wf: dict) -> int:
    """Convert obsolete flat Switch v3 rules to the current n8n schema.

    n8n accepts creation of the old ``rules.rules`` shape but refuses activation
    with the opaque ``Could not find property option`` error. A flat list with a
    combinator represents one compound rule; its fallback remains output two.
    """
    changed = 0
    for node in wf.get("nodes") or []:
        if not (node.get("type") or "").lower().endswith(".switch"):
            continue
        params = node.setdefault("parameters", {})
        rules = params.get("rules")
        if not isinstance(rules, dict):
            continue
        # Deux variantes obsolètes sont émises par les modèles : ``rules.rules``
        # représente un groupe composé ; ``rules.values`` avec value1/value2 est
        # une liste de sorties. La seconde faisait planter n8n à l'activation avec
        # ``propertyValues[itemName] is not iterable`` (RH p67).
        compound = isinstance(rules.get("rules"), list)
        flat_values = isinstance(rules.get("values"), list) and any(
            isinstance(row, dict) and "value1" in row for row in rules.get("values") or []
        )
        if not compound and not flat_values:
            continue
        raw_rules = rules.get("rules") if compound else rules.get("values")
        old_rules = [row for row in raw_rules if isinstance(row, dict)]
        if not old_rules:
            continue
        conditions = []
        for idx, row in enumerate(old_rules):
            operation = str(row.get("operation") or "equal")
            right = row.get("value2", "")
            if operation == "equal" and isinstance(right, bool):
                operator = {
                    "type": "boolean",
                    "operation": "true" if right else "false",
                    "singleValue": True,
                }
                right = ""
            elif operation in {"larger", "largerEqual", "smaller", "smallerEqual"}:
                operator = {
                    "type": "number",
                    "operation": {
                        "larger": "gt", "largerEqual": "gte",
                        "smaller": "lt", "smallerEqual": "lte",
                    }[operation],
                }
            elif operation in {"isEmpty", "isNotEmpty"}:
                operator = {
                    "type": "string",
                    "operation": "empty" if operation == "isEmpty" else "notEmpty",
                    "singleValue": True,
                }
                right = ""
            else:
                operator = {"type": "string", "operation": operation}
            conditions.append({
                "id": f"fluxo-switch-{idx}",
                "leftValue": row.get("value1", ""),
                "rightValue": right,
                "operator": operator,
            })
        condition_options = {
            "caseSensitive": True,
            "leftValue": "",
            "typeValidation": "strict",
            "version": 2,
        }
        if compound:
            values = [{
                "conditions": {
                    "options": condition_options,
                    "conditions": conditions,
                    "combinator": rules.get("combinator") or "and",
                },
                "renameOutput": True,
                "outputKey": "VERT",
            }]
        else:
            # Chaque ancienne ligne était une sortie distincte du Switch ; les
            # conserver séparées évite de transformer « score >=80 / >=50 » en
            # un AND qui rendrait la seconde branche inatteignable.
            values = [{
                "conditions": {
                    "options": dict(condition_options),
                    "conditions": [condition],
                    "combinator": "and",
                },
                "renameOutput": True,
                "outputKey": f"Règle {idx + 1}",
            } for idx, condition in enumerate(conditions)]
        params["rules"] = {"values": values}
        options = params.setdefault("options", {})
        options["fallbackOutput"] = "extra"
        options.pop("allMatchingOutputs", None)
        node["typeVersion"] = max(float(node.get("typeVersion") or 0), 3.2)
        changed += 1
    return changed


def _repair_invalid_workflow_json(raw: str, log, meter=None, cancelled=None) -> dict | None:
    """Recover a structurally complete workflow whose JSON syntax is damaged.

    Long graph generations occasionally contain a single missing comma or brace.  A
    targeted syntax-only pass is safer and cheaper than asking another large model to
    reinvent the whole graph.  Semantic validation and the normal repair pipeline still
    run afterwards, so this function does not bypass any delivery gate.
    """
    if not raw or "{" not in raw:
        return None
    prompt = (
        "Répare UNIQUEMENT la syntaxe JSON du document ci-dessous. Ne supprime, "
        "n'ajoute, ne renomme et ne réordonne aucun nœud, champ, connexion ou valeur. "
        "Réponds uniquement avec le JSON strict complet, sans markdown.\n\n" + raw
    )
    fixed = _gen_capped(
        prompt,
        FLASH,
        on_usage=(meter.usage("repair", "json_syntax_repair") if meter else None),
        cap=90,
        on_error=lambda message: log(f"Réparation syntaxique JSON : {message}"),
        should_cancel=cancelled,
    )
    candidate = extract_json(fixed) if fixed else None
    if isinstance(candidate, dict) and candidate.get("nodes"):
        log("JSON long récupéré par une réparation syntaxique ciblée (graphe conservé).")
        return candidate
    return None


def _fix_stale_year(wf: dict) -> int:
    """Année EN DUR périmée dans une URL « calendrier courant » (ex : date.nager.at) ->
    expression dynamique {{ new Date().getFullYear() }} (ne périme jamais)."""
    import re as _re
    nfix = 0
    for n in wf.get("nodes") or []:
        p = n.get("parameters") or {}
        url = p.get("url")
        if not isinstance(url, str) or "date.nager.at" not in url:
            continue
        m = _re.search(r"/(20\d{2})/", url)
        if m and "{{" not in url:   # même l'année courante en dur périme en janvier
            p["url"] = "=" + url.replace(f"/{m.group(1)}/",
                                         "/{{ new Date().getFullYear() }}/")
            nfix += 1
    return nfix


_FLAKY_HOSTS = ("overpass-api.de", "overpass.kumi.systems",
                "nominatim.openstreetmap.org", "api.openstreetmap.org")


def _fix_flaky_http_retry(wf: dict) -> int:
    """API publiques gratuites (Overpass, Nominatim...) : renvoient par intermittence
    429/504/406 sous charge (mesuré : même requête -> 200/406/504/200 coup sur coup).
    Sans réessai, le workflow plante un jour sur deux. On force retryOnFail. Déterministe."""
    nfix = 0
    for n in wf.get("nodes") or []:
        if not (n.get("type") or "").lower().endswith(".httprequest"):
            continue
        url = str((n.get("parameters") or {}).get("url") or "")
        if any(h in url for h in _FLAKY_HOSTS) and not n.get("retryOnFail"):
            n["retryOnFail"] = True
            n["maxTries"] = 5
            n["waitBetweenTries"] = 5000
            nfix += 1
    return nfix


def _fix_missing_sibling_credential(wf: dict) -> int:
    """Un node d'un type à credential se retrouve SANS credential alors qu'un autre node
    du MÊME type en a un (ex : deux nodes Gemini, un seul relié -> le second plante à
    l'exécution). On recopie le credential du frère. httpRequest/webhook exclus (leur
    credential est légitimement optionnel/variable). Déterministe."""
    def _real(cred: dict | None) -> bool:   # credential réellement branché (id non vide)
        return any((v or {}).get("id") for v in (cred or {}).values())

    nfix = 0
    by_type: dict = {}
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if t.endswith(".httprequest") or t.endswith(".webhook"):
            continue
        if _real(n.get("credentials")):
            by_type.setdefault(n.get("type"), n["credentials"])
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        if t.endswith(".httprequest") or t.endswith(".webhook"):
            continue
        # id vide (ex : {"googleSheetsOAuth2Api":{"id":"","name":".."}}) = à recopier aussi
        if n.get("type") in by_type and not _real(n.get("credentials")) and not n.get("disabled"):
            src = by_type[n["type"]]
            n["credentials"] = {k: dict(v) for k, v in src.items()}
            nfix += 1
    return nfix


def _fix_idempotent_storage(wf: dict) -> int:
    """Création de spreadsheet dans un workflow à cron -> motif « trouver-ou-créer »
    (recherche Drive + réduction à 1 item + IF + create SEULEMENT si absent + merge).
    Transformation déterministe, TESTÉE en réel contre n8n (idempotence prouvée sur
    deux runs : le create est sauté quand la feuille existe). Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_idempotent_storage as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_malformed_idem_search(wf: dict) -> int:
    """Motif trouver-ou-créer dont le nœud de recherche est une CRÉATION de dossier Drive
    au lieu d'une recherche fileFolder -> renvoie un id de dossier utilisé comme id de Sheet
    -> « Bad request ». Corrige le nœud en place. Déterministe. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_malformed_idem_search as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_broken_aggregator(wf: dict) -> int:
    """Agrégateur au fallback halluciné ($('Précédent'), $('HTTP Request')...) -> son code
    est REMPLACÉ par le bloc d'agrégation prouvé (patch d'un seul nœud, pas de loterie de
    régénération). Déterministe. Voir eval/code_blocks.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from code_blocks import swap_broken_aggregator as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_return_shape(wf: dict) -> int:
    """Dernier return = objet nu {json:...} au lieu d'un tableau d'items -> crash n8n ;
    enveloppé dans [ ]. Déterministe, 0 FP par construction. Voir idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_return_shape as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_input_item_mode(wf: dict) -> int:
    """$input.item en mode tous-les-items (ou .all() en mode par-item) -> crash n8n
    garanti ; corrigé en place. Déterministe, 0 FP par construction. Voir idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_input_item_mode as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_ia_retry(wf: dict) -> int:
    """Retry automatique sur les nœuds IA (503/quota transitoires). Voir idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_ia_retry as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_js_apostrophes(wf: dict) -> int:
    """Apostrophe française qui casse une chaîne JS ('aujourd'hui') -> SyntaxError à
    l'exécution (campagne p16). Échappée, gardé par vérification V8. Voir eval/js_lint.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from js_lint import fix_js_apostrophes as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_source_resilience(wf: dict) -> int:
    """Sources réseau (GET/RSS) : retry ×3, et continue-sur-erreur quand elles alimentent
    un Merge multi-entrées — une source morte ne tue plus la fiche du jour (vu en réel :
    timeout hnrss -> aucun email). Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_source_resilience as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_idem_batch_carry(wf: dict) -> int:
    """Motif trouver-ou-créer en flux batch (cron) : seule la 1re ligne survivait au
    transport de l'id (vu en réel : fiche emploi à 1 offre au lieu de N). Recombinaison
    post-merge + executeOnce sur le create. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_idem_batch_carry as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_search_always_output(wf: dict) -> int:
    """Recherche Drive sans alwaysOutputData devant un IF (motif imité par le
    modèle) -> branche morte au premier run. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_search_always_output as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_notion_database_page(wf: dict) -> int:
    """Notion « créer page de base » à la forme inventée (refus d'activation, campagne
    p06) -> forme réelle du node (resourceLocator + propertiesUi). Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_notion_database_page as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_default_timezone(wf: dict) -> int:
    """settings.timezone absent -> le « 7h45 Paris » du nom tourne en réalité en UTC
    (vu 3 builds de suite). Produit français : Europe/Paris par défaut. Idempotent."""
    st = wf.setdefault("settings", {})
    if st.get("timezone"):
        return 0
    if any("scheduletrigger" in (n.get("type") or "").lower()
           or ".cron" in (n.get("type") or "").lower()
           for n in wf.get("nodes") or []):
        st["timezone"] = "Europe/Paris"
        return 1
    return 0


def _fix_cred_variant(wf: dict, cred_index: dict | None = None) -> int:
    """Variante de credential du même service (OAuth2 vs token) selon l'inventaire
    réel. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_cred_variant as _fx
        if cred_index is None:
            gj = json.load(open(EVAL / "golden_creds.json"))
            cred_index = {t: {"id": v.get("id"), "name": v.get("name")}
                          for t, v in (gj.get("credentials") or {}).items()}
        else:
            cred_index = {t: (v[0] if isinstance(v, list) and v else v)
                          for t, v in cred_index.items()}
        return _fx(wf, cred_index)
    except Exception:  # noqa: BLE001
        return 0


def _fix_dg(name):
    def _w(wf):
        try:
            import sys as _s
            _s.path.insert(0, str(EVAL))
            import idem_fix as _m
            return getattr(_m, name)(wf)
        except Exception:  # noqa: BLE001
            return 0
    # _deterministic_reheal uses __name__ as the repair class persisted in
    # repair_pairs.jsonl.  Preserve the delegated repair name instead of
    # collapsing every generated wrapper into the meaningless class ``_w``.
    _w.__name__ = name
    _w.__qualname__ = name
    return _w


def _fix_validator_schema(wf: dict) -> int:
    """Reapply validator repairs after every possible late LLM mutation."""
    repaired, applied = repair(wf, validate(wf, _catalog()))
    if repaired is not wf:
        wf.clear()
        wf.update(repaired)
    return len(applied)


_fix_drive_queryless_search = _fix_dg("fix_drive_queryless_search")
_fix_idempotent_sheet_merge = _fix_dg("fix_idempotent_sheet_merge")
_fix_hubspot_v3_props = _fix_dg("fix_hubspot_v3_props")
_fix_sheet_named_tab = _fix_dg("fix_sheet_named_tab")
_fix_slack_empty_target = _fix_dg("fix_slack_empty_target")
_fix_drive_search_method = _fix_dg("fix_drive_search_method")
_fix_drive_folder_pdf_listing = _fix_dg("fix_drive_folder_pdf_listing")
_fix_hubspot_search_method = _fix_dg("fix_hubspot_search_method")
_fix_schedule_interval = _fix_dg("fix_schedule_interval")
_fix_splitout_source = _fix_dg("fix_splitout_source")
_fix_folder_foc = _fix_dg("fix_folder_find_or_create")
_fix_append_data = _fix_dg("fix_append_data_source")
_fix_gemini_pdf_binary_input = _fix_dg("fix_gemini_pdf_binary_input")
_fix_unprotected_code_reference = _fix_dg("fix_unprotected_code_reference")
_fix_ambiguous_item_fallback = _fix_dg("fix_ambiguous_item_fallback")
_fix_single_event_item_references = _fix_dg("fix_single_event_item_references")
_fix_code_reference_default_guards = _fix_dg("fix_code_reference_default_guards")
_fix_drive_download_binary_text = _fix_dg("fix_drive_download_binary_text")
_fix_gemini_markdown_response_parser = _fix_dg("fix_gemini_markdown_response_parser")
_fix_native_parameter_aliases = _fix_dg("fix_native_parameter_aliases")
_fix_unconfigured_exception_alert = _fix_dg("fix_unconfigured_exception_alert")
_fix_safe_stop_as_noop = _fix_dg("fix_safe_stop_as_noop")


def _fix_dataflow(name):
    """Load one conservative field-contract repair without coupling server imports."""
    def _wrapped(wf):
        try:
            import sys as _s
            _s.path.insert(0, str(EVAL))
            import dataflow_fix as _module
            return getattr(_module, name)(wf)
        except Exception:  # noqa: BLE001
            return 0
    # Keep outcome attribution usable when this wrapper is applied from the
    # generic deterministic repair loop.
    _wrapped.__name__ = name
    _wrapped.__qualname__ = name
    return _wrapped


_fix_canonical_field_refs = _fix_dataflow("fix_canonical_field_refs")
_fix_unmerged_code_inputs = _fix_dataflow("fix_unmerged_code_inputs")
_fix_post_action_context_refs = _fix_dataflow("fix_post_action_context_refs")


def _apply_traced_fix(wf: dict, fix, cls: str) -> int:
    """Apply one direct repair and attach it to the active build trace."""
    import copy as _copy
    before = _copy.deepcopy(wf)
    changed = fix(wf) or 0
    if changed:
        try:
            from pair_log import record as _record
            _record(before, wf, cls)
        except Exception:  # noqa: BLE001
            pass
    return changed


def _fix_trigger_intent(wf: dict, ask: str) -> int:
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_trigger_intent as _fx
        return _fx(wf, ask)
    except Exception:  # noqa: BLE001
        return 0


def _fix_model_agnostic_structure(wf: dict) -> int:
    """typeVersion inventee/sortie fantome/racine orpheline — independant du
    modele generateur. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_model_agnostic_structure as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_gemini_model_id(wf: dict) -> int:
    """Texte métier dans modelId d'un nœud Gemini (slot mal rangé, build #19) ->
    modèle par défaut. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_gemini_model_id as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_gmail_get(wf: dict) -> int:
    """Gmail get avec paramètres inventés (Bad request, campagne p08) -> forme prouvée
    par le marché (downloadAttachments, messageId $json.id). Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_gmail_get as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_agent_prompt_type(wf: dict) -> int:
    """Agent avec text rempli mais promptType!=define -> « No prompt specified » ;
    corrigé en place. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_agent_prompt_type as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_webhook_response_mode(wf: dict) -> int:
    """Webhook sans responseMode:'responseNode' avec des nœuds de réponse présents ->
    500 garanti à l'exécution ; corrigé en place. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_webhook_response_mode as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_service_substitution(wf: dict, cred_index: dict | None = None) -> int:
    """Le service demandé n'a PAS de compte chez l'utilisateur mais un ÉQUIVALENT en a
    un -> le nœud est substitué (Gemini à la place d'OpenAI...). L'analyse des
    credentials décide de ce qu'on utilise. Déterministe. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import (fix_mail_substitution, fix_service_substitution,
                              fix_sheet_substitution)
        if cred_index is None:
            # contexte banc doré : reconstruire {type: {id,name}} depuis golden_creds
            gj = json.load(open(EVAL / "golden_creds.json"))
            cred_index = {t: {"id": v.get("id"), "name": v.get("name")}
                          for t, v in (gj.get("credentials") or {}).items()}
        else:
            cred_index = {t: (v[0] if isinstance(v, list) and v else v)
                          for t, v in cred_index.items()}
        # familles : LLM-chat (historique) + email (Outlook->Gmail, envoi seul)
        # + tableur (Excel->Sheets, ajout de lignes seul) — mappages sûrs uniquement
        return (fix_service_substitution(wf, cred_index)
                + fix_mail_substitution(wf, cred_index)
                + fix_sheet_substitution(wf, cred_index))
    except Exception:  # noqa: BLE001
        return 0


def _fix_structural_dedup(wf: dict) -> int:
    """Noms en double / auto-boucles / orphelins recâblés (motif émis en double par le
    modèle -> graphe cassé). Déterministe, idempotent. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_structural_dedup as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_read_masquerade(wf: dict) -> int:
    """'Lire X' qui CRÉE un spreadsheet (dédup morte, Sheets qui s'accumulent) -> vraie
    lecture alimentée par une recherche Drive par nom. Déterministe. Voir eval/idem_fix.py."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_read_masquerade as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_merge_recombine(wf: dict) -> int:
    """Merge 'chooseBranch' avec >=2 entrées (jette une branche) -> 'append'. Déterministe."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_merge_recombine as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _fix_sheets_append(wf: dict) -> int:
    """googleSheets append/update en defineBelow -> autoMapInputData (évite « Could not
    get parameter » et « Column names updated »). Prouvé en exécution réelle."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from idem_fix import fix_sheets_append_schema as _fx
        return _fx(wf)
    except Exception:  # noqa: BLE001
        return 0


def _prod_high(wf: dict) -> list:
    """Défauts prêt-pour-prod HAUTS (prod_lint) formatés comme des échecs de livraison.
    Le contrôleur STATIQUE voit ce que l'exécution ne voit pas : bugs SILENCIEUX qui ne
    plantent pas mais produisent la mauvaise chose (nœud « Lire » configuré en create,
    merge qui mélange, idempotence, parseur Gemini creux...). Branché dans la barrière ->
    chaque classe connue devient un verrou de livraison. Gratuit (aucun LLM)."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from prod_lint import lint as _pl
        return [{"node": d.get("node"), "status": "error", "cls": d.get("cls"),
                 "msg": "contrôle prêt-pour-prod : " + (d.get("msg") or "")[:120]}
                for d in _pl(wf) if d.get("sev") == "haut"]
    except Exception:  # noqa: BLE001
        return []


def _deterministic_reheal(wf: dict) -> int:
    """Applique TOUTES les réparations déterministes structurelles au workflow et renvoie
    le nombre de corrections. Utilisé quand l'EXÉCUTION RÉELLE échoue : on tente de
    guérir sans IA AVANT de régénérer — les réparations sont fiables, la régénération non.
    Chaque nouvelle classe déterministe se met alors à GUÉRIR, plus seulement détecter."""
    n = 0
    for fx in (_fix_validator_schema, _fix_model_agnostic_structure,
               _fix_drive_queryless_search, _fix_hubspot_v3_props,
               _fix_sheet_named_tab, _fix_slack_empty_target,
               _fix_drive_search_method, _fix_drive_folder_pdf_listing,
               _fix_hubspot_search_method, _fix_schedule_interval,
               _fix_splitout_source, _fix_folder_foc, _fix_append_data,
               _fix_structural_dedup, _fix_service_substitution,
               _fix_cred_variant, _fix_default_timezone,
               _fix_js_apostrophes, _fix_notion_database_page, _fix_gmail_get,
               _fix_gemini_model_id, _fix_native_parameter_aliases,
               _fix_unconfigured_exception_alert,
               _fix_safe_stop_as_noop,
               _fix_gemini_pdf_binary_input,
               _fix_drive_download_binary_text,
               _fix_gemini_markdown_response_parser,
               _fix_unprotected_code_reference,
               _fix_ambiguous_item_fallback,
               _fix_single_event_item_references,
               _fix_code_reference_default_guards,
               _fix_search_always_output,
               _fix_webhook_response_mode, _fix_agent_prompt_type, _fix_ia_retry,
               _fix_filter_options, _fix_switch_rules_schema,
               _fix_drive_defaults, _fix_missing_sibling_credential, _fix_flaky_http_retry,
               _fix_source_resilience,
               _fix_malformed_idem_search, _fix_idem_batch_carry,
               _fix_read_masquerade, _fix_canonical_field_refs,
               _fix_unmerged_code_inputs, _fix_post_action_context_refs,
               _fix_broken_aggregator,
               _fix_input_item_mode, _fix_return_shape, _fix_idempotent_storage,
               _fix_idempotent_sheet_merge,
               _fix_merge_recombine, _fix_sheets_append, _fix_stale_year,
               _fix_expression_prefix):
        try:
            import copy as _cp
            _before = _cp.deepcopy(wf)
            _d = fx(wf) or 0
            n += _d
            if _d:
                try:
                    import sys as _s
                    _s.path.insert(0, str(EVAL))
                    from pair_log import record as _rec
                    _rec(_before, wf, getattr(fx, "__name__", "fix"))
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
    return n


def _enforce_native_delivery_contracts(wf: dict, ask: str = "", answers: str = "",
                                       log=lambda _m: None) -> int:
    """Close native-node contracts before the first n8n import.

    These corrections used to run only after an attempted live import.  That made a
    named Notion database and an optional empty exception alert appear as a hard n8n
    failure, even though both have deterministic, safe handling.  They must happen
    *before* the sandbox, otherwise the live oracle cannot validate the repaired graph.
    """
    changed = 0
    if _fix_notion_database_page(wf):
        changed += 1
        log("Contrat Notion normalisé (databasePage + resourceLocator + propriétés).")
    try:
        from idem_fix import (fix_notion_by_title, fix_safe_stop_as_noop,
                              fix_unconfigured_exception_alert)
        context = f"{ask}\n{answers}"
        if fix_notion_by_title(wf, context):
            changed += 1
            log("Base/page Notion citée : résolution par titre câblée avant le banc.")
        if fix_unconfigured_exception_alert(wf):
            changed += 1
            log("Alerte d'exception optionnelle sans destinataire neutralisée avant le banc.")
        if fix_safe_stop_as_noop(wf):
            changed += 1
            log("Arrêt de sûreté terminal converti en sortie verte avant le banc.")
    except Exception:  # noqa: BLE001
        pass
    if _fix_switch_rules_schema(wf):
        changed += 1
        log("Contrat Switch normalisé avant import n8n.")
    return changed


# service NOMMÉ dans la demande -> signatures qui prouvent sa présence dans le graphe
_SERVICE_HINTS = {
    "stripe": (".stripe", "api.stripe.com"),
    "slack": (".slack", "slack.com/api"),
    "notion": (".notion", "api.notion.com"),
    "gmail": (".gmail", "gmail.googleapis.com"),
    "google sheets": (".googlesheets", "sheets.googleapis.com"),
    "hubspot": (".hubspot", "hubapi.com"),
    "salesforce": (".salesforce", "salesforce.com"),
    "pipedrive": (".pipedrive", "api.pipedrive.com"),
    "zendesk": (".zendesk", "zendesk.com/api"),
    "xero": (".xero", "api.xero.com"),
    "airtable": (".airtable", "api.airtable.com"),
    "telegram": (".telegram", "api.telegram.org"),
    # « calendrier »/« agenda » nus sont ambigus (vu p10 : « calendrier GoHighLevel »,
    # livraison verte juste) : on n'exige Google Calendar que si le PRODUIT est nommé
    "google agenda": (".googlecalendar", "googleapis.com/calendar"),
    "agenda google": (".googlecalendar", "googleapis.com/calendar"),
    "google calendar": (".googlecalendar", "googleapis.com/calendar"),
    "calendly": ("calendly",),
    # Les signatures préfixées par un point exigent le TYPE n8n natif. Un nœud
    # HTTP simplement renommé « QuickBooks » ne couvre pas le contrat client.
    "quickbooks": (".quickbooks",),
    "shopify": (".shopify", "myshopify.com"),
    "woocommerce": ("woocommerce", "wc-api", "wc/v3"),
    "mailchimp": (".mailchimp", "api.mailchimp.com"),
    "openai": (".openai", ".lmchatopenai", ".lmopenai"),
}

_NATIVE_REQUIRED_SERVICES = {"quickbooks", "quickbooksonline", "openai"}


def _uncovered_services(ask_text: str, wf: dict) -> list:
    """Services NOMMÉS dans la demande sans AUCUN nœud correspondant : la livraison a
    silencieusement réduit le périmètre. Vu build #20 réel : Stripe + Agenda + Slack
    demandés explicitement, squelette CRM livré sans (l'aimant à squelette : la
    consigne « garde la structure prouvée » a jeté la moitié des exigences).
    Déterministe — on ne flague que les noms de service EXPLICITES."""
    import re
    a = (ask_text or "").lower()
    # Une adresse de test comme client@gmail.com décrit une VALEUR, pas le produit
    # Gmail. Sans ce retrait, un workflow Typeform -> Slack -> Sheets tout-vert est
    # régénéré et escaladé uniquement pour ajouter une intégration jamais demandée.
    a = re.sub(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", "", a)
    blob = json.dumps(wf, ensure_ascii=False).lower()
    missing = []
    for kw, sigs in _SERVICE_HINTS.items():
        if re.search(r"\b" + kw, a) and not any(s in blob for s in sigs):
            missing.append(kw)
    return missing


def _accept_preassembled_coverage(ask_text: str, wf: dict | None, log) -> dict | None:
    """Keep a deterministic assembly only when it covers every named service.

    A proven fragment chain is valuable only if it fulfils the client's complete
    contract.  Rejecting an incomplete assembly here prevents a costly n8n live
    run followed by a second full generation.  The normal generator then receives
    the explicit integration requirements already present in its prompt.
    """
    if not wf:
        return None
    missing = _uncovered_services(ask_text, wf)
    if not missing:
        return wf
    log("Assemblage écarté avant test n8n : intégration(s) contractuelle(s) absente(s) "
        + ", ".join(missing) + ". Génération complète sous contrat.")
    return None


def _generation_requirement_lines(checklist: dict) -> list[str]:
    """Convert the client contract into generation constraints.

    The same explicit integrations checked by the final client validator must be
    visible before the first generation.  Otherwise a cheap first draft can look
    structurally clean while silently replacing Salesforce or Zendesk with a
    generic Sheet, wasting a full retry before the missing scope is detected.
    """
    lines: list[str] = []
    channels = [str(value) for value in checklist.get("canaux_sortie") or [] if value]
    if channels:
        lines.append("Canaux de sortie EXIGÉS : " + ", ".join(channels))
    trigger = checklist.get("declencheur")
    if trigger not in (None, "", "non_dit"):
        lines.append("Déclencheur exigé : " + str(trigger))
    services = list(dict.fromkeys(
        str(value) for value in checklist.get("services_nommes") or [] if value
    ))
    if services:
        lines.append("Intégrations explicitement demandées : " + ", ".join(services)
                     + ". Elles doivent avoir des nœuds réels, câblés et utiles ; "
                       "un outil générique ne les remplace pas.")
        native = [
            value for value in services
            if re.sub(r"[^a-z0-9]", "", value.lower()) in _NATIVE_REQUIRED_SERVICES
        ]
        if native:
            lines.append(
                "Nœuds n8n NATIFS obligatoires pour : " + ", ".join(native)
                + ". Interdit de les remplacer par HTTP Request ou par un autre "
                  "fournisseur ; rattacher leurs credentials natifs."
            )
    for shape in checklist.get("forme") or []:
        lines.append("Forme du contenu : " + str(shape))
    return lines


def _best_live_candidate(current, wf: dict, report: list, fixes: int,
                         live: dict | None, live_bad: list):
    """Keep only a candidate that was actually run by the real n8n gate.

    A disabled gate is an unknown result, not a zero-error execution.  Treating it
    as a winner used to let an older, semantically unrelated candidate replace the
    best local build at the end of a job.
    """
    if not isinstance(live, dict) or not live.get("ran"):
        return current
    candidate = (wf, report, fixes, live, len(live_bad))
    if current is None or candidate[4] < current[4]:
        return candidate
    return current


def _local_candidate_score(ask: str, answers: str, wf: dict, report: list) -> tuple:
    """Rank local candidates by requested-service coverage before technical defects.

    A clean-looking lead workflow must never outrank a noisier invoice workflow when
    the request explicitly requires Google Sheets and Slack.  Live execution, when
    available, still has priority through ``_best_live_candidate``.
    """
    bad, _ = _exec_split(report)
    missing = _uncovered_services(f"{ask} {answers}", wf)
    return len(missing), len(bad)


def _slot_inventory(wf: dict) -> list:
    """MODE ASSEMBLAGE : les « cases métier » modifiables d'un graphe prouvé — feuilles
    string/nombre des parameters, HORS plomberie (expressions avec $(...) ou {{ }}, champs
    __rl/mode/cache) et HORS nœuds Code (le code prouvé ne se touche jamais)."""
    slots = []

    def walk(obj, path, ni, nname):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in ("__rl", "mode", "cachedResultName", "cachedResultUrl"):
                    continue
                walk(v, path + [k], ni, nname)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, path + [i], ni, nname)
        elif isinstance(obj, str):
            if 2 <= len(obj) <= 4000 and "$(" not in obj and "{{" not in obj:
                slots.append({"node": ni, "nname": nname, "path": path, "value": obj})
        elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
            slots.append({"node": ni, "nname": nname, "path": path, "value": obj})

    for i, n in enumerate(wf.get("nodes") or []):
        if (n.get("type") or "").lower().endswith(".code"):
            continue
        walk(n.get("parameters") or {}, [], i, n.get("name", "?"))
    return slots


def _apply_slot(wf: dict, slot: dict, val):
    o = (wf["nodes"][slot["node"]]).get("parameters") or {}
    *head, last = slot["path"]
    for k in head:
        o = o[k]
    old = o[last]
    if isinstance(old, bool):
        return False
    if isinstance(old, int) and not isinstance(old, bool):
        try:
            val = int(val)
        except Exception:  # noqa: BLE001
            return False
    elif isinstance(old, float):
        try:
            val = float(val)
        except Exception:  # noqa: BLE001
            return False
    elif not isinstance(val, str):
        val = str(val)
    o[last] = val
    return True


def _assemble_from_skeleton(sk: dict, ask: str, answers: str, log, meter,
                            model: str) -> dict | None:
    """FERME LE CANAL DE MUTATION : pour une intention couverte par un graphe PROUVÉ, le
    modèle ne ré-émet RIEN — il remplit un FORMULAIRE (horaire, titres, destinataire,
    seuils...) et le graphe prouvé est assemblé déterministiquement autour. Mesuré sur
    17 builds : chaque ré-émission complète mutait quelque chose de prouvé (requête de
    recherche supprimée, return d'objet nu, motif dupliqué...) ; ici c'est impossible,
    la structure et le code ne passent jamais par le modèle."""
    wf = json.loads(json.dumps(sk["workflow"]))
    return _fill_slots(wf, ask, answers, log, meter, model)


def _fill_slots(wf: dict, ask: str, answers: str, log, meter,
                model: str) -> dict | None:
    """Remplit les cases métier d'un graphe (prouvé ou composé) : le modèle renvoie
    {numéro: nouvelle_valeur}, appliqué déterministiquement. Partagé par le mode
    assemblage (squelette entier) et le COMPOSEUR (fragments)."""
    slots = _slot_inventory(wf)
    if not slots:
        return None
    lines = []
    for i, s in enumerate(slots):
        v = str(s["value"])
        v = (v[:160] + "…") if len(v) > 160 else v
        lines.append(f"{i}. [{s['nname']} · {s['path'][-1]}] = {json.dumps(v, ensure_ascii=False)}")
    prompt = (
        "Un graphe d'automatisation PROUVÉ va être réutilisé tel quel. D'ABORD : si ce "
        "graphe ne correspond PAS au BUT de la demande (autre métier, autre finalité), "
        "réponds exactement INADAPTE et rien d'autre. Sinon, tu ne peux changer QUE les "
        "cases ci-dessous (valeurs métier) : renvoie UNIQUEMENT un objet JSON "
        "{\"<numéro>\": nouvelle_valeur} pour les cases à adapter (horaires, "
        "destinataires, titres, seuils, textes de prompt...). {} si tout est déjà bon.\n\n"
        f"=== DEMANDE ===\n{ask}\n{answers}\n\n=== CASES ===\n" + "\n".join(lines))
    raw = _gen_capped(prompt, model,
                      on_usage=(meter.usage("gen", "skeleton_fill")
                                if meter else None),
                      cap=120,
                      on_error=lambda message: log(f"Assemblage : {message}"))
    if raw and "INADAPTE" in raw.upper()[:40]:
        log("Le graphe prouvé ne correspond pas au but de la demande — on n'assemble "
            "pas, on génère.")
        return None
    obj = extract_json(raw) if raw else None
    if not isinstance(obj, dict):
        obj = {}
    applied = 0
    for k, v in obj.items():
        try:
            i = int(k)
            if 0 <= i < len(slots) and _apply_slot(wf, slots[i], v):
                applied += 1
        except Exception:  # noqa: BLE001
            continue
    log(f"Mode assemblage : graphe prouvé réutilisé tel quel, {applied} valeur(s) "
        "métier adaptée(s) — le modèle n'a réécrit ni structure ni code.")
    return wf


def _compose_from_chain(ask: str, answers: str, log, meter,
                        model: str) -> dict | None:
    """COMPOSEUR (v0) : quand aucun squelette entier ne matche, le modèle choisit une
    CHAÎNE dans le menu des chaînes connues (fragments prouvés) — ou AUCUNE. Si une
    chaîne colle, le graphe est composé déterministiquement (structure, code et câblage
    ne passent jamais par le modèle) puis les cases métier sont remplies. Sinon None ->
    génération classique (fallback intact)."""
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from composer import (CHAINES, catalogue, catalogue_pertinent, compose,
                              valider_chaine)
    except Exception:  # noqa: BLE001
        return None
    cat_ = catalogue()
    cat_menu = catalogue_pertinent(f"{ask} {answers}", k=60)
    menu = []
    for k, frags in CHAINES.items():
        desc = " -> ".join(cat_[f]["desc"].split("(")[0].strip() for f in frags
                           if f in cat_)
        menu.append(f"- {k} : {desc}")
    # CHAÎNE LIBRE : au-delà du menu, le modèle peut ASSEMBLER depuis le catalogue
    # complet (fragments minés des squelettes prouvés). L'assemblage est validé
    # DÉTERMINISTIQUEMENT (grammaire des transitions minée sur 9 156 templates,
    # règle réponse-webhook, collisions gérées par renommage) — le modèle propose,
    # la grammaire dispose.
    catalog_lines = [f"  {k} [{v['categorie']}] {v['desc'][:70]}"
                     for k, v in sorted(cat_menu.items())]
    raw = _gen_capped(
        "Choisis la chaîne de modules PROUVÉS qui réalise cette demande.\n"
        "Réponds UNE SEULE ligne, parmi :\n"
        "- le nom exact d'une chaîne connue ;\n"
        "- LIBRE: cle1 > cle2 > ... (assemble depuis le catalogue, commence par un "
        "DECLENCHEUR, termine par une REPONSE si un fragment répond au webhook) ;\n"
        "- AUCUNE si rien ne convient VRAIMENT (dans le doute : AUCUNE).\n\n"
        f"=== DEMANDE ===\n{ask}\n{answers}\n\n=== CHAÎNES CONNUES ===\n"
        + "\n".join(menu) + "\n\n=== CATALOGUE DE FRAGMENTS ===\n"
        + "\n".join(catalog_lines),
        model, on_usage=(meter.usage("gen", "fragment_selection")
                         if meter else None), cap=80,
        on_error=lambda message: log(f"Sélection de fragments : {message}"))
    choice = (raw or "").strip().splitlines()[0].strip() if raw else ""
    chaine = None
    if choice.upper().startswith("LIBRE"):
        keys = [k.strip() for k in choice.split(":", 1)[-1].replace(">", ",").split(",")
                if k.strip()]
        probs = valider_chaine(keys, cat_)
        if not probs and 2 <= len(keys) <= 30:
            chaine = keys
            log(f"Composeur : chaîne LIBRE de {len(keys)} fragments validée par la "
                "grammaire du marché — assemblage déterministe.")
        else:
            log("Composeur : assemblage libre refusé ("
                + "; ".join(probs[:2] if probs else ["longueur"]) + ") — repli.")
    else:
        name = choice.split()[0].strip(".,;:") if choice else ""
        if name in CHAINES:
            chaine = CHAINES[name]
            log(f"Composeur : chaîne « {name} » assemblée depuis les fragments prouvés "
                "(structure et code certifiés, le modèle ne remplit que les valeurs "
                "métier).")
    if not chaine:
        return None
    try:
        wf = compose(chaine, cat_)
    except Exception:  # noqa: BLE001
        return None
    # Le catalogue ne contient pas encore un fragment certifié pour chaque produit.
    # Une chaîne qui remplace Shopify/Zendesk par son chemin CRM générique n'est pas
    # une approximation acceptable : on la refuse AVANT le remplissage et AVANT le
    # déploiement n8n, puis le générateur reçoit le contrat d'intégrations explicite.
    if _accept_preassembled_coverage(f"{ask} {answers}", wf, log) is None:
        return None
    return _fill_slots(wf, ask, answers, log, meter, model) or wf


def _build_once(ask: str, answers: str, plan: str, recipes: str, shape: str,
                sources: list, feedback: str, log, model: str = FLASH,
                on_wf=None, meter=None, deadline: float | None = None,
                avail: str = "", skeleton: str = "",
                preassembled: dict | None = None,
                cancelled=None, role_policy: str = "current") -> tuple[dict, list, int]:
    """UN cycle génération -> réparation déterministe -> exécution/réparation sur vraies
    données. Renvoie (workflow, exec_report, nb_fixes). wf={} si la génération échoue.
    `model` : modèle de génération (Flash par défaut, escaladé par la cascade si besoin).
    `avail` : bloc des comptes déjà connectés chez l'utilisateur (adaptation à sa stack).
    `on_wf(wf)` : appelé DÈS que la structure est prête (avant la vérification, la partie
    longue) -> l'aperçu se dessine en temps réel côté client pendant qu'on vérifie."""
    # BLOCS CODE PROUVÉS : pour les formes de nœud Code qui causent 58% des échecs
    # (agrégation, union multi-source, parse IA), on donne au modèle le code correct à
    # réutiliser -> il assemble au lieu d'écrire, la classe dominante recule à la source.
    _blocks = ""
    try:
        from code_blocks import as_prompt_block, relevant_blocks  # noqa: E402
        _blocks = as_prompt_block(relevant_blocks(ask, answers))
    except Exception:  # noqa: BLE001
        _blocks = ""
    prompt = (f"{_BUILD_SYS}\n\n{_KNOW_FULL}\n\n=== EXEMPLES VÉRIFIÉS ===\n{recipes}"
              f"{shape}{avail}{skeleton}{_blocks}\n\n=== PLAN VALIDÉ ===\n{plan}\n\n"
              f"=== DEMANDE + RÉPONSES ===\n{ask}\n{answers}{feedback}\n"
              f"({FREE_TEXT_RULE})\n\n"
              "UNIQUEMENT le JSON du workflow.")
    # MODE ASSEMBLAGE : graphe prouvé déjà rempli -> AUCUNE génération (le canal de
    # mutation est fermé) ; on passe directement aux réparations + vérification.
    if cancelled and cancelled():
        return {}, [], 0
    wf = preassembled
    for _att in (range(0) if preassembled else range(_generation_attempts(model))):
        if cancelled and cancelled():
            return {}, [], 0
        if deadline and time.time() >= deadline:
            break   # aucun appel fournisseur ne démarre après le budget de cet essai
        # cap GÉNÉREUX (le streaming coupe l'inactivité, pas la longueur : un workflow
        # de 30-40 nœuds prend légitimement plusieurs minutes à écrire)
        # BATTEMENT DE CŒUR VISIBLE : un gros workflow s'écrit pendant plusieurs
        # minutes token par token — sans signe de vie, l'utilisateur croit à un
        # blocage (vu en réel : 8 min de silence perçu alors que le flux arrivait).
        _hb = {"last": time.time(), "n": 0}

        def _tick_with_heartbeat(nchars, _hb=_hb):
            if meter:
                meter.live_gen(nchars)
            _hb["n"] = nchars
            if time.time() - _hb["last"] > 50:
                _hb["last"] = time.time()
                log(f"Génération en cours — {nchars} caractères reçus, "
                    "le moteur écrit toujours...")

        raw = _gen_capped(prompt, model,
                          on_usage=(meter.usage("gen", "full_generation")
                                    if meter else None),
                          cap=_generation_model_cap(model, role_policy, deadline),
                          on_tick=_tick_with_heartbeat,
                          on_error=lambda message: log(f"Génération : {message}"),
                          should_cancel=cancelled)
        if cancelled and cancelled():
            return {}, [], 0
        if not raw:
            log("Le moteur n'a rien produit (inactivité ou erreur), on retente.")
        wf = extract_json(raw)
        if (not wf or not wf.get("nodes")) and raw:
            wf = _repair_invalid_workflow_json(raw, log, meter, cancelled)
        if wf and wf.get("nodes"):
            break
        if raw:   # réponse reçue mais inexploitable : DIRE POURQUOI (fini la boîte noire)
            log(f"Réponse reçue ({len(raw)} car.) mais JSON invalide — "
                f"{json_error(raw)[:160]} — nouvelle tentative.")
    if not wf or not wf.get("nodes"):
        return {}, [], 0
    wf, fixes = repair(wf, validate(wf, _catalog()))
    nfill = _autofill_urls(wf, sources or [])
    if nfill:
        log(f"{nfill} adresse(s) de source rétablie(s) depuis la vérification.")
    nbadurl = _clear_malformed_http_origins(wf)
    if nbadurl:
        log(f"{nbadurl} URL(s) sans domaine retirée(s) : le domaine du compte sera demandé, "
            "jamais inventé.")
    if _fix_ofgl_urls(wf):
        log("Appel(s) OFGL corrigé(s) (dataset et syntaxe refine).")
    nyears = _fill_ofgl_years(wf)
    if nyears:
        log(f"{nyears} appel(s) OFGL d'autre(s) année(s) complété(s) (motif cloné).")
    if _carry_context(wf):
        log("Référence(s) de contexte réparée(s) (valeur portée depuis le node source).")
    if _fix_rss_httprequest(wf):
        log("Flux RSS branché(s) correctement (rssFeedRead).")
    _enforce_user_values(wf, ask, answers, log)   # vos valeurs (email, horaire) font loi
    # S1.2 — canal de sortie exigé absent (kos OPT-7 « sortie email/telegram/notion ») :
    # ajout déterministe AVANT le banc -> le nœud est exécuté et prouvé, pas déclaré.
    try:
        from idem_fix import fix_missing_output
        if fix_missing_output(wf, ask, answers):
            log("Canal de sortie exigé par la demande mais absent : nœud d'envoi "
                "ajouté et câblé (il sera exécuté au banc).")
    except Exception:  # noqa: BLE001
        pass
    if _fix_filter_options(wf):
        log("Options des conditions IF/Filtre complétées (requis à l'exécution n8n).")
    if _fix_switch_rules_schema(wf):
        log("Règles Switch converties vers le schéma n8n actuel (activation fiabilisée).")
    if _fix_drive_defaults(wf):
        log("Destination Drive par défaut posée (My Drive, reciblable en 1 clic).")
    if _fix_missing_sibling_credential(wf):
        log("Compte recopié sur le(s) node(s) du même type laissé(s) sans credential.")
    if _fix_flaky_http_retry(wf):
        log("Réessai automatique posé sur les API publiques instables (Overpass...).")
    if _fix_structural_dedup(wf):
        log("Structure réparée : nœuds en double retirés, auto-boucles supprimées, "
            "nœuds orphelins recâblés.")
    if _fix_service_substitution(wf):
        log("Service substitué selon vos comptes : le modèle IA demandé n'a pas de "
            "compte connecté, l'équivalent connecté est utilisé à la place.")
    if _fix_webhook_response_mode(wf):
        log("Webhook configuré pour répondre via les nœuds de réponse (sinon n8n "
            "refuse à l'exécution).")
    if _fix_malformed_idem_search(wf):
        log("Recherche « trouver-ou-créer » corrigée : création de dossier Drive convertie "
            "en vraie recherche du Sheet par nom (plus d'id de dossier utilisé comme Sheet).")
    if _apply_traced_fix(wf, _fix_canonical_field_refs,
                         "dataflow_canonical_field"):
        log("Contrat de données réparé : référence alignée sur l'unique nom de champ "
            "réellement produit en amont.")
    if _apply_traced_fix(wf, _fix_unmerged_code_inputs,
                         "dataflow_unmerged_inputs"):
        log("Flux multi-sources réparé : Merge append explicite ajouté avant "
            "l'agrégation pour ne perdre aucune branche.")
    if _apply_traced_fix(wf, _fix_post_action_context_refs,
                         "dataflow_post_action_context"):
        log("Contexte métier préservé après un envoi : les étapes suivantes lisent "
            "l'entrée de l'action, pas la réponse Gmail/Slack.")
    if _fix_broken_aggregator(wf):
        log("Agrégateur remplacé par le bloc prouvé (fallback vers un nœud inexistant "
            "retiré, compteurs calculés depuis les vrais items).")
    if _fix_input_item_mode(wf):
        log("Mode/méthode Code corrigé ($input.item n'existe pas en mode « tous les "
            "items » -> $input.first()) : le nœud ne plante plus.")
    if _fix_read_masquerade(wf):
        log("Lecture rétablie : le nœud « Lire » créait un Sheet au lieu de le lire — "
            "converti en vraie lecture alimentée par une recherche du Sheet par nom "
            "(la déduplication fonctionne, plus de Sheets qui s'accumulent).")
    if _fix_idempotent_storage(wf):
        log("Idempotence : création de feuille convertie en « trouver-ou-créer » "
            "(la feuille n'est plus recréée à chaque run, la mémoire d'état est préservée).")
    if _fix_merge_recombine(wf):
        log("Merge recombinant corrigé (append au lieu de chooseBranch qui jetait une branche).")
    if _fix_sheets_append(wf):
        log("Écriture Sheets fiabilisée (auto-mapping des colonnes, lecture des en-têtes en direct).")
    if _fix_stale_year(wf):
        log("Année en dur remplacée par l'année courante dynamique (ne périme jamais).")
    _enforce_native_delivery_contracts(wf, ask, answers, log)
    nexpr = _fix_expression_prefix(wf)
    if nexpr:
        log(f"{nexpr} expression(s) préfixée(s) '=' (sinon n8n les traiterait en texte).")
    # STRUCTURE PRÊTE : on la publie AVANT la vérification (la partie longue), l'aperçu se
    # dessine en temps réel côté client, nœud par nœud, pendant qu'on exécute et vérifie.
    if on_wf:
        try:
            on_wf(wf)
        except Exception:  # noqa: BLE001
            pass
    if meter:
        meter.mark("gen")   # structure prête -> la ligne « Génération » se coche côté client
    if cancelled and cancelled():
        return wf, [], len(fixes)
    keyed = [s for s in (sources or []) if s.get("apiKey") and s.get("authStyle")]
    report = _chain_verify_repair(
        wf,
        log,
        keyed=keyed,
        meter=meter,
        deadline=deadline,
        cancelled=cancelled,
    )
    if cancelled and cancelled():
        return wf, report, len(fixes)
    # CONTRÔLE DE CONFIGURATION : les nodes à compte que la sandbox ne peut pas exécuter
    # doivent quand même être ENTIÈREMENT configurés (opération, champs). On REMPLIT
    # nœud par nœud (micro-appels ciblés, patrons exacts) — la régénération complète
    # retombe dans les mêmes trous. Les micro-appels débordent un peu du budget si
    # besoin (grâce) : c'est l'étape la plus rentable, on ne la sacrifie pas.
    gaps = _config_gaps(wf, f"{ask} {answers}")
    if gaps:
        log(f"{len(gaps)} configuration(s) incomplète(s) : remplissage ciblé nœud par nœud...")
        grace = (deadline + 60) if deadline else None
        nfill, code_changed = _fill_config_gaps(
            wf,
            gaps,
            ask,
            plan,
            log,
            meter,
            grace,
            cancelled=cancelled,
            role_policy=role_policy,
        )
        if code_changed:   # le code a changé -> on re-prouve le flux sur données réelles
            report = _chain_verify_repair(
                wf,
                log,
                keyed=keyed,
                meter=meter,
                deadline=grace,
                cancelled=cancelled,
            )
        gaps = _config_gaps(wf, f"{ask} {answers}")
        if on_wf and nfill:
            try:
                on_wf(wf)   # aperçu mis à jour avec les configs remplies
            except Exception:  # noqa: BLE001
                pass
        if gaps:
            log(f"{len(gaps)} étape(s) restent à compléter, signalées honnêtement.")
    return wf, report + gaps, len(fixes)


_CRITIC_SYS = (
    "Tu es le RELECTEUR d'un workflow n8n construit par un autre moteur. Ton seul "
    "travail : trouver les INCOHÉRENCES que l'exécution de test ne peut pas voir "
    "(le test remplace les déclencheurs par un webhook : leur cadence n'est jamais "
    "exercée). Vérifie précisément :\n"
    "1. DÉCLENCHEURS vs LOGIQUE — COMMENCE PAR ÇA : énumère CHAQUE déclencheur, écris "
    "sa configuration EXACTE (triggerAtHour ? hoursInterval ? cronExpression ?) et "
    "confronte-la mot à mot au nom du nœud, à la demande du client et aux fenêtres "
    "temporelles du code aval. Pièges fréquents : « à 9h » configuré en hoursInterval "
    "24 (≠ 9h) ; un filtre « 3 dernières heures » en aval branché sur un déclencheur "
    "quotidien (21h de données jamais vues).\n"
    "2. RÉFÉRENCES : chaque {{ $json.x }} — le nœud AMONT DIRECT porte-t-il vraiment "
    "le champ x (attention aux branches IF/merge qui changent l'entrée) ? Chaque "
    "$('Nom') existe-t-il et a-t-il forcément tourné avant ?\n"
    "3. NOM vs CONFIG : un nœud dont le nom promet X fait-il X (lire ≠ envoyer) ?\n"
    "4. COÛT : un nœud IA qui s'exécute par item en produisant N fois LE MÊME résultat "
    "(prompt indépendant de l'item -> il faut executeOnce + lire via $('Nom').all()). "
    "ATTENTION : si le prompt utilise les champs de l'item (score PAR contact, résumé "
    "PAR article), l'exécution par item est CORRECTE — ne la signale pas.\n"
    "5. SORTIE IA : tout Code qui lit un nœud googleGemini doit lire "
    "content?.parts?.[0]?.text — lire json.content comme une chaîne donne "
    "'[object Object]' et des valeurs par défaut SILENCIEUSES (score 0, texte vide) : "
    "le workflow semble marcher mais livre du creux.\n"
    "Réponds UNIQUEMENT en JSON strict : {\"problemes\":[{\"noeud\":\"...\","
    "\"probleme\":\"...\",\"correction\":\"...\"}]} — liste vide si rien. Ne signale "
    "QUE des problèmes CERTAINS qui casseraient ou fausseraient le fonctionnement, "
    "jamais des préférences de style.")


_CRED_INV_CACHE: dict = {"ts": 0, "types": []}


def _n8n_cred_inventory() -> list:
    """Types de credentials PRÉSENTS dans le n8n de vérification (GET /credentials,
    n8n >= 2.8 ; repli silencieux sinon). C'est le contexte qui manquait au pipeline :
    savoir quels comptes l'utilisateur possède permet de distinguer « compte à
    connecter (légitime) » de « type de compte que l'utilisateur ne pourra JAMAIS
    brancher en 1 clic » (ex : auth générique par en-tête alors qu'un App Token
    HubSpot existe). Cache 10 min."""
    if time.time() - _CRED_INV_CACHE["ts"] < 600:
        return _CRED_INV_CACHE["types"]
    key = os.environ.get("N8N_API_KEY", "")
    if not key:
        return []
    try:
        import ssl as _ssl
        import urllib.request as _ur
        gj = json.load(open(EVAL / "golden_creds.json"))
        req = _ur.Request(gj["n8n_url"].rstrip("/") + "/api/v1/credentials?limit=100",
                          headers={"X-N8N-API-KEY": key})
        with _ur.urlopen(req, timeout=10,
                         context=_verified_tls_context()) as r:
            data = json.loads(r.read() or b"{}")
        types = sorted({c.get("type") for c in (data.get("data") or []) if c.get("type")})
        _CRED_INV_CACHE.update({"ts": time.time(), "types": types})
        return types
    except Exception:  # noqa: BLE001
        return _CRED_INV_CACHE["types"]


_PRECEDENT_CACHE: dict = {}


def _precedent_pack(wf: dict, cap_types: int = 8) -> str:
    """VÉRIFICATION PAR PRÉCÉDENT : pour chaque type de nœud du build, un exemple de
    configuration tiré d'un workflow PROUVÉ (exécuté tout-vert, recettes apprises).
    C'est la méthode qui a trouvé le bug du parseur Gemini (comparer au corpus vérifié) :
    le relecteur reçoit le précédent et signale les écarts qui changent le comportement.
    Les types triviaux (code/if/set/merge...) sont exclus : leur config est propre au cas."""
    _SKIP = ("code", "if", "set", "merge", "noop", "webhook", "scheduletrigger",
             "splitinbatches", "splitout", "filter", "limit", "wait", "manualtrigger")
    if not _PRECEDENT_CACHE:
        try:
            for line in open(EVAL / "recipes_learned.jsonl"):
                if not line.strip():
                    continue
                rec = json.loads(line)
                for nd in (rec.get("skeleton") or {}).get("nodes") or []:
                    t = nd.get("type") or ""
                    prm = nd.get("params") or nd.get("parameters") or {}
                    if t and prm and t not in _PRECEDENT_CACHE:
                        _PRECEDENT_CACHE[t] = json.dumps(prm, ensure_ascii=False)[:450]
        except Exception:  # noqa: BLE001
            return ""
    parts = []
    seen = set()
    for n in wf.get("nodes") or []:
        t = n.get("type") or ""
        short = t.split(".")[-1].lower()
        if t in seen or any(short == s for s in _SKIP):
            continue
        seen.add(t)
        if t in _PRECEDENT_CACHE:
            parts.append(f"- {t} (config PROUVÉE en exécution réelle) : "
                         f"{_PRECEDENT_CACHE[t]}")
        if len(parts) >= cap_types:
            break
    if not parts:
        return ""
    return ("\n\n=== PRÉCÉDENTS PROUVÉS (mêmes types de nœuds, extraits de builds "
            "exécutés tout-vert) ===\n" + "\n".join(parts)
            + "\nCompare chaque nœud du workflow au précédent de son type : si sa "
            "configuration s'en écarte d'une façon qui CHANGE LE COMPORTEMENT (autre "
            "operation, champ clé absent ou vide, autre chemin de lecture de la "
            "réponse), signale-le. Les différences de valeurs métier (titres, emails, "
            "URLs) sont normales, ne les signale pas.")


def _coherence_review(wf: dict, ask: str, log, meter=None, model: str = FLASH) -> list:
    """RELECTURE DE COHÉRENCE : le même modèle, réinvoqué en RELECTEUR (pas en
    générateur) sur le workflow FINI. Attrape ce que ni le linter (motifs connus) ni
    l'exécution (déclencheurs webhookifiés, une seule trajectoire) ne peuvent voir :
    cadence des déclencheurs vs logique, champs perdus à travers les branches, nœud
    IA exécuté N fois pour rien. Critiquer un artefact fini est une tâche bien plus
    facile que ne pas se tromper en l'écrivant — même cerveau, autre métier."""
    try:
        inv = _n8n_cred_inventory()
        inv_block = ""
        if inv:
            inv_block = ("\n\n=== COMPTES DISPONIBLES DANS LE n8n DE L'UTILISATEUR ===\n"
                         + ", ".join(inv)
                         + "\nSi un nœud exige un type de compte ABSENT de cette liste "
                         "alors qu'un type ÉQUIVALENT y figure pour le même service "
                         "(ex : hubspotOAuth2Api demandé mais hubspotAppToken présent ; "
                         "auth générique httpHeaderAuth vers api.hubapi.com alors qu'un "
                         "compte HubSpot dédié existe), SIGNALE-le : l'utilisateur ne "
                         "pourra jamais le connecter en 1 clic. Les comptes absents "
                         "SANS équivalent sont légitimes (à créer au déploiement).")
        prompt = (_CRITIC_SYS + "\n\nDEMANDE DU CLIENT :\n" + (ask or "")[:1500]
                  + _precedent_pack(wf) + inv_block
                  + "\n\nWORKFLOW :\n" + json.dumps(wf, ensure_ascii=False)[:60000]
                  + "\n\nUNIQUEMENT le JSON.")
        raw = _gen_capped(prompt, model,
                          on_usage=(meter.usage("fix", "critic")
                                    if meter else None), cap=120)
        d = extract_json(raw) or {}
        probs = d.get("problemes") or []
        return [p for p in probs if p.get("noeud") and p.get("probleme")][:8]
    except Exception:  # noqa: BLE001
        return []


_LIVE_LOCK = threading.Lock()   # le petit VPS n8n encaisse UNE exécution réelle à la fois


def _live_gate(wf: dict, log) -> dict:
    """BARRIÈRE DE LIVRAISON : exécute le workflow POUR DE VRAI (n8n doré, comptes de
    test, données semées) AVANT de livrer. C'est le seul filet qui attrape ce que la
    vérification build ne voit pas (mesuré : des builds « 0 erreur » échouent en réel).
    Renvoie toujours un rapport structuré. Une indisponibilité du banc est un
    incident bloquant, jamais une permission de livrer sur la seule vérification
    de build."""
    if not os.environ.get("N8N_API_KEY"):
        msg = ("N8N_API_KEY absente côté serveur : banc n8n indisponible, "
               "livraison interdite")
        log("🚨 INCIDENT QUALITÉ : " + msg + ".")
        return {"ran": False, "bench_incident": True, "msg": msg, "nodes": []}
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from live_verify import live_verify as _lv
        log("Barrière de livraison : exécution RÉELLE du workflow (comptes de test)...")
        with _LIVE_LOCK:
            result = _lv(wf)
        if not isinstance(result, dict):
            raise RuntimeError("le banc n8n n'a renvoyé aucun rapport")
        return result
    except Exception as e:  # noqa: BLE001
        msg = f"exécution n8n impossible : {str(e)[:120]}"
        log("🚨 INCIDENT QUALITÉ : " + msg + ". Livraison interdite.")
        return {"ran": False, "bench_incident": True, "msg": msg, "nodes": []}


def _adversarial_gate(wf: dict, log, happy: dict | None = None) -> dict | None:
    """BRANCHES FORCÉES : second run réel avec données INVALIDES (champs vides) pour
    exercer les branches rejet / cas-limite que le run heureux ne voit jamais. Classe
    p17 mesurée : un build « tout-vert » portait un crash dormant dans un fallback
    jamais exécuté. Renvoie le rapport (errors + couverture) ou None si indisponible."""
    if not os.environ.get("N8N_API_KEY"):
        return None
    try:
        import sys as _s
        _s.path.insert(0, str(EVAL))
        from live_verify import live_verify_adversarial as _lva
        with _LIVE_LOCK:
            return _lva(wf, happy)
    except Exception as e:  # noqa: BLE001
        log(f"Branches forcées indisponibles ({str(e)[:60]}) : couverture du run "
            "heureux seule.")
        return None


def _storage_create_nodes(wf: dict) -> list:
    """Noms des nœuds qui CRÉENT une ressource de stockage (classeur Sheets, dossier
    Drive) — ceux dont l'idempotence doit être prouvée sur deux exécutions."""
    out = []
    for n in wf.get("nodes") or []:
        t = (n.get("type") or "").lower()
        p = n.get("parameters") or {}
        if t.endswith(".googlesheets") and str(p.get("resource")) == "spreadsheet":
            out.append(n.get("name"))
        if (t.endswith(".googledrive") and str(p.get("resource")) == "folder"
                and str(p.get("operation") or "create") == "create"):
            out.append(n.get("name"))
    return out


def _needs_idem_proof(wf: dict) -> bool:
    """Deux exécutions nécessaires : déclencheur récurrent + création de stockage."""
    types = [(n.get("type") or "").lower() for n in wf.get("nodes") or []]
    _ONESHOT = (".manualtrigger", ".errortrigger", ".executeworkflowtrigger", ".formtrigger")
    recurring = any(t.endswith("trigger") and not any(t.endswith(x) for x in _ONESHOT)
                    or t.endswith(".cron") for t in types)
    return recurring and bool(_storage_create_nodes(wf))


def _new_job_id(prefix: str = "job") -> str:
    """Return a process-independent id suitable for durable learning traces."""
    return f"{prefix}-{uuid.uuid4().hex}"


_JOB_CREDIT_DEFAULTS = {
    "build": 4_000,
    "modify": 2_500,
    "repair": 1_500,
    "request": 750,
}
_JOB_CREDIT_MINIMUMS = {"build": 100, "modify": 100, "repair": 50, "request": 20}


def _job_credit_cap(kind: str) -> int:
    """Return the trusted server-side reservation cap for a job class."""
    if kind not in _JOB_CREDIT_DEFAULTS:
        raise BillingError("Type de travail facturable inconnu.")
    key = f"FLUXO_{kind.upper()}_CREDIT_CAP"
    raw = str(os.environ.get(key) or _JOB_CREDIT_DEFAULTS[kind]).strip()
    try:
        cap = int(raw)
    except ValueError as exc:
        raise BillingError(f"{key} doit être un entier.") from exc
    minimum = _JOB_CREDIT_MINIMUMS[kind]
    if cap < minimum:
        raise BillingError(f"{key} doit valoir au moins {minimum}.")
    return cap


def _reserve_job_budget(job: str, workspace_id: str, kind: str) -> dict:
    """Atomically reserve the smaller of a job cap and the available balance."""
    budget, status = reserve_available_credits(
        workspace_id,
        job,
        _job_credit_cap(kind),
        minimum=_JOB_CREDIT_MINIMUMS[kind],
    )
    return {
        "credit_reservation_id": job,
        "credit_budget": budget,
        "billing_status": status,
    }


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    """Return a deployment-controlled integer within a safe closed interval."""
    try:
        value = int(str(os.environ.get(name) or default).strip())
    except ValueError:
        value = default
    return max(minimum, min(maximum, value))


def _run_metered_llm_request(workspace_id: str, route: str, operation):
    """Run one synchronous LLM route behind an atomic credit reservation.

    The HTTP response shape remains owned by ``operation``.  Billing is entirely
    server-side: every nested ``_gen_capped`` call in this request inherits the
    measured meter, deadline, provider-attempt limit and total call limit.
    """
    reservation = _new_job_id("request")
    billing = _reserve_job_budget(reservation, workspace_id, "request")
    state = {
        "workspace_id": workspace_id,
        "credit_reservation_id": reservation,
        "credit_budget": billing["credit_budget"],
        "billing_status": billing["billing_status"],
        "log": "",
        "costs": None,
    }
    meter = BuildMeter(state, base_credits=0)
    deadline = time.time() + _bounded_env_int(
        "FLUXO_SYNC_LLM_DEADLINE_SECONDS", 95, 5, 180
    )
    context = {
        "state": state,
        "meter": meter,
        "phase": "gen",
        "role": f"http:{str(route)[:80]}",
        "deadline": deadline,
        "max_calls": _bounded_env_int("FLUXO_SYNC_LLM_MAX_CALLS", 6, 1, 12),
        "max_attempts": _bounded_env_int(
            "FLUXO_SYNC_LLM_PROVIDER_ATTEMPTS", 1, 1, 2
        ),
        "calls": 0,
    }
    previous = getattr(_LLM_CALL_CONTEXT, "value", None)
    had_previous = hasattr(_LLM_CALL_CONTEXT, "value")
    _LLM_CALL_CONTEXT.value = context
    try:
        return operation(), state
    finally:
        meter.mark("gen")
        if had_previous:
            _LLM_CALL_CONTEXT.value = previous
        else:
            try:
                del _LLM_CALL_CONTEXT.value
            except AttributeError:
                pass
        _settle_job_credits(state)


def _job_credit_usage(state: dict) -> int:
    """Return the measured integer credits consumed by a completed job."""
    costs = state.get("costs") or {}
    if costs.get("total") is not None:
        values = [costs.get("total")]
    else:
        values = [costs.get(key) for key in ("plan", "gen", "verif", "fix")]
    total = 0.0
    for value in values:
        if isinstance(value, bool):
            continue
        try:
            total += max(0.0, float(value or 0))
        except (TypeError, ValueError):
            continue
    return int(round(total))


def _settle_job_credits(state: dict) -> None:
    """Settle a reserved job once without leaking its workspace identifier."""
    reservation = str(state.get("credit_reservation_id") or "")
    workspace = str(state.get("workspace_id") or "")
    budget = int(state.get("credit_budget") or 0)
    if not reservation or not workspace or budget <= 0:
        return
    measured = _job_credit_usage(state)
    charged = min(measured, budget)
    try:
        status = settle_credits(workspace, reservation, charged)
    except BillingError:
        # Do not expose database/configuration internals to the browser.  A stale
        # reservation is reclaimed by the ledger TTL if settlement itself fails.
        state["billing_incident"] = True
        return
    state["credit_usage"] = charged
    state["billing_status"] = status
    if measured > budget:
        # The server stopped at the first safe boundary and absorbs the last-call
        # overrun instead of overdrawing another customer's reserved balance.
        state["credit_overrun"] = measured - budget


def _release_job_credits(state: dict) -> None:
    """Refund a reservation when its worker could not be started."""
    reservation = str(state.get("credit_reservation_id") or "")
    workspace = str(state.get("workspace_id") or "")
    if not reservation or not workspace:
        return
    try:
        state["billing_status"] = release_credits(workspace, reservation)
    except BillingError:
        state["billing_incident"] = True


def _start_job_thread(job: str, target, args: tuple) -> None:
    """Start a worker, refunding its budget if thread creation fails."""
    try:
        threading.Thread(target=target, args=args, daemon=True).start()
    except Exception:
        state = JOBS.get(job) or {}
        _release_job_credits(state)
        JOBS.pop(job, None)
        raise


def _begin_job_trace(job: str, kind: str, **metadata) -> None:
    """Attach privacy-safe repair evidence in this worker to one customer job."""
    try:
        from pair_log import begin_build  # noqa: E402
        # Server jobs may contain customer prompts, URLs, IDs and credentials.
        # Pair logging keeps only structural before/after signatures for them.
        begin_build(job, kind, privacy_mode="structural", **metadata)
    except Exception:  # noqa: BLE001
        pass


def _finish_job_trace(job: str, state: dict, kind: str) -> None:
    """Persist the final verdict once so repair effectiveness becomes measurable."""
    try:
        from pair_log import record_outcome  # noqa: E402
        metrics = state.get("delivery_metrics") or {}
        hard = [row for row in state.get("exec") or []
                if row.get("status") in _BAD]
        red_nodes = int(metrics.get("red_nodes") or len(hard))
        inferred_ready = kind != "build" and not state.get("error") and not hard \
            and bool((state.get("workflow") or {}).get("nodes"))
        if state.get("deliverable") is True or inferred_ready:
            outcome = "ready"
        elif state.get("error") == "annulé par l'utilisateur":
            outcome = "cancelled"
        elif (state.get("workflow") or {}).get("nodes"):
            outcome = "draft"
        else:
            outcome = "failed"
        record_outcome(
            job,
            outcome,
            deliverable=state.get("deliverable") is True or inferred_ready,
            red_nodes=red_nodes,
            model=state.get("escalated") or (state.get("costs") or {}).get("model"),
            policy=state.get("policy"),
            error=state.get("error"),
        )
    except Exception:  # noqa: BLE001
        pass
    _settle_job_credits(state)


def _observe_build_lifecycle(job: str, state: dict, issues: list[dict]) -> dict:
    """Feed the final n8n verdict into the provider-neutral lifecycle loop.

    n8n nodes may write, so failures are conservatively labelled ``write``.
    Consequently an external outage is recorded and deferred, never replayed
    automatically by this path.
    """
    try:
        from execution_router import ExecutionStatus  # noqa: E402
        from lifecycle import ExecutionObservation, LifecycleMonitor  # noqa: E402
        from repair_router import classify_issue, history_class_stats  # noqa: E402

        workspace_id = str(state.get("workspace_id") or "system-bench")[:200]
        automation_id = str(state.get("automation_id") or job)[:200]
        monitor = LifecycleMonitor()
        rows = list(issues or [])
        if not rows and state.get("bench_incident"):
            rows = [{
                "node": "workflow",
                "status": "error",
                "msg": str(state.get("bench_incident"))[:200],
            }]
        if not rows and state.get("deliverable") is True:
            rows = [{"node": "workflow", "status": "ok", "msg": ""}]

        counts: dict[str, int] = {}
        stats = history_class_stats()
        for index, issue in enumerate(rows):
            succeeded = str(issue.get("status") or "").lower() == "ok" \
                and state.get("deliverable") is True
            repair_class = None if succeeded else _route_build_issue(issue)
            decision = monitor.observe(
                ExecutionObservation(
                    workspace_id=workspace_id,
                    automation_id=automation_id,
                    build_id=job,
                    step_id=str(issue.get("node") or f"workflow-{index}")[:200],
                    provider="n8n",
                    status=(ExecutionStatus.SUCCEEDED if succeeded
                            else ExecutionStatus.FAILED),
                    effect="write",
                    error_category=(None if succeeded else classify_issue(issue)),
                    repair_class=repair_class,
                ),
                issue=issue,
                class_stats=stats,
            )
            key = f"{decision.owner.value}:{decision.action.value}"
            counts[key] = counts.get(key, 0) + 1
        return {"ok": True, "events": len(rows), "decisions": counts}
    except Exception:  # noqa: BLE001 - incident is surfaced without leaking details
        return {"ok": False, "events": 0, "incident": "monitoring_unavailable"}


def _idem_violations(wf: dict, lvr2: dict | None) -> list:
    """Verdict de la SECONDE exécution : (a) toute erreur réelle ; (b) tout nœud de
    création de stockage qui a TOURNÉ au run 2 (la ressource existait déjà : il aurait
    dû être sauté par le motif trouver-ou-créer) -> la mémoire d'état ne tient pas,
    doublons garantis en production."""
    if not lvr2 or not lvr2.get("ran"):
        return []          # preuve indisponible : on ne bloque pas, on l'a dit au log
    by = {nd.get("node"): nd for nd in lvr2.get("nodes") or []}
    out = [nd for nd in lvr2.get("nodes") or [] if nd.get("status") == "error"]
    for cname in _storage_create_nodes(wf):
        nd = by.get(cname)
        if nd and nd.get("status") == "ok":
            out.append({"node": cname, "status": "error",
                        "msg": "NON IDEMPOTENT : a recréé la ressource à la 2e "
                               "exécution (la recherche trouver-ou-créer n'a pas "
                               "trouvé l'existante) -> doublons chaque jour"})
    return out


_CLIENT_BUILD_TELEMETRY_LOCK = threading.Lock()


def record_client_build_structure(wf: dict, deliverable: bool,
                                  issues: list[dict] | None = None,
                                  data_dir: pathlib.Path | None = None) -> dict:
    """Persist privacy-safe structural telemetry for one customer build.

    Customer prompts, node names, parameters, URLs, IDs, expressions, complete
    workflows and error messages are intentionally excluded.  This aggregate is
    sufficient to measure which node families and error classes recur without
    turning one customer's automation into another customer's training example.
    Automatic promotion into global recipes/skeletons remains disabled in the
    customer build path; curated evaluation tools own that separate trust boundary.
    """
    type_counts: dict[str, int] = {}
    for node in wf.get("nodes") or []:
        node_type = str(node.get("type") or "unknown")
        # Only catalogue-owned identifiers are safe telemetry. A permissive regex
        # is insufficient here: a customer value such as an email address can be
        # syntactically valid and must never become cross-workspace telemetry.
        if node_type not in _SCHEMAS:
            node_type = "unknown"
        else:
            node_type = node_type.lower()
        type_counts[node_type] = type_counts.get(node_type, 0) + 1

    issue_counts: dict[str, int] = {}
    for issue in issues or []:
        issue_class = str(issue.get("cls") or issue.get("status") or "unknown").lower()
        if not re.fullmatch(r"[a-z0-9_-]{1,64}", issue_class):
            issue_class = "unknown"
        issue_counts[issue_class] = issue_counts.get(issue_class, 0) + 1

    edges = 0
    for connection in (wf.get("connections") or {}).values():
        for branch in (connection.get("main") or []) if isinstance(connection, dict) else []:
            edges += len(branch or [])

    event = {
        "v": 1,
        "ts": int(time.time()),
        "deliverable": bool(deliverable),
        "node_count": sum(type_counts.values()),
        "edge_count": edges,
        "node_types": dict(sorted(type_counts.items())),
        "issue_classes": dict(sorted(issue_counts.items())),
    }
    path = (data_dir or DATA) / "client_build_telemetry.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(event, ensure_ascii=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )
    with _CLIENT_BUILD_TELEMETRY_LOCK:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:  # pragma: no cover - defensive OS boundary
                    raise OSError("client telemetry write failed")
                view = view[written:]
        finally:
            os.close(descriptor)
    return event


def run_build(job: str, ask: str, answers: str, plan: str, sources: list | None = None,
              client_n8n: dict | None = None, policy: str = "current") -> None:
    """Build FIABLE : boucle fermée générer -> exécuter sur vraies données -> si un échec
    n'est PAS une clé manquante, régénérer en ciblant l'erreur, jusqu'au TOUT-VERT. On ne
    livre que quand chaque étape produit vraiment des données, ou que le seul blocage
    restant est un compte/clé à connecter (le seul échec acceptable). On garde le meilleur
    essai. Rigueur > rapidité (l'utilisateur préfère une boucle un peu plus longue mais sûre)."""
    j = JOBS[job]
    _synthetic_benchmark = j.get("benchmark_mode") == "synthetic"
    _begin_job_trace(job, "build", policy=policy)
    _client_proof = None
    def log(m): j["log"] += m + "\n"
    try:
        # MODE GÉRÉ FLUXO : le client ne donne ni URL ni clé n8n.  Si son compte
        # Google vient d'être autorisé dans Fluxo, on crée d'abord les credentials
        # natifs n8n, puis toute la chaîne existante (réconciliation + test à blanc)
        # les emploie comme des comptes n8n ordinaires.
        if client_n8n is None:
            _managed = managed_n8n_config()
            if _managed:
                client_n8n = _managed
                j["managed_n8n"] = True
                _workspace_id = str(j.get("workspace_id") or "")
                if _workspace_id and google_workspace_connected(_workspace_id):
                    _sync = sync_google_workspace_to_managed_n8n(_workspace_id, _managed)
                    j["managed_google_sync"] = {key: value for key, value in _sync.items()
                                                 if key != "credentials"}
                    if _sync.get("ok"):
                        log("Compte Google de cet espace Fluxo intégré aux credentials natifs n8n.")
                    else:
                        log("Connexion Google Fluxo non intégrée à n8n : "
                            + str(_sync.get("reason") or "incident") + ".")
                client_n8n["workspace_id"] = _workspace_id
        # Créé avant tout appel modèle : le cahier des charges fait partie du coût du
        # build, pas d'un pré-traitement invisible au compteur de campagne.
        meter = BuildMeter(j)
        # VOIE MANAGÉE : le modèle ne choisit que des opérations métier portables.
        # Le serveur injecte ensuite versions, effets et comptes du workspace, exécute
        # les lectures réelles et capture les écritures. Si une seule étape sort du
        # catalogue fermé, on revient au moteur n8n historique sans exécution partielle.
        _managed_provider = "composio" if "composio" in _managed_runtime_providers() else (
            "oomol" if "oomol" in _managed_runtime_providers() else ""
        )
        # The accepted plan contains resolved resources and the clarified business
        # contract.  Building from the earlier request alone made the rich plan a
        # display-only artifact and could select an undersized recipe.
        _managed_request_text = f"{ask}\n{answers}\nPLAN VALIDÉ :\n{plan}".strip()
        _managed_planner_ask = f"{ask}\nPLAN VALIDÉ :\n{plan}".strip()
        j["managed_stage"] = "capability_discovery"
        _candidate_status = _action_candidate_catalog_status()
        j["candidate_catalog_ready"] = _candidate_status["ready"]
        j["capability_diagnostic_code"] = _candidate_status["diagnostic_code"]
        _managed_apps, _managed_unsupported = _managed_request_apps(_managed_request_text)
        j["required_apps"] = sorted(_managed_apps)
        j["certified_operations"] = []
        j["candidate_actions"] = []
        j["missing_capabilities"] = []
        j["missing_connections"] = []
        # Benchmark telemetry is deliberately structural: it records how many
        # bounded planning passes were evaluated and whether a fallback supplied
        # the accepted graph, without retaining prompts or provider responses.
        j["planning_attempts"] = 0
        j["repair_count"] = 0
        j["managed_plan_fallback"] = None
        j["managed_plan_path"] = None
        try:
            _managed_candidates = _action_candidate_catalog().shortlist(ask, answers)
        except CandidateCatalogError:
            _managed_candidates = ()
        j["candidate_actions"] = [row.key for row in _managed_candidates]
        _managed_runtimes = _certified_polyglot_runtimes()
        _pure_compute_request = detects_pure_compute_request(
            ask, answers, external_apps_present=bool(_managed_apps),
        )
        if (_managed_provider and (_managed_apps or _managed_candidates
                                   or (_managed_runtimes and _pure_compute_request))
                and not _managed_unsupported
                and _managed_action_catalog().contracts(_managed_provider)):
            try:
                j["managed_stage"] = "capability_selection"
                _capabilities, _auto_certification = (
                    _select_and_certify_managed_capabilities(
                        str(j.get("workspace_id") or ""), _managed_request_text,
                        _managed_planner_ask, answers, _managed_provider,
                        _managed_candidates,
                        _managed_runtimes, _pure_compute_request,
                        on_usage=meter.usage("gen", "managed_capability_selection"),
                    )
                )
                j["certified_operations"] = list(
                    _capabilities["certified_operations"]
                )
                j["candidate_actions"] = [
                    row.key for row in _capabilities["candidate_actions"]
                ]
                j["missing_capabilities"] = list(
                    _capabilities["missing_capabilities"]
                )
                _connection_apps = set(_managed_apps)
                for _operation in _capabilities["certified_operations"]:
                    _connection_apps.add(
                        _managed_action_catalog().require_operation(
                            _managed_provider, _operation,
                        ).app
                    )
                for _candidate in _capabilities["candidate_actions"]:
                    _connection_apps.add(_canonical_managed_app(_candidate.app))
                if _connection_apps:
                    try:
                        _connections = _managed_connection_snapshot(
                            str(j.get("workspace_id") or ""),
                            _managed_provider, _connection_apps,
                        )
                        j["missing_connections"] = [
                            row["app"] for row in _connections
                            if row.get("connected") is not True
                        ]
                    except Exception:  # noqa: BLE001 - account metadata stays private
                        j["missing_connections"] = []
                if _auto_certification["certified"]:
                    log(
                        f"{_auto_certification['certified']} contrat(s) exact(s) "
                        "certifié(s) globalement ; reprise du même build."
                    )
                if j["missing_connections"] and not _synthetic_benchmark:
                    # Capability certification is global; account ownership is
                    # tenant-specific. Surface OAuth first, never an internal
                    # certification queue which the customer cannot resolve.
                    j["runtime_kind"] = "managed"
                    j["deliverable"] = False
                    j["draft_available"] = False
                    j["requires_user_input"] = True
                    j["quality_status"] = "client_resource_required"
                    j["capability_diagnostic_code"] = "client_resource_required"
                    j["managed_stage"] = "connection_required"
                    j["guide"] = (
                        "Connectez les applications indiquées, puis relancez le "
                        "même build. La préparation globale des contrats reste "
                        "interne à Fluxo et n'effectue aucune écriture métier."
                    )
                    log("Connexions propres au workspace requises ; aucune action envoyée.")
                    meter.mark("gen"); meter.mark("verif"); meter.mark("fix")
                    j["done"] = True
                    _finish_job_trace(job, j, "build")
                    return
                if _capabilities["candidate_actions"]:
                    _queued = _auto_certification["pending"] or (
                        _action_certification_store().enqueue(
                            str(j.get("workspace_id") or ""),
                            _capabilities["candidate_actions"],
                        )
                    )
                    j["runtime_kind"] = "managed"
                    j["deliverable"] = False
                    j["draft_available"] = False
                    j["quality_status"] = capability_review_status(_capabilities)
                    j["capability_diagnostic_code"] = j["quality_status"]
                    j["certification_actions"] = _queued
                    j["guide"] = (
                        "Fluxo a certifié automatiquement les lectures sans valeur "
                        "client. Les actions restantes demandent une valeur propre au "
                        "client ou une revue d'écriture ; aucune écriture n'a été envoyée."
                    )
                    log("Certification automatique bornée : une action reste en attente sans effet partiel.")
                    meter.mark("gen"); meter.mark("verif"); meter.mark("fix")
                    j["done"] = True
                    _finish_job_trace(job, j, "build")
                    return
                if _capabilities["covered"] is not True:
                    raise ManagedPlannerError("capacité managée absente")
                j["managed_stage"] = "logical_planning"
                _known_operations = _capabilities["certified_operations"]
                _managed_prepared = None
                _managed_payload = None
                _managed_plan_issues: list[str] = []
                if common_vertical_missing_values(_managed_request_text):
                    raise ManagedPlannerError("valeur client explicite requise")
                if _known_operations:
                    for _operation in _known_operations:
                        _managed_action_catalog().require_operation(
                            _managed_provider, _operation,
                        )
                _managed_prompt = planner_prompt(
                    _managed_planner_ask, answers, _managed_action_catalog(),
                    _managed_provider,
                    polyglot_runtimes=_managed_runtimes,
                    validated_operations=_known_operations,
                    validated_internal_capabilities=_capabilities[
                        "internal_capabilities"
                    ],
                )
                if detects_called_contacts_vertical(_managed_request_text):
                    _managed_prompt += "\n\n" + called_contacts_planner_instruction()
                elif detects_email_journal_vertical(_managed_request_text):
                    _managed_prompt += "\n\n" + email_journal_planner_instruction()
                _deterministic_benchmark = (
                    _deterministic_synthetic_webhook_lead_plan(
                        _managed_provider, _known_operations, job,
                        request_text=_managed_request_text,
                    )
                    if _synthetic_benchmark else None
                )
                _deterministic_read = _deterministic_certified_read_plan(
                    _managed_provider, _known_operations, job,
                    # The validated natural-language plan often uses the generic
                    # word "créer" to describe construction itself.  Eligibility
                    # must be judged from the customer's original requested
                    # effect, not from that explanatory prose.
                    request_text=ask,
                )
                if _deterministic_benchmark is not None:
                    j["planning_attempts"] = 1
                    j["managed_plan_path"] = "deterministic_synthetic_webhook"
                    _managed_payload, _managed_prepared = _deterministic_benchmark
                elif _complete_common_vertical_operations(
                    _managed_request_text, _managed_provider,
                ):
                    j["planning_attempts"] = 1
                    j["managed_plan_path"] = "certified_common_vertical"
                    _managed_payload = {"applicable": True}
                    _managed_prepared = _prepare_managed_plan(
                        _managed_provider, _managed_payload, job,
                        request_text=_managed_request_text,
                    )
                elif _deterministic_read is not None:
                    j["planning_attempts"] = 1
                    j["managed_plan_path"] = "deterministic_certified_read"
                    _managed_payload, _managed_prepared = _deterministic_read
                else:
                    for _attempted_payload, _attempted_plan, _plan_issue in _managed_planning_attempts(
                        _managed_prompt, _managed_request_text, answers,
                        _managed_provider, job, cap=120,
                        validated_operations=_known_operations,
                        validated_internal_capabilities=_capabilities[
                            "internal_capabilities"
                        ],
                        workspace_id=str(j.get("workspace_id") or ""),
                        on_usage=meter.usage("gen", "managed_logical_plan"),
                    ):
                        j["planning_attempts"] += 1
                        if j["planning_attempts"] > 1:
                            j["repair_count"] += 1
                        j["managed_plan_path"] = "model_hierarchical_or_strict"
                        if _attempted_payload.get("applicable") is not True:
                            continue
                        if _attempted_plan is None:
                            if _plan_issue:
                                _managed_plan_issues.append(_plan_issue)
                            continue
                        _managed_payload, _managed_prepared = (
                            _attempted_payload, _attempted_plan,
                        )
                        break
                    if _managed_prepared is None and _synthetic_benchmark:
                        _fallback = _deterministic_synthetic_capability_plan(
                            _managed_provider, _known_operations, job,
                            request_text=_managed_request_text,
                        )
                        if _fallback is not None:
                            j["planning_attempts"] += 1
                            j["repair_count"] += 1
                            _managed_payload, _managed_prepared = _fallback
                            j["managed_plan_fallback"] = "synthetic_contract_graph"
                            j["managed_plan_path"] = "synthetic_contract_fallback"
                if _managed_plan_issues:
                    j["managed_plan_issues"] = list(_managed_plan_issues)
                if isinstance(_managed_payload, dict) and _managed_prepared is not None:
                    j["managed_stage"] = "compile_and_sandbox"
                    _managed_result = _compile_and_sandbox_managed_plan(
                        str(j.get("workspace_id") or ""), _managed_provider,
                        _managed_payload, job, required_apps=_managed_apps,
                        request_text=_managed_request_text,
                        prepared=_managed_prepared,
                        persist=not _synthetic_benchmark,
                        synthetic_benchmark=_synthetic_benchmark,
                    )
                else:
                    _managed_result = None
                if _managed_result is not None:
                    j["managed_stage"] = (
                        "synthetic_ready" if _synthetic_benchmark else "ready"
                    )
                    automation = _managed_result["automation"]
                    operations = list(_managed_result["operations"])
                    j["runtime_kind"] = "managed"
                    j["managed_automation"] = automation
                    j["managed_graph_id"] = str(automation.get("id") or "")
                    j["managed_execution"] = _managed_result["sandbox"]
                    if _managed_result.get("mini_software"):
                        j["mini_software"] = _managed_result["mini_software"]
                    j["runtime_plan"] = {
                        "version": "managed-v1", "mode": "sandbox",
                        "executable": True, "selected": _managed_provider,
                        "operations": operations,
                    }
                    j["workflow"] = _managed_preview_workflow(
                        str(automation.get("name") or "Automatisation Fluxo"), operations,
                    )
                    j["modules"] = [{
                        "name": operation,
                        "runtime": ("isolated_code" if operation == "compute.transform"
                                    else _managed_provider),
                    } for operation in operations]
                    j["exec"] = _managed_result["sandbox"].get("steps") or []
                    j["benchmark_sandbox_complete"] = _synthetic_benchmark
                    if _synthetic_benchmark:
                        j["deliverable"] = False
                        j["draft_available"] = True
                        j["requires_user_input"] = bool(j["missing_connections"])
                        j["quality_status"] = (
                            "client_resource_required"
                            if j["missing_connections"] else "ready"
                        )
                        j["capability_diagnostic_code"] = "synthetic_benchmark_complete"
                        j["guide"] = (
                            "Le graphe et son dataflow ont réussi le benchmark local sans "
                            "appel fournisseur. Connectez les comptes indiqués pour le test "
                            "officiel ou réel et l’activation."
                        )
                        log("Benchmark synthétique réussi : aucun compte ni fournisseur contacté.")
                        log("Graphe compilé et dataflow parcouru ; activation réelle toujours bloquée.")
                    else:
                        j["deliverable"] = True
                        j["draft_available"] = False
                        j["quality_status"] = "ready"
                        j["capability_diagnostic_code"] = "covered"
                        j["guide"] = ("Les lectures ont été exécutées sur les comptes de cet "
                                      "espace ; les écritures ont été capturées en sandbox. "
                                      "L’activation utilisera le worker chiffré Fluxo.")
                        log("Voie managée sélectionnée : comptes isolés injectés côté serveur.")
                        log("Test à blanc réussi : lectures réelles, écritures capturées sans envoi.")
                        log("Prêt à activer dans Fluxo sans ouvrir n8n.")
                    meter.verif_nodes(len(operations))
                    meter.mark("gen"); meter.mark("verif"); meter.mark("fix")
                    j["done"] = True
                    _finish_job_trace(job, j, "build")
                    return
                if detects_called_contacts_vertical(_managed_request_text):
                    log("Verticale certifiée incomplète : activation bloquée sans fallback opaque.")
                    j["runtime_kind"] = "managed"
                    j["deliverable"] = False
                    j["draft_available"] = False
                    j["quality_status"] = "client_resource_required"
                    j["capability_diagnostic_code"] = "client_resource_required"
                    j["guide"] = (
                        "Fluxo a besoin du filtre HubSpot interne, du spreadsheetId, "
                        "du nom d’onglet et du destinataire exacts avant de tester."
                    )
                    meter.mark("gen"); meter.mark("verif"); meter.mark("fix")
                    j["done"] = True
                    _finish_job_trace(job, j, "build")
                    return
                if _legacy_n8n_fallback_enabled():
                    log("Catalogue managé insuffisant : moteur n8n historique explicitement autorisé.")
            except Exception as exc:  # noqa: BLE001 - never expose provider/customer payloads
                j["managed_failure_category"] = _safe_managed_failure_category(exc)
                if isinstance(exc, (ManagedPlannerError, ManagedCatalogError, ValueError)):
                    _safe_issue = _safe_managed_plan_issue(exc)
                    j["managed_plan_issues"] = list(dict.fromkeys([
                        *(j.get("managed_plan_issues") or []), _safe_issue,
                    ]))
                if not j.get("capability_diagnostic_code"):
                    j["capability_diagnostic_code"] = (
                        "capability_gap" if j.get("missing_capabilities")
                        else j["managed_failure_category"]
                    )
                if detects_called_contacts_vertical(_managed_request_text):
                    log("Verticale certifiée non prouvée : aucune activation ni fallback opaque.")
                    j["runtime_kind"] = "managed"
                    j["deliverable"] = False
                    j["draft_available"] = False
                    j["quality_status"] = "managed_validation_failed"
                    j["capability_diagnostic_code"] = "managed_validation_failed"
                    j["guide"] = (
                        "La lecture réelle ou un compte connecté n’a pas pu être "
                        "certifié. Reconnectez l’application concernée puis relancez."
                    )
                    meter.mark("gen"); meter.mark("verif"); meter.mark("fix")
                    j["done"] = True
                    _finish_job_trace(job, j, "build")
                    return
                if _legacy_n8n_fallback_enabled():
                    log("Voie managée non certifiable : moteur n8n historique explicitement autorisé.")
        if not _legacy_n8n_fallback_enabled():
            log("Cette demande sort encore du catalogue direct Fluxo ; aucun fallback n8n silencieux.")
            j["runtime_kind"] = "managed"
            j["deliverable"] = False
            j["draft_available"] = False
            j["quality_status"] = (
                "candidate_catalog_unavailable"
                if j.get("candidate_catalog_ready") is False and not _managed_apps
                else "capability_gap"
                if j.get("missing_capabilities")
                else "direct_runtime_unsupported"
            )
            j["guide"] = (
                "Une opération, une application ou un compte requis n’est pas encore "
                "certifié dans le runtime direct Fluxo. Le build n’a pas été remplacé "
                "silencieusement par un workflow n8n."
            )
            meter.mark("gen"); meter.mark("verif"); meter.mark("fix")
            j["done"] = True
            _finish_job_trace(job, j, "build")
            return
        log("Recherche d'exemples vérifiés (RAG)...")
        try:
            from recipe_library import as_prompt, retrieve  # noqa: E402
            recipes = as_prompt(retrieve(f"{ask} {answers}", 3))
        except Exception:  # noqa: BLE001
            recipes = "(aucun exemple)"
        # ASSEMBLER PLUTÔT QU'ÉCRIRE : squelette PROUVÉ pour l'intention -> on part d'un
        # graphe qui tourne, le modèle ne fait qu'adapter (taux « premier coup » ↑).
        skeleton = ""
        _sk = None
        try:
            import sys as _s
            _s.path.insert(0, str(EVAL))
            from skeleton_lib import retrieve_skeleton, as_skeleton_block
            _sk = retrieve_skeleton(ask, answers)
            if _sk:
                # L'AIMANT À SQUELETTE (build #20) : si la demande NOMME des services
                # absents du squelette, l'adaptation les jetterait en silence -> on
                # écarte le squelette, la génération/composition devra les couvrir.
                _unc = _uncovered_services(f"{ask} {answers}", _sk.get("workflow") or {})
                if _unc:
                    log("Squelette proche trouvé mais écarté : il ne couvre pas "
                        + ", ".join(_unc) + " — construction complète.")
                    _sk = None
            if _sk:
                # ARBITRAGE ANTI-AIMANT (23 cas mesurés le 18/07) : si le catalogue
                # matche NETTEMENT plus fort (>= +3), le squelette n'est qu'un aimant
                # de mots-clés hors-sujet (« WhatsApp Dubaï » servi par un squelette
                # Google Sheet) -> la référence du marché guide à sa place.
                from catalogue_lib import bloc_references, retrouver
                _top = (retrouver(f"{ask} {answers}", 1) or [None])[0]
                if _top and _sk.get("_score", 99) <= 3 \
                        and _top.get("_score", 0) >= _sk.get("_score", 0) + 2:
                    log("Référence du marché « " + (_top.get("nom") or "")[:60]
                        + " » nettement plus proche que le squelette — elle guide.")
                    from catalogue_lib import bloc_facettes
                    skeleton = (bloc_references(f"{ask} {answers}", 2)
                                + bloc_facettes(f"{ask} {answers}"))
                    _sk = None
            if _sk:
                skeleton = as_skeleton_block(_sk)
                log(f"Squelette prouvé trouvé « {_sk.get('name')} » : on part d'un graphe "
                    "qui s'exécute déjà, on l'adapte à votre demande.")
            elif not skeleton:
                # CATALOGUE COMPLET (9 155 templates différenciés) : sans squelette
                # certifié, le template le plus proche du marché GUIDE la structure
                # (chaîne de nœuds réelle + points d'attention). Optimisation n°1
                # post-référence v1 — mesurée contre elle.
                from catalogue_lib import bloc_references, retrouver
                _refs = retrouver(f"{ask} {answers}", 2)
                if _refs:
                    from catalogue_lib import bloc_facettes
                    skeleton = (bloc_references(f"{ask} {answers}", 2)
                                + bloc_facettes(f"{ask} {answers}"))
                    log("Référence du marché trouvée « "
                        + (_refs[0].get("nom") or "")[:60]
                        + " » : sa structure réelle guide la construction.")
        except Exception:  # noqa: BLE001
            skeleton = ""
        # OPT-6 : les EXIGENCES DE FORME du juge deviennent des consignes de
        # GÉNÉRATION (le juge extrait canaux/forme de la demande ; autant les donner
        # au générateur AVANT plutôt que de recaler APRÈS — classes « en français »,
        # « article complet », « champs mappés » vues aux mesures).
        exigences = ""
        _ck: dict = {}
        try:
            import sys as _s
            _s.path.insert(0, str(EVAL))
            from validator_client import derive_checklist
            _ck = derive_checklist(
                ask, on_usage=meter.usage("gen", "requirements_checklist")
            )
            _lignes = _generation_requirement_lines(_ck)
            if _lignes:
                exigences = ("\n\n=== CAHIER DES CHARGES DU CLIENT (le juge de "
                             "livraison vérifiera CHAQUE ligne sur l'output réel) ===\n- "
                             + "\n- ".join(_lignes))
        except Exception:  # noqa: BLE001
            exigences = ""
        # ROUTAGE PROVIDER PAR ÉTAPE, AVANT GÉNÉRATION. Le cahier des charges
        # n'établit encore ni opération exacte ni effet : ce plan choisit donc
        # seulement une cible de compilation, jamais une permission d'exécuter.
        # Pipedream exigera plus tard component@version certifié ; code et
        # navigateur restent fermés jusqu'à leurs runners isolés.
        try:
            _runtime_plan = _build_runtime_plan(_ck, client_n8n)
            j["runtime_plan"] = _runtime_plan
            _runtime_decisions = _runtime_plan.get("decisions") or []
            _runtime_targets = sorted({
                str(decision.get("selected"))
                for decision in _runtime_decisions
                if decision.get("selected")
            })
            if _runtime_plan.get("blocked_steps"):
                log("Routage runtime : aucune cible certifiée pour "
                    f"{len(_runtime_plan['blocked_steps'])} étape(s) ; "
                    "le build restera un brouillon sans exécution provider.")
            elif _runtime_targets:
                log("Routage runtime par étape : " + ", ".join(_runtime_targets)
                    + " (planification seulement, exécution soumise aux portes finales).")
        except Exception:  # noqa: BLE001
            # L'indisponibilité du planificateur ne doit jamais contourner une
            # gate existante. On expose un état fermé et poursuit seulement la
            # génération du brouillon n8n historique.
            j["runtime_plan"] = {
                "version": "1",
                "mode": "planning",
                "executable": False,
                "decisions": [],
                "blocked_steps": ["workflow"],
                "error": "runtime_planner_unavailable",
            }
            log("Routage runtime indisponible : génération n8n en brouillon, "
                "aucune exécution provider autorisée par le routeur.")
        shape = _shape_block(sources or [])
        if shape:
            log("Forme réelle des données récupérée, le traitement sera écrit dessus.")
        # ADAPTATION À LA STACK : si l'utilisateur a connecté son n8n, on préfère les
        # services qu'il a DÉJÀ (étiquettes seulement, aucun secret lu).
        avail = ""
        if client_n8n and client_n8n.get("url") and client_n8n.get("key"):
            _workspace_id = str(client_n8n.get("workspace_id") or "")
            _owned_index = {} if client_n8n.get("managed") else None
            if client_n8n.get("managed") and _workspace_id:
                _owned = _managed_workspace_google_credentials(_workspace_id)
                _owned_index = {
                    credential_type: [credential]
                    for credential_type, credential in _owned.items()
                    if isinstance(credential, dict) and credential.get("id")
                }
            avail = _available_accounts_block(
                client_n8n["url"], client_n8n["key"],
                credential_index=_owned_index,
            )
            if avail:
                _svcs = avail.split("===\n", 1)[-1].split("\n", 1)[0]
                log(f"Adapté à vos comptes déjà connectés : {_svcs[:120]}")
        # BANQUE DE NŒUDS CERTIFIÉS : ne jamais réécrire un nœud qu'on possède déjà
        # prouvé — les patrons sont copiés, seules les valeurs métier changent.
        try:
            _bk = _node_bank_block(f"{ask} {answers}")
            if _bk:
                avail = (avail or "") + _bk
        except Exception:  # noqa: BLE001
            pass

        # La politique historique garde son seuil binaire inchangé pour permettre un
        # A/B honnête. La politique adaptative utilise une difficulté STRUCTURELLE
        # expliquée (intégrations, branches, état, jointures, séquences, IA), et non
        # une moyenne globale ni la seule longueur du prompt.
        _steps = sum(f"{ask} {answers}".count(f"{i})") for i in range(1, 12))
        _legacy_big = len(f"{ask} {answers}") > 900 or _steps >= 5
        _difficulty = assess_workflow_difficulty(ask, answers, _ck)
        _tier = _difficulty["tier"]
        big = (_tier == "hard") if policy in _ADAPTIVE_POLICIES else _legacy_big
        j["difficulty"] = _difficulty
        # BANC 17/07 : K2.5 = meilleure qualité (85) mais ~8 min la grosse épreuve
        # -> réservé au MODE CAMPAGNE (patient) ; l'INTERACTIF repasse sur Sonnet
        # (rapide) en attendant les chiffres MiniMax.
        _patient = os.environ.get("FLUXO_CAMPAIGN") == "1"
        effective_policy = policy
        if policy == "efficient_v3" and big and not _cheap_first_allowed(_ck):
            effective_policy = "current"
            log("Politique coût : intégrations explicitement demandées — Laguna est "
                "écarté jusqu'à preuve de couverture, cascade robuste utilisée.")
        ladder = _build_ladder(big, _patient, effective_policy, _tier)
        j["policy"] = effective_policy
        if effective_policy in _ADAPTIVE_POLICIES:
            log("Difficulté mesurée : " + _tier + f" (score {_difficulty['score']}) — "
                + ", ".join(_difficulty["reasons"][:4]) + ".")
        MAX_LOOPS = len(ladder)
        best = None       # (wf, report, fixes, n_bad, (services_absents, n_bad))
        _gold = None      # (wf, report, fixes, rapport_live, n_échecs_réels) — candidats verts au build
        _critic_used = False   # une seule régénération pilotée par la relecture (anti-boucle)
        _reheal_tried = False   # une seule auto-guérison déterministe sur échec réel
        _coverage_tried = False  # une seule régénération pour exigences non couvertes
        _patch_tried = False    # un seul passage en mode patch (nœuds ciblés) sur échec réel
        _struct_regen = False   # une seule régénération pilotée par la structure invalide
        _failure_counts: dict[str, int] = {}
        _empty_generation_models: set[str] = set()
        feedback = ""
        _MNAME = {FLASH: "rapide", MUSE: "spécialiste (Muse)",
                  GPT56_LUNA: "rapide raisonné (Luna medium)",
                  GPT56_TERRA: "renforcé équilibré (Terra medium)",
                  GPT56_SOL: "maximal raisonné (Sol medium)",
                  SONNET: "renforcé (Sonnet)", OPUS: "maximal (Opus)",
                  K27_CODE: "renforcé (Kimi Code)", K25: "renforcé (Kimi 2.5)", GLM: "renforcé (GLM-5.2)", KIMI_K3: "maximal (Kimi K3)",
                  GPT_OSS_120B: "efficace (GPT-OSS 120B)", MINIMAX_M3: "renforcé (MiniMax M3)",
                  LAGUNA_S: "efficace (Laguna S 2.1)", NEMOTRON_NANO: "rapide (Nemotron Nano)"}
        if big:
            log("Process d'ampleur détecté : moteur renforcé ("
                + _MNAME.get(ladder[0], ladder[0]) + ") d'emblée.")
            j["escalated"] = _MNAME.get(ladder[0], ladder[0])
            meter.set_model(ladder[0])
            # CONTRAT D'ARCHITECTURE : le modèle qui RÉFLÉCHIT n'écrit pas le
            # workflow (700 lignes = cher + mutations), il écrit le PLAN — nœuds,
            # champs consommés/produits, cas limites (~300 tokens = centimes).
            # L'implémentation reste au moteur rapide, nœud par nœud, sous contrat.
            try:
                _plan_model = _role_model(
                    effective_policy, "plan", FLASH, difficulty=_tier,
                )
                _arch = _gen_capped(
                    "Architecte n8n. Écris le CONTRAT D'ARCHITECTURE du workflow "
                    "pour cette demande : liste ordonnée des nœuds (type n8n réel), "
                    "et pour CHACUN une ligne « consomme: champs -> produit: "
                    "champs », plus les 3 cas limites à gérer (jour vide, branche "
                    "rejet, données manquantes). AUCUN code, AUCUN JSON de "
                    "workflow — le contrat seulement.\n\n=== DEMANDE ===\n"
                    + f"{ask}\n{answers}"[:1500],
                    _plan_model, on_usage=meter.usage("gen", "plan"), cap=45)
                if not _arch or len(_arch) <= 200:
                    _arch = _gen_capped(
                        "Architecte n8n. Écris le CONTRAT D'ARCHITECTURE du workflow "
                        "pour cette demande : liste ordonnée des nœuds (type n8n réel), "
                        "et pour CHACUN une ligne « consomme: champs -> produit: "
                        "champs », plus les 3 cas limites à gérer. AUCUN code, AUCUN "
                        "JSON de workflow — le contrat seulement.\n\n=== DEMANDE ===\n"
                        + f"{ask}\n{answers}"[:1500],
                        NEMOTRON_NANO,
                        on_usage=meter.usage("gen", "plan_fallback"), cap=45)
                if _arch and len(_arch) > 200:
                    feedback += ("\n\n=== CONTRAT D'ARCHITECTURE (respecte-le "
                                 "NŒUD PAR NŒUD, champs compris) ===\n" + _arch[:2400])
                    log("Contrat d'architecture posé par le moteur renforcé — "
                        "l'implémentation le suit nœud par nœud.")
            except Exception:  # noqa: BLE001
                pass
        # BUDGET ADAPTATIF : 150 s est une porte de confort, jamais une permission de
        # livrer rouge. Si une erreur dure subsiste, le moteur utilise la marge du front
        # (6 min) et peut aller jusqu'à 330 s. Les campagnes hors UI gardent 15 min.
        _camp = os.environ.get("FLUXO_CAMPAIGN") == "1"
        BUILD_BUDGET_S = 900 if _camp else (240 if big else 150)
        HARD_BUILD_BUDGET_S = 900 if _camp else 330
        t_start = time.time()
        deadline = t_start + BUILD_BUDGET_S
        # MODE CAMPAGNE (durcissement hors interactif) : portes de temps élargies pour
        # que la CASCADE COMPLÈTE s'exprime (mesuré : 27/28 rouges du 1er passage
        # n'étaient jamais sortis de Flash). L'interactif garde ses portes rapides.
        _gate = 480 if _camp else BUILD_BUDGET_S * 0.6
        _esc_bad, _esc_max = (0, 480) if _camp else (8, HARD_BUILD_BUDGET_S)
        _abs_max = HARD_BUILD_BUDGET_S
        _hard_red_pending = False
        _adaptive_extended = False
        for loop in range(MAX_LOOPS):
            model = ladder[loop]
            if model in _empty_generation_models:
                log("Le fournisseur précédent n'a livré aucun JSON exploitable : "
                    "on change de modèle au lieu de répéter la même panne.")
                continue
            elapsed = time.time() - t_start
            # un NOUVEL essai complet coûte 60-140s : on n'en lance un que s'il tient
            # dans le budget ; sinon on retient le meilleur pour la passe finale
            if loop > 0 and best is not None and elapsed > _gate:
                if _hard_red_pending and elapsed < HARD_BUILD_BUDGET_S - 45:
                    log("Une erreur dure subsiste : budget prolongé pour changer "
                        "d'approche avant toute livraison.")
                # un résultat encore TRÈS incomplet mérite l'escalade malgré le temps :
                # livrer un squelette rapide n'a aucune valeur
                elif best[3] > _esc_bad and elapsed < _esc_max:
                    log("Résultat encore incomplet : essai supplémentaire "
                        "(moteur renforcé) malgré le temps écoulé...")
                else:
                    log("Temps imparti : on retient le meilleur essai pour la passe "
                        "finale zéro-erreur.")
                    break
            # garde-fou ABSOLU : même sans essai réussi, on n'enchaîne pas des
            # générations de plusieurs minutes à l'infini
            if loop > 0 and elapsed > _abs_max:
                log("Temps maximal atteint : on s'arrête honnêtement ici.")
                break
            if j.get("cancel"):
                log("Construction annulée à votre demande.")
                j["error"] = "annulé par l'utilisateur"
                break
            if loop == 0:
                log("Génération de l'automatisation...")
            elif model != ladder[loop - 1]:
                log(f"Cas difficile : on passe à un modèle {_MNAME.get(model, '')} et on "
                    "régénère en ciblant l'erreur...")
                j["escalated"] = _MNAME.get(model, model)
                meter.set_model(model)
            else:
                log(f"Vérification non concluante, régénération ciblée (essai {loop + 1})...")
            # publie la structure DÈS qu'elle est prête -> aperçu temps réel côté client
            def _publish(w):
                j["workflow"] = w
                j["modules"] = describe_modules(w)
                j["preview"] = True
            # ESSAI 0 + SQUELETTE PROUVÉ -> MODE ASSEMBLAGE : le modèle remplit un
            # formulaire de valeurs métier, le graphe prouvé est réutilisé tel quel
            # (zéro réécriture = zéro mutation). Si l'assemblage échoue à la
            # vérification, les essais suivants repassent en génération classique.
            _pre = None
            _assembly_model = _role_model(
                effective_policy, "assembly", model, difficulty=_tier,
            )
            if loop == 0 and _sk:
                try:
                    _pre = _assemble_from_skeleton(
                        _sk, ask, answers, log, meter, _assembly_model,
                    )
                except Exception:  # noqa: BLE001
                    _pre = None
            # pas de squelette entier -> le COMPOSEUR tente l'assemblage par fragments
            if loop == 0 and _pre is None and not _sk:
                try:
                    _pre = _compose_from_chain(
                        ask, answers, log, meter, _assembly_model,
                    )
                except Exception:  # noqa: BLE001
                    _pre = None
            _pre = _accept_preassembled_coverage(f"{ask} {answers}", _pre, log)
            wf, report, fixes = _build_once(ask, answers, plan, recipes, shape,
                                            sources or [], feedback, log, model, _publish,
                                            meter=meter, deadline=deadline, avail=avail,
                                            skeleton=skeleton + exigences,
                                            preassembled=_pre,
                                            cancelled=lambda: bool(j.get("cancel")),
                                            role_policy=effective_policy)
            if j.get("cancel"):
                break
            if not wf:
                _empty_generation_models.add(model)
                if not _adaptive_extended and not _camp:
                    _adaptive_extended = True
                    deadline = t_start + HARD_BUILD_BUDGET_S
                    log("Aucun artefact exploitable : budget de récupération ouvert "
                        "pour essayer un fournisseur indépendant.")
                log("Génération incomplète, nouvelle tentative...")
                continue
            bad, keymiss = _exec_split(report)
            _hard_red_pending = bool(bad)
            if bad and not _adaptive_extended and not _camp:
                _adaptive_extended = True
                deadline = t_start + HARD_BUILD_BUDGET_S
                log("Erreur dure détectée : le budget passe en mode adaptatif "
                    f"(jusqu'à {HARD_BUILD_BUDGET_S} s, au lieu de livrer rouge).")
            _local_score = _local_candidate_score(ask, answers, wf, report)
            if best is None or _local_score < best[4]:
                best = (wf, report, fixes, len(bad), _local_score)
            if not bad:
                # VERROU STRUCTUREL AVANT DÉPLOIEMENT : un workflow structurellement cassé
                # (nœuds/ids en double, auto-boucle, réf $('X') fantôme) ne doit PAS être
                # déployé sur n8n (run gaspillé, n8n peut mal réagir). On tente la guérison
                # déterministe, sinon on régénère AVANT de toucher n8n.
                _struct = [d for d in _prod_high(wf) if d.get("cls") == "structure"]
                if _struct:
                    _deterministic_reheal(wf)
                    _struct = [d for d in _prod_high(wf) if d.get("cls") == "structure"]
                    _fix_trigger_intent(wf, ask)
                if _struct and not _struct_regen:
                    _struct_regen = True
                    log(f"Structure invalide ({len(_struct)} défaut) — on corrige AVANT "
                        "de déployer, pas de run gaspillé.")
                    feedback = ("\n\n=== STRUCTURE INVALIDE (ce workflow ne peut PAS être "
                                "déployé tel quel) ===\nCorrige EXACTEMENT, garde le reste :\n"
                                + "\n".join(f"- {d.get('node')} : {d.get('msg')}"
                                            for d in _struct[:6]))
                    continue
                # BARRIÈRE DE LIVRAISON : le build est vert -> exécution POUR DE VRAI
                # avant de livrer. Un échec réel relance la boucle (régénération ciblée).
                lvr = _live_gate(wf, log)
                if j.get("cancel"):
                    break
                live_bad = []
                # ÉCHEC BRUYANT : clé n8n morte ou banc injoignable = incident et
                # quarantaine. Une vérification locale seule n'autorise jamais la livraison.
                j.pop("gate_off", None)
                if lvr.get("bench_incident"):
                    j["gate_off"] = lvr.get("msg") or "banc n8n indisponible"
                    live_bad = [{"node": "workflow", "status": "error",
                                 "msg": j["gate_off"]}]
                elif lvr.get("activation_refused"):
                    # NŒUD NON INSTALLÉ SUR L'INSTANCE (« Unrecognized node type: X ») :
                    # NON-RÉGÉNÉRABLE — régénérer ne l'installera pas, et le mangler en
                    # httpRequest casserait son OAuth. On livre HONNÊTEMENT : « installez ce
                    # nœud ». Ça brise la boucle qui refaisait 10x le même build (classe
                    # catalogue, mesurée). Le reste des refus d'activation boucle normalement.
                    _um = re.search(r"Unrecognized node type:\s*([\w.\-@/]+)",
                                    lvr.get("msg") or "")
                    if _um:
                        _svc = _um.group(1).split(".")[-1]
                        j["node_unavailable"] = (
                            f"votre n8n n'a pas le nœud « {_svc} » installé. Installez-le "
                            "(Paramètres n8n → nœuds vérifiés / communautaires) puis "
                            "réimportez ; sinon cette automatisation ne peut pas s'exécuter "
                            "telle quelle. On ne l'a PAS remplacé par un appel brut, qui "
                            "casserait son authentification.")
                        live_bad = [{"node": "workflow", "status": "error",
                                     "msg": j["node_unavailable"]}]
                    else:
                        live_bad = (lvr.get("nodes")
                                    or [{"node": "workflow", "status": "error",
                                         "msg": (lvr.get("msg")
                                                 or "refus d'activation n8n")[:140]}])
                elif lvr.get("ran"):
                    live_bad = [n for n in lvr.get("nodes") or []
                                if n.get("status") == "error"]
                else:
                    j["gate_off"] = ("déploiement de test refusé : "
                                     + (lvr.get("msg") or "raison inconnue")[:120])
                    live_bad = [{"node": "workflow", "status": "error",
                                 "msg": j["gate_off"]}]
                if lvr.get("bench_incident"):
                    # Une panne de banc ne se répare pas en régénérant le workflow :
                    # on coupe la cascade, puis la décision finale bloque la livraison.
                    log("Construction mise en quarantaine jusqu'au retour du banc n8n.")
                    break
                if j.get("node_unavailable"):
                    log("Construction mise en quarantaine : le nœud requis doit être "
                        "installé avant une nouvelle passe finale.")
                    break
                # PREUVE D'IDEMPOTENCE : workflow récurrent qui crée du stockage ->
                # SECONDE exécution réelle. La ressource existe désormais : le nœud de
                # création doit être SAUTÉ. S'il retourne, la mémoire d'état ne tient
                # pas (la classe de bugs n°1 mesurée sur le corpus, prouvée au lieu
                # d'être supposée). Une seule trajectoire ne peut pas voir ça.
                if not live_bad and lvr and lvr.get("ran") and _needs_idem_proof(wf):
                    log("Preuve d'idempotence : seconde exécution réelle (la mémoire "
                        "d'état doit tenir d'un run à l'autre)...")
                    lvr2 = _live_gate(wf, log)
                    idem_bad = _idem_violations(wf, lvr2)
                    if idem_bad:
                        live_bad = idem_bad
                        # les violations du 2e run entrent dans le rapport du candidat :
                        # si on doit livrer celui-ci (essais épuisés), elles seront
                        # écrites noir sur blanc dans le résultat, pas perdues.
                        lvr = {**(lvr or {}),
                               "nodes": (lvr.get("nodes") or []) + idem_bad}
                        log(f"Seconde exécution : {len(idem_bad)} problème(s) "
                            "d'idempotence/erreur — on corrige avant de livrer.")
                    elif lvr2 and lvr2.get("ran"):
                        skipped = [c for c in _storage_create_nodes(wf)
                                   if any(nd.get("node") == c
                                          and nd.get("status") == "not_run"
                                          for nd in lvr2.get("nodes") or [])]
                        log("Idempotence PROUVÉE : 2e exécution sans erreur"
                            + (f", création sautée ({', '.join(skipped[:2])})."
                               if skipped else ", rien recréé."))
                    else:
                        log("Preuve d'idempotence indisponible (2e déploiement non "
                            "concluant) : la passe finale devra trancher.")
                # BRANCHES FORCÉES : le run heureux n'exerce qu'UN chemin. Second run
                # avec données invalides -> les branches rejet/cas-limite s'exécutent
                # pour de vrai. Un crash sur ce chemin est un défaut de livraison au
                # même titre que les autres (classe p17 : bug dormant sous le vert).
                if not live_bad and lvr and lvr.get("ran"):
                    _adv = _adversarial_gate(wf, log, lvr)
                    if _adv and _adv.get("ran"):
                        _aerr = _adv.get("errors") or []
                        if _aerr:
                            live_bad = [{"node": e["node"], "status": "error",
                                         "msg": "branche forcée (données invalides) : "
                                                + (e.get("msg") or "")[:100]}
                                        for e in _aerr]
                            lvr = {**(lvr or {}),
                                   "nodes": (lvr.get("nodes") or []) + live_bad}
                            log(f"Branches forcées : {len(_aerr)} défaut(s) sur le "
                                "chemin rejet/cas-limite — on corrige avant de livrer.")
                        else:
                            _cov = _adv.get("coverage") or {}
                            if _cov:
                                # Conservé dans le livrable de preuve : le benchmark
                                # peut distinguer une branche not_run couverte au run
                                # adversarial d'un nœud réellement jamais exécuté.
                                lvr = {**(lvr or {}), "coverage": _cov}
                            log("Branches forcées : chemin rejet/cas-limite exécuté "
                                "sans erreur"
                                + (f" (couverture {_cov.get('exercised')}/"
                                   f"{_cov.get('total')} nœuds"
                                   + (", non exercés : "
                                      + ", ".join((_cov.get('never_run') or [])[:3])
                                      + " — contrôlés statiquement" if _cov.get("never_run") else "")
                                   + ")." if _cov else "."))
                # MICRO-EXÉCUTION + VOTE : la logique fausse-mais-valide peut dormir
                # sur un chemin non exercé. Chaque nœud Code tourne isolément
                # (gratuit) ; ReferenceError/forme = bloquant (0 FP calibré) ;
                # le reste est arbitré par une implémentation indépendante et
                # transmis en avertissement au patch.
                if not live_bad:
                    try:
                        import sys as _s
                        _s.path.insert(0, str(EVAL))
                        from node_smoke import divergence_vote, smoke_workflow
                        _sm = smoke_workflow(wf)
                        _hard = [d for d in _sm if d["status"] == "error"]
                        _soft = [d for d in _sm if d["status"] == "suspect"]
                        if _hard:
                            live_bad = [{"node": d["node"], "status": "error",
                                         "msg": d["msg"][:150]} for d in _hard]
                            lvr = {**(lvr or {}),
                                   "nodes": (lvr.get("nodes") or []) + live_bad}
                            log(f"Micro-exécution : {len(_hard)} nœud(s) Code "
                                "défaillant(s) isolément — on corrige avant de livrer.")
                        elif _soft:
                            _w = divergence_vote(
                                wf, _soft,
                                gen=lambda p, c: _gen_capped(
                                    p, FLASH, on_usage=(meter.usage(
                                                        "verif", "divergence_verifier")
                                                        if meter else None), cap=c))
                            for d in _w:
                                log("⚠️ " + d["node"] + " : " + d["msg"][:140])
                            if _w:
                                j.setdefault("warnings", []).extend(
                                    f"{d['node']}: {d['msg'][:120]}" for d in _w)
                    except Exception:  # noqa: BLE001
                        pass
                # VERROU STATIQUE : le contrôleur prêt-pour-prod voit les bugs SILENCIEUX
                # que l'exécution ne voit pas (create-au-lieu-de-lecture, merge qui
                # mélange...). Ses défauts hauts comptent comme des échecs de livraison.
                _pd = _prod_high(wf)
                if _pd:
                    known = {(d.get("node"), d.get("msg")) for d in live_bad}
                    for d in _pd:
                        if (d["node"], d["msg"]) not in known:
                            live_bad.append(d)
                    log(f"Contrôle prêt-pour-prod : {len(_pd)} défaut(s) structurel(s) "
                        "détecté(s) (invisibles à l'exécution) — on corrige avant de livrer.")
                # AUTO-GUÉRISON DÉTERMINISTE : avant de régénérer (lent, incertain, le
                # modèle refait souvent la même erreur), on applique les réparations
                # déterministes à CE workflow et on re-teste EN RÉEL. Fiable, gratuit —
                # et chaque classe déterministe se met à guérir, pas seulement détecter.
                if live_bad and not _reheal_tried:
                    _reheal_tried = True
                    healwf = json.loads(json.dumps(wf))
                    if _deterministic_reheal(healwf):
                        log("Échec réel : réparations déterministes appliquées, "
                            "re-test en réel sans régénérer...")
                        lvr_h = _live_gate(healwf, log)
                        heal_err = ([e for e in (lvr_h.get("nodes") or [])
                                     if e.get("status") == "error"]
                                    if lvr_h and lvr_h.get("ran") else None)
                        if lvr_h and lvr_h.get("ran") and not heal_err and not _prod_high(healwf):
                            log("Auto-guérison réussie : exécution réelle propre après "
                                "réparation déterministe, aucune régénération nécessaire.")
                            wf, lvr, live_bad, report = healwf, lvr_h, [], report
                # MODE PATCH (fin de la loterie de régénération) : si les défauts restants
                # sont LOCALISÉS sur des nœuds nommés existants, on répare CES nœuds par
                # micro-appels ciblés — le reste du graphe reste bit-identique — puis on
                # re-prouve en réel. Mesuré sur 15 builds : tout ce qui a été patché a
                # convergé, tout ce qui a été régénéré a produit un défaut NEUF ailleurs.
                # La régénération complète ne reste que pour les défauts non localisés.
                if live_bad and not _patch_tried:
                    _patch_tried = True
                    _names = {n.get("name") for n in wf.get("nodes") or []}
                    _loc = [d for d in live_bad if d.get("node") in _names]
                    if _loc and len(_loc) == len(live_bad):
                        patchwf = json.loads(json.dumps(wf))
                        _gaps = [{"node": d["node"], "msg": (d.get("msg") or "")[:200]}
                                 for d in _loc]
                        log(f"Mode patch : réparation ciblée de {len(_gaps)} nœud(s), "
                            "sans régénérer le reste du workflow...")
                        _native_fixed = _repair_native_http_nodes(
                            patchwf, _loc, ask, plan, log, meter, deadline,
                            cancelled=lambda: bool(j.get("cancel")),
                            role_policy=effective_policy,
                        )
                        if _native_fixed:
                            _fixed_names = set(_native_fixed)
                            # L'ancien défaut HTTP n'a plus de sens. On ne garde que les
                            # vrais trous de configuration du nouveau node natif.
                            _gaps = [g for g in _gaps if g.get("node") not in _fixed_names]
                            _fresh = _config_gaps(patchwf, f"{ask} {answers}")
                            _gaps.extend(g for g in _fresh
                                         if g.get("node") in _fixed_names)
                        _npf, _ = _fill_config_gaps(patchwf, _gaps, ask, plan, log,
                                                    meter, deadline,
                                                    cancelled=lambda: bool(
                                                        j.get("cancel")
                                                    ), role_policy=effective_policy)
                        _deterministic_reheal(patchwf)
                        if (_npf or _native_fixed) and not _prod_high(patchwf):
                            lvr_p = _live_gate(patchwf, log)
                            _perr = ([e for e in (lvr_p.get("nodes") or [])
                                      if e.get("status") == "error"]
                                     if lvr_p and lvr_p.get("ran") else None)
                            if lvr_p and lvr_p.get("ran") and not _perr:
                                log("Patch réussi : exécution réelle propre, les nœuds "
                                    "sains n'ont pas été touchés.")
                                wf, lvr, live_bad = patchwf, lvr_p, []
                # parmi les candidats verts au build, on retient celui qui a le MOINS
                # d'échecs en exécution réelle — preuve d'idempotence INCLUSE (un
                # candidat non idempotent ne peut pas gagner face à un candidat prouvé)
                _gold = _best_live_candidate(_gold, wf, report, fixes, lvr, live_bad)
                if not live_bad:
                    if lvr and lvr.get("ran"):
                        n_ok = sum(1 for x in lvr.get("nodes") or []
                                   if x.get("status") == "ok")
                        log(f"Exécution réelle : {n_ok} étape(s) ont produit des "
                            "données, aucune erreur.")
                    # JUGE DE SUBSTANCE : « vert » prouve l'exécution, pas la justesse.
                    # On lit le LIVRABLE RÉEL que le run vient de produire (l'email reçu
                    # dans la boîte de test, ciblé par le sujet du nœud d'envoi de CE
                    # workflow) : motifs de creux déterministes + UN jugement sémantique
                    # (ne bloque que sur un manque concret et explicite). Ferme l'angle
                    # mort « récap vide-mais-vert » vu 3 builds d'affilée en réel.
                    if lvr and lvr.get("ran"):
                        try:
                            from output_judge import judge_deliverable  # noqa: E402
                            _sub = judge_deliverable(
                                ask, wf,
                                gen=lambda p, c: _gen_capped(
                                    p, FLASH, on_usage=(meter.usage(
                                                        "verif", "output_judge")
                                                        if meter else None), cap=c))
                            if _sub:
                                for _d in _sub:
                                    log(f"Substance : « {_d['node']} » — {_d['msg']}")
                                live_bad = _sub
                        except Exception:  # noqa: BLE001
                            pass
                if not live_bad:
                    # COUVERTURE DE LA DEMANDE : un service NOMMÉ par le client sans
                    # nœud correspondant = périmètre réduit en silence (build #20).
                    # Une régénération dédiée, puis signalé honnêtement si ça persiste.
                    _unc2 = _uncovered_services(f"{ask} {answers}", wf)
                    if _unc2 and not _coverage_tried:
                        _coverage_tried = True
                        log("Couverture : " + ", ".join(_unc2) + " demandé(s) mais "
                            "absent(s) du workflow — on complète avant de livrer.")
                        feedback = ("\n\n=== EXIGENCES NON COUVERTES ===\nLa demande "
                                    "nomme EXPLICITEMENT ces services, absents du "
                                    "workflow : " + ", ".join(_unc2) + ". Régénère le "
                                    "workflow COMPLET en les intégrant réellement "
                                    "(nœuds, câblage, rôle métier de la demande), sans "
                                    "casser ce qui marche déjà.")
                        continue
                    if _unc2:
                        j["uncovered"] = _unc2
                        log("⚠️ Périmètre incomplet malgré la reprise : "
                            + ", ".join(_unc2) + " non couvert(s) — signalé, à "
                            "demander en modification.")
                if not live_bad:
                    # RELECTURE DE COHÉRENCE : attrape ce que l'exécution ne peut pas
                    # voir (cadence des déclencheurs webhookifiés, champs perdus...).
                    log("Relecture de cohérence (déclencheurs, références, coûts)...")
                    _critic_model = _role_model(effective_policy, "critic", model)
                    probs = _coherence_review(
                        wf, f"{ask}\n{answers}", log, meter, _critic_model,
                    )
                    if probs and not _critic_used:
                        _critic_used = True
                        log(f"Relecture : {len(probs)} incohérence(s) trouvée(s) — on "
                            "corrige avant de livrer.")
                        feedback = ("\n\n=== LA RELECTURE DE COHÉRENCE A TROUVÉ CES "
                                    "PROBLÈMES ===\nCorrige-les EXACTEMENT et régénère "
                                    "le workflow COMPLET (garde tout ce qui marchait) :\n"
                                    + "\n".join(
                                        f"- Nœud « {p['noeud']} » : {p['probleme'][:140]}"
                                        + (f" -> {p['correction'][:120]}"
                                           if p.get("correction") else "")
                                        for p in probs))
                        continue
                    if probs:
                        j["critic"] = probs
                        log(f"Relecture : {len(probs)} point(s) restent à vérifier — "
                            "signalés honnêtement :")
                        for p in probs[:5]:
                            log(f"  · {p['noeud']} : {p['probleme'][:110]}")
                    if keymiss:
                        log("Tout vert côté traitement. Reste seulement des comptes à "
                            "connecter (clés), signalés ci-dessous.")
                    else:
                        log("Tout vert : chaque étape a été exécutée et produit des données.")
                    break
                _hard_red_pending = True
                if not _adaptive_extended and not _camp:
                    _adaptive_extended = True
                    deadline = t_start + HARD_BUILD_BUDGET_S
                    log("Erreur live détectée : budget prolongé pour une autre "
                        "approche de réparation.")
                log(f"Exécution réelle : {len(live_bad)} étape(s) en échec — on corrige "
                    "avant de livrer.")
                feedback = ("\n\n=== LE WORKFLOW A ÉTÉ EXÉCUTÉ POUR DE VRAI ET CES ÉTAPES "
                            "ONT ÉCHOUÉ ===\nCorrige EXACTEMENT ces problèmes et régénère "
                            "le workflow COMPLET (garde ce qui marchait) :\n"
                            + "\n".join(f"- Étape « {r.get('node')} » : "
                                        f"{(r.get('msg') or '')[:140]}"
                                        for r in live_bad[:8]))
                feedback += _escalation_directive(live_bad, _failure_counts)
                # CONVERGENCE : pour les défauts de flux de données (agrégat figé, branche
                # morte...), on rend au modèle le BLOC PROUVÉ exact à coller -> il arrête de
                # re-inventer une nouvelle variante du même bug (cf. build #4 -> #5).
                try:
                    from code_blocks import feedback_for_defects  # noqa: E402
                    feedback += feedback_for_defects(live_bad)
                except Exception:  # noqa: BLE001
                    pass
                continue
            # feedback CIBLÉ pour la régénération : les vraies erreurs, node par node,
            # avec une consigne explicite pour les cas fréquents (URL vide/injoignable)
            def _hint(r):
                m = (r.get("msg") or "")
                if r["status"] == "error" and ("HTTP 0" in m or "illisible" in m):
                    return (" -> l'URL de ce nœud est VIDE ou injoignable. Mets une VRAIE "
                            "URL d'API publique complète et fonctionnelle (pas d'expression "
                            "vide, pas de placeholder).")
                if r["status"] in ("empty", "empty_field", "undefined"):
                    return (" -> lis les VRAIS champs de la donnée d'entrée et porte les "
                            "valeurs des nœuds précédents via $('Nom').item.json.champ. "
                            "Si c'est une SOURCE filtrée qui renvoie 0 résultat : un filtre "
                            "est faux (identifiant deviné ?) — filtre par la valeur "
                            "TEXTUELLE donnée par le client (nom), n'invente pas d'id.")
                if r["status"] == "config":
                    return (" -> configure RÉELLEMENT ce nœud (opération + champs remplis), "
                            "même si le compte se connecte plus tard. Nouveau document/"
                            "dossier => operation create + vrai nom ; agenda => getAll sur "
                            "'primary' avec bornes du jour ; email => sujet et corps composés "
                            "depuis les données amont.")
                if "HTTP 401" in m or "HTTP 403" in m:
                    return (" -> cette source exige une clé/un compte. Utilise la version "
                            "SANS clé de la même donnée (flux RSS officiel, API publique) "
                            "si elle existe ; sinon garde la source, le client fournira "
                            "la clé.")
                return ""
            feedback = ("\n\n=== L'ESSAI PRÉCÉDENT A ÉCHOUÉ À LA VÉRIFICATION SUR DONNÉES "
                        "RÉELLES ===\nCorrige EXACTEMENT ces problèmes et régénère le "
                        "workflow COMPLET (garde ce qui marchait) :\n"
                        + "\n".join(f"- Étape « {r['node']} » : {r['msg']}{_hint(r)}"
                                    for r in bad))
            feedback += _escalation_directive(bad, _failure_counts)
            # CONVERGENCE : si un échec correspond à une forme couverte par un BLOC PROUVÉ
            # (agrégateur au récap vide...), on donne le code exact à coller. Vu en réel :
            # 3 essais d'affilée sur le même agrégateur sans jamais recevoir le bloc.
            try:
                from code_blocks import feedback_for_defects  # noqa: E402
                feedback += feedback_for_defects(bad)
            except Exception:  # noqa: BLE001
                pass
            log(f"{len(bad)} étape(s) encore sans donnée, on cible et on régénère.")

        if j.get("cancel"):
            if not j.get("error"):
                log("Construction annulée à votre demande.")
                j["error"] = "annulé par l'utilisateur"
            meter.mark("verif")
            meter.mark("fix")
            j["done"] = True
            _finish_job_trace(job, j, "build")
            return

        if best is None:
            j["log"] += "La construction n'a pas abouti après plusieurs essais. Réessayez.\n"
            j["workflow"] = {}
            j["error"] = "La construction n'a pas abouti, réessayez."
            meter.mark("verif"); meter.mark("fix")
            j["done"] = True
            _finish_job_trace(job, j, "build")
            return

        # CANDIDAT FINAL : parmi les candidats verts au build exécutés en réel, on
        # retient celui qui a le moins d'échecs. Cela ne l'autorise PAS à sortir : la
        # passe finale ci-dessous reste l'unique porte de livraison.
        if _gold is not None:
            wf, report, fixes, _lvr, _n_live = _gold
            best = (wf, report, fixes, 0, (0, 0))
            j["live"] = _lvr
            if _n_live:
                log(f"L'exécution réelle signale encore {_n_live} étape(s) en échec — "
                    "listées honnêtement dans le résultat.")
                _byname = {r0.get("node"): r0 for r0 in report}
                # échantillons d'output -> report (OPT-7 jugeait à l'aveugle dans
                # 15/28 cas, out_len=0 : les samples restaient dans le rapport live)
                for _nd in (_lvr or {}).get("nodes") or []:
                    if _nd.get("sample") and _nd.get("node") in _byname:
                        _byname[_nd["node"]]["sample"] = _nd["sample"]
                for _nd in (_lvr or {}).get("nodes") or []:
                    if _nd.get("status") != "error":
                        continue
                    _msg = "exécution réelle : " + (_nd.get("msg") or "")[:120]
                    _tgt = _byname.get(_nd.get("node"))
                    if _tgt is not None:
                        _tgt["status"] = "error"
                        _tgt["msg"] = _msg
                    else:
                        report.append({"node": _nd.get("node"), "status": "error",
                                       "msg": _msg})
        wf, report, fixes, n_bad, _best_score = best
        # OPT-7 — LE JUGE AVANT LA LIVRAISON (mesure banc-25 : 8/39 builds VERTS
        # recalés sur des détails de forme « colonnes exactes, résumé en 5 points,
        # accroche+lien »...). On juge le candidat MAINTENANT ; un échec de forme
        # vaut UNE régénération ciblée sur les exigences fautives, pas une livraison
        # aveugle. _c7 borne à un seul essai.
        if n_bad == 0 and not j.get("_c7"):
            try:
                import sys as _s
                _s.path.insert(0, str(EVAL))
                from validator_client import validate as _vc7
                _lvn = (j.get("live") or {}).get("nodes") or report
                _types7 = {n7.get("name"): (n7.get("type") or "").lower()
                           for n7 in wf.get("nodes") or []}
                _DELIV7 = (".gmail", ".slack", ".telegram", ".googlesheets", ".notion",
                           ".googledocs", ".googledrive", ".emailsend", ".discord")
                _out7 = " | ".join(e7.get("sample", "") for e7 in _lvn
                                   if e7.get("sample")
                                   and _types7.get(e7.get("node"), "").endswith(_DELIV7))[:2500]
                _v7 = _vc7(
                    ask, wf, _lvn, _out7,
                    on_usage=meter.usage("fix", "client_judge")
                )
                j["verdict_client"] = _v7
                try:                # relevé par JUGEMENT (débogage OPT-7 19/07 :
                    with open("/opt/fluxo/logs/opt7_fires.log", "a") as _fj:
                        _fj.write(json.dumps({"t": int(time.time()),
                            "verdict": _v7.get("verdict"),
                            "kos": len([e for e in _v7.get("exigences") or []
                                        if e.get("verdict") == "echec"]),
                            "out_len": len(_out7)}, ensure_ascii=False) + "\n")
                except Exception:  # noqa: BLE001
                    pass
                _kos = [e7["exigence"] for e7 in _v7.get("exigences") or []
                        if e7.get("verdict") == "echec"]
                if _kos and time.time() - t_start < _abs_max - 90:
                    j["_c7"] = True
                    log("Cahier des charges non tenu (" + ", ".join(_kos[:3])
                        + ") — régénération ciblée avant livraison.")
                    try:                       # instrumentation durable (OPT-7 non
                        with open("/opt/fluxo/logs/opt7_fires.log", "a") as _f7:
                            _f7.write(json.dumps({"t": int(time.time()),
                                "kos": _kos[:4]}, ensure_ascii=False) + "\n")
                    except Exception:  # noqa: BLE001
                        pass
                    _fb7 = ("\n\n=== CAHIER DES CHARGES NON TENU (le juge de "
                            "livraison a recalé ce build) ===\nCorrige EXACTEMENT "
                            "ces points, garde tout le reste identique :\n- "
                            + "\n- ".join(_kos[:5]))
                    try:
                        _wf7, _rep7, _fx7 = _build_once(
                            ask, answers, plan, recipes, shape, sources or [],
                            _fb7, log, model, _publish, meter=meter,
                            deadline=deadline, avail=avail,
                            skeleton=skeleton + exigences, preassembled=None,
                            cancelled=lambda: bool(j.get("cancel")),
                            role_policy=effective_policy)
                        if _wf7:
                            _bad7, _ = _exec_split(_rep7)
                            if not _bad7:
                                wf, report, fixes = _wf7, _rep7, _fx7
                                _v7b = _vc7(
                                    ask,
                                    wf,
                                    _rep7,
                                    _out7,
                                    on_usage=meter.usage("fix", "client_judge_retry"),
                                )
                                j["verdict_client"] = _v7b
                                log("Cahier des charges retenté : build conforme adopté.")
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                pass
        # LE DÉTERMINISTE A LE DERNIER MOT : réparations ré-appliquées au candidat FINAL,
        # quel que soit le chemin. Deux contournements RÉELS fermés ici (build #9 livré
        # avec un folder-create) : (a) un build jamais tout-vert en sandbox sautait TOUS
        # les verrous/réparations du bloc « if not bad » ; (b) une étape LLM tardive
        # (remplissage de config, réparation ciblée) peut DÉFAIRE une réparation posée en
        # amont. Idempotent, sans LLM — aucune étape LLM ne s'exécute après cette ligne.
        try:
            if _deterministic_reheal(wf):
                log("Invariants rétablis avant livraison (réparations déterministes "
                    "ré-appliquées sur le candidat final).")
            if _fix_trigger_intent(wf, ask):
                log("Déclencheur manuel converti en planification (demande récurrente).")
            try:
                from idem_fix import fix_sheet_by_title
                if fix_sheet_by_title(wf, f"{ask}\n{answers}"):
                    log("Classeur cité dans la demande : recherche par titre câblée "
                        "(trouvé chez vous au déploiement).")
            except Exception:  # noqa: BLE001
                pass
            _enforce_native_delivery_contracts(wf, ask, answers, log)
            # TEST À BLANC AUTOMATIQUE chez le client connecté (décision 19/07) :
            # ses comptes, ses vraies données, zéro envoi — SES conditionnels se
            # vident, pas seulement ceux couverts par notre banc doré.
            if client_n8n and client_n8n.get("url") and client_n8n.get("key"):
                try:
                    log("Test à blanc sur VOTRE n8n (vos comptes, aucun envoi)...")
                    _dr = _client_dry_run(json.loads(json.dumps(wf)),
                                          client_n8n["url"], client_n8n["key"], ask,
                                          managed_workspace_id=client_n8n.get("workspace_id"))
                    _client_proof = _dr
                    j["dry_run"] = _dr
                    if _dr.get("ok"):
                        log(f"Test à blanc : {len(_dr.get('captures') or [])} envoi(s) "
                            "capturé(s) chez vous — rien n'est parti.")
                        # PREUVE DE TERRAIN (question utilisateur 19/07) : l'exécution
                        # chez le client fait progresser le SYSTÈME — on retient quels
                        # SERVICES ont tourné en vrai et le verdict, JAMAIS ses données
                        # (ni credentials, ni contenus, ni destinataires).
                        try:
                            _svcs = sorted({(n.get("type") or "").split(".")[-1]
                                            for n in wf.get("nodes") or []
                                            if n.get("credentials")})
                            _rec = {"ts": int(time.time()),
                                    "services": _svcs[:10],
                                    "statut": _dr.get("statut"),
                                    "verdict": (_dr.get("verdict_client") or {}).get("verdict"),
                                    "captures": len(_dr.get("captures") or [])}
                            with open(DATA / "field_proofs.jsonl", "a") as _fp:
                                _fp.write(json.dumps(_rec, ensure_ascii=False) + "\n")
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        log("Test à blanc non prouvé : "
                            + str(_dr.get("error") or _dr.get("statut") or "échec")[:160]
                            + ". Livraison bloquée jusqu'à connexion/correction.")
                except Exception:  # noqa: BLE001
                    _client_proof = {"ok": False, "statut": "incident",
                                     "error": "test à blanc client indisponible"}
                    j["dry_run"] = _client_proof
        except Exception:  # noqa: BLE001
            pass
        # PASSE FINALE DE BOUT EN BOUT : toute réparation tardive ci-dessus invalide
        # les anciennes preuves. Le workflow FINAL est donc rejoué entièrement une
        # fois, puis le banc n8n l'exécute à nouveau. Seule cette passe autorise « Prêt ».
        log("Passe finale de bout en bout sur le workflow terminé...")
        _final_local = _chain_verify_repair(
            wf, log, max_fix=0, deadline=min(time.time() + 45, t_start + _abs_max),
            cancelled=lambda: bool(j.get("cancel")),
        )
        if _final_local:
            report = _final_local
        _final_live = _live_gate(wf, log)
        j["live"] = _final_live
        _final_static = _prod_high(wf)
        # Une indisponibilité relevée sur un ancien candidat ne doit pas contaminer
        # un candidat final différent : le rapport de CETTE passe fait autorité.
        if not _final_live.get("activation_refused"):
            j.pop("node_unavailable", None)
        _decision = _assess_delivery(
            report, _final_live, _final_static,
            client_dry_run=(_client_proof if client_n8n else None),
        )
        bad = _decision["hard_errors"]
        keymiss = _decision["confirmations"]
        n_bad = len(bad)
        j["deliverable"] = _decision["deliverable"]
        j["draft_available"] = bool(not j["deliverable"] and wf.get("nodes"))
        j["quality_status"] = "ready" if j["deliverable"] else "draft"
        j["confirmations"] = keymiss
        j["bench_incident"] = _decision["bench_incident"] or None
        j["delivery_metrics"] = {
            "red_nodes": n_bad,
            "delivered_with_red": 0,
            "deliverable": bool(j["deliverable"]),
            "draft_available": bool(j["draft_available"]),
            "bench_incident": bool(_decision["bench_incident"]),
        }
        # Le rapport visible doit refléter les erreurs live/statiques finales, sans
        # doublons. Il sert au diagnostic mais ne transforme jamais la quarantaine en
        # livraison.
        _seen_report = {(x.get("node"), x.get("status"), x.get("msg")) for x in report}
        for issue in bad:
            rec = {"node": issue.get("node") or "workflow", "status": "error",
                   "msg": issue.get("msg") or "erreur finale non résolue"}
            sig = (rec["node"], rec["status"], rec["msg"])
            if sig not in _seen_report:
                report.append(rec)
                _seen_report.add(sig)
        j["exec"] = report
        j["lifecycle"] = _observe_build_lifecycle(job, j, bad)
        if not j["lifecycle"].get("ok"):
            log("Incident de suivi : le verdict final n'a pas pu être versé au "
                "moniteur de cycle de vie.")
        # Aperçu de diagnostic ; le front ne le sauvegarde pas quand ``error`` existe.
        j["workflow"] = wf
        j["modules"] = describe_modules(wf)
        if _decision["bench_incident"]:
            j["gate_off"] = _decision["bench_incident"]
        else:
            j.pop("gate_off", None)

        if j["deliverable"]:
            try:
                # ``guide`` is deterministic. Calling it in process removes the
                # shared-file race and avoids persisting another customer-data copy.
                j["guide"] = build_guide(wf)
            except Exception:  # noqa: BLE001
                j["guide"] = ""
            log("Prêt et vérifié de bout en bout"
                + (" (autorisations à confirmer indiquées)." if keymiss
                   else " : zéro nœud rouge."))
        else:
            j["guide"] = ""
            j["quarantined"] = True
            if _decision["bench_incident"]:
                j["error"] = ("Brouillon disponible, mais certification impossible : "
                              "le banc n8n est indisponible. Téléchargez-le si vous le "
                              "souhaitez ; ne l'activez pas avant une nouvelle vérification.")
            else:
                j["error"] = (f"Brouillon disponible : {n_bad} erreur(s) dure(s) "
                              "restent après les réparations. Le JSON peut être "
                              "téléchargé, mais il n'est pas certifié ni activable "
                              "automatiquement par Fluxo.")
            _user_missing = [x for x in bad if _route_build_issue(x) == "user_value"]
            if _user_missing:
                j["needs_input"] = [{
                    "q": ("Quelle valeur exacte faut-il utiliser pour l'étape « "
                          + str(x.get("node") or "concernée") + " » ?"),
                    "opts": [], "multi": False,
                } for x in _user_missing[:4]]
            if client_n8n and _client_proof is not None \
                    and not _client_proof.get("ok"):
                j.setdefault("needs_input", []).append({
                    "q": ("Connectez ou sélectionnez dans votre n8n les comptes "
                          "indispensables indiqués pour ce workflow, puis relancez "
                          "la construction afin que le test à blanc puisse lire vos "
                          "vraies données."),
                    "opts": [], "multi": False,
                })
            log("🛑 " + j["error"])
        try:
            with open(DATA / "delivery_quality.jsonl", "a") as _dq:
                _dq.write(json.dumps({"ts": int(time.time()),
                                      **j["delivery_metrics"]}) + "\n")
        except Exception:  # noqa: BLE001
            pass
        # ── TÉLÉMÉTRIE CLIENT EXPURGÉE : la promotion globale de builds clients est
        # volontairement désactivée. Un prompt, un workflow ou un message d'erreur
        # métier pourrait contenir emails, URL, IDs, destinataires et contenu privé ;
        # il ne doit jamais devenir le RAG/squelette/leçon d'une autre entreprise.
        # Les outils d'évaluation curés gardent leur voie de promotion séparée.
        try:
            record_client_build_structure(wf, bool(j.get("deliverable")), bad)
            log("Télémétrie structurelle expurgée enregistrée ; aucune donnée client "
                "n'a été promue dans la bibliothèque globale.")
        except Exception:  # noqa: BLE001
            pass
        # BOUCLE DE FEEDBACK (diagnostic) : après chaque build imparfait, le système
        # se ré-auto-diagnostique tout seul -> data/coverage_report.md reste à jour et
        # la prochaine lacune la plus coûteuse est toujours visible, sans qu'un humain
        # lance quoi que ce soit. Déterministe, sans LLM, ne modifie rien de vivant.
        if bad:
            try:
                from coverage import refresh, top_gap  # noqa: E402
                _cov = refresh()
                _g = top_gap(_cov)
                if _g:
                    log(f"Auto-diagnostic : lacune la plus coûteuse = « {_g['label']} » "
                        f"({_g['count']} échecs cumulés). Voir data/coverage_report.md.")
            except Exception:  # noqa: BLE001
                pass
        # crédits VÉRIFICATION = exécution réelle de chaque nœud sur vraie donnée
        meter.verif_nodes(len(wf.get("nodes") or []))
        meter.mark("verif"); meter.mark("fix")
    except Exception as e:  # noqa: BLE001
        j["log"] += f"\nErreur: {e}"
        import traceback as _tb
        print("TRACE BUILD:", _tb.format_exc()[-1200:], flush=True)
        try:
            meter.mark("verif"); meter.mark("fix")
        except Exception:  # noqa: BLE001
            j["costs"] = {"gen": 0, "verif": 0, "fix": 0, "total": 0}
    j["done"] = True
    _finish_job_trace(job, j, "build")


def _repair_from_live(wf: dict, n8n: dict, log, meter=None,
                      deadline: float | None = None, cancelled=None,
                      max_fixes: int = 2) -> dict:
    """Branche la dernière EXÉCUTION RÉELLE n8n sur la réparation : lit le vrai run,
    route chaque node en erreur, credential -> à connecter (action utilisateur) ;
    config/structure -> correction proposée depuis l'erreur réelle. On ne déclenche
    rien ; on ne peut pas ré-exécuter dans n8n, donc les fix config sont 'à revérifier'."""
    lv = n8n_latest_execution(n8n.get("url", ""), n8n.get("key", ""), n8n.get("id", ""))
    if not lv.get("ok") or not lv.get("ran"):
        return {"ran": bool(lv.get("ran")), "nodes": [],
                "msg": lv.get("msg") or lv.get("error") or ""}
    byname = {nd.get("name"): nd for nd in wf.get("nodes") or []}
    out = []
    fixes = 0
    for nd in lv.get("nodes", []):
        if cancelled and cancelled():
            break
        if deadline and time.time() >= deadline:
            break
        if nd.get("status") != "error":
            continue
        name, msg = nd.get("node"), nd.get("msg", "")
        if _is_credential_error(msg):
            out.append({"node": name, "status": "needs_account",
                        "msg": "compte à connecter dans n8n pour cette étape, puis relancez"})
            continue
        node = byname.get(name)
        if node is None:
            out.append({"node": name or "workflow", "status": "todo",
                        "msg": f"à revoir : {msg[:110]}"})
            continue
        if fixes >= max(0, int(max_fixes)):
            out.append({"node": name, "status": "todo",
                        "msg": "plafond de corrections atteint, à revoir"})
            continue
        newp = _llm_fix_node(
            node,
            msg,
            on_usage=(meter.usage("fix", "live_node_repair") if meter else None),
            should_cancel=cancelled,
        )
        if newp and newp != (node.get("parameters") or {}):
            node["parameters"] = newp
            fixes += 1
            out.append({"node": name, "status": "proposed",
                        "msg": f"correction proposée d'après l'erreur n8n « {msg[:70]} » "
                               f", relancez dans n8n pour confirmer"})
            log(f"Étape « {name} » : correction de config proposée d'après l'erreur réelle.")
        else:
            out.append({"node": name, "status": "todo", "msg": f"à revoir : {msg[:110]}"})
    return {"ran": True, "nodes": out, "failing_node": lv.get("failing_node")}


def run_repair(job: str, wf: dict, sources: list, n8n: dict | None = None) -> None:
    """Rejoue le pipeline auto-soignant sur un workflow EXISTANT (importé du n8n du
    client, ou déjà construit) : structure -> auto-URL -> micro-exec + réparation
    sur données réelles. Si `n8n` (url/key/id) est fourni, branche AUSSI la dernière
    exécution réelle : erreurs credential -> à connecter ; config -> fix proposé.
    C'est le « faire le reste après » : appelable À LA DEMANDE, après connexion."""
    j = JOBS[job]
    _begin_job_trace(job, "repair")
    meter = BuildMeter(j, base_credits=0)
    deadline = time.time() + _bounded_env_int(
        "FLUXO_REPAIR_DEADLINE_SECONDS", 120, 10, 240
    )

    def log(message):
        j["log"] += message + "\n"

    def cancelled() -> bool:
        if j.get("cancel"):
            return True
        if time.time() >= deadline:
            j["cancel"] = True
            j.setdefault("error", "temps imparti atteint")
            log("Temps imparti atteint : aucune nouvelle correction n'est lancée.")
            return True
        return False

    context = {
        "state": j,
        "meter": meter,
        "phase": "fix",
        "role": "repair",
        "deadline": deadline,
        "max_calls": _bounded_env_int("FLUXO_REPAIR_LLM_MAX_CALLS", 6, 1, 12),
        "max_attempts": _bounded_env_int(
            "FLUXO_REPAIR_PROVIDER_ATTEMPTS", 1, 1, 2
        ),
        "calls": 0,
    }
    previous = getattr(_LLM_CALL_CONTEXT, "value", None)
    had_previous = hasattr(_LLM_CALL_CONTEXT, "value")
    _LLM_CALL_CONTEXT.value = context
    exec_report: list[dict] = []
    try:
        if not wf.get("nodes"):
            log("Aucune automatisation à réparer.")
            j["error"] = "Workflow vide."
        else:
            if cancelled():
                j["workflow"] = copy.deepcopy(wf)
                j["modules"] = describe_modules(wf)
                return
            log("Vérification structurelle...")
            wf, fixes = repair(wf, validate(wf, _catalog()))
            nfill = _autofill_urls(wf, sources or [])
            if nfill:
                log(f"{nfill} adresse(s) de source rétablie(s) depuis la vérification.")
            nbadurl = _clear_malformed_http_origins(wf)
            if nbadurl:
                log(f"{nbadurl} URL(s) sans domaine retirée(s) : le domaine du compte "
                    "sera demandé, jamais inventé.")
            nofgl = _fix_ofgl_urls(wf)
            if nofgl:
                log(f"{nofgl} appel(s) OFGL corrigé(s) (dataset et syntaxe refine).")
            nctx = _carry_context(wf)
            if nctx:
                log(f"{nctx} référence(s) réparée(s) : valeur portée depuis le node "
                    "source (contexte).")
            if _apply_traced_fix(wf, _fix_canonical_field_refs,
                                 "dataflow_canonical_field"):
                log("Contrat de données réparé : référence alignée sur le champ amont prouvé.")
            if _apply_traced_fix(wf, _fix_unmerged_code_inputs,
                                 "dataflow_unmerged_inputs"):
                log("Flux multi-sources réparé : Merge append ajouté avant l'agrégateur.")
            nrss = _fix_rss_httprequest(wf)
            if nrss:
                log(f"{nrss} flux RSS branché(s) correctement "
                    "(rssFeedRead au lieu de httpRequest).")

            # Si n8n est connecté, la lecture reste bornée par le même délai. Aucun
            # appel fournisseur ne part une fois le délai ou le budget atteint.
            seed = None
            if not cancelled() and n8n and n8n.get("url") and n8n.get("id"):
                seed = n8n_run_outputs(n8n["url"], n8n.get("key", ""), n8n["id"])
                if seed:
                    log(f"Sorties réelles du dernier run n8n récupérées ({len(seed)} "
                        "étapes), complétion des étapes après vos comptes.")
            if not cancelled():
                log("Exécution du workflow complet sur données réelles + réparation...")
                exec_report = _chain_verify_repair(
                    wf,
                    log,
                    max_fix=_bounded_env_int("FLUXO_REPAIR_MAX_PASSES", 6, 1, 12),
                    seed=seed,
                    meter=meter,
                    deadline=deadline,
                    cancelled=cancelled,
                )
            j["exec"] = exec_report
            if not cancelled() and n8n and n8n.get("url") and n8n.get("id"):
                log("Lecture de la dernière exécution réelle dans votre n8n...")
                j["live"] = _repair_from_live(
                    wf,
                    n8n,
                    log,
                    meter=meter,
                    deadline=deadline,
                    cancelled=cancelled,
                    max_fixes=_bounded_env_int("FLUXO_REPAIR_LIVE_FIXES", 2, 0, 4),
                )
            j["workflow"] = wf
            j["modules"] = describe_modules(wf)
            try:
                j["guide"] = build_guide(wf)
            except Exception:  # noqa: BLE001
                j["guide"] = ""
            n_ok = sum(1 for row in exec_report if row.get("status") == "ok")
            n_bad = sum(1 for row in exec_report
                        if row.get("status") in ("crash", "empty", "undefined"))
            log(f"Terminé. {len(fixes)} correction(s) de structure, {n_ok} étape(s) "
                "validée(s) sur données réelles"
                + (f", {n_bad} à revoir." if n_bad else "."))
    except Exception as exc:  # noqa: BLE001
        j["log"] += f"\nErreur: {exc}"
        import traceback as _tb
        print("TRACE BUILD:", _tb.format_exc()[-1200:], flush=True)
    finally:
        if had_previous:
            _LLM_CALL_CONTEXT.value = previous
        else:
            try:
                del _LLM_CALL_CONTEXT.value
            except AttributeError:
                pass
        meter.verif_nodes(len(exec_report))
        meter.mark("gen")
        meter.mark("verif")
        meter.mark("fix")
        j["done"] = True
        _finish_job_trace(job, j, "repair")


def _preserve_untouched_values(base_wf: dict, wf: dict, instruction: str,
                               answers: str, log=lambda m: None) -> int:
    """RÈGLE DU DELTA (rapport Léo 22/07, point 3) : la régénération de modification
    PERD parfois des valeurs de nœuds NON concernés (email effacé ou réinventé,
    destinations existantes écrasées). Pour chaque nœud du nouveau workflow qui existe
    dans la base (même nom, même type), toute valeur critique divergente est RESTAURÉE
    depuis la base — SAUF si la nouvelle valeur figure dans l'instruction ou les
    réponses (changement explicitement voulu). Déterministe, 0 LLM."""
    txt = f"{instruction or ''}\n{answers or ''}".lower()
    base_by = {(n.get("name"), (n.get("type") or "").lower()): n
               for n in base_wf.get("nodes") or []}
    _KEYS = ("sendTo", "toEmail", "to", "chatId", "channelId", "documentId",
             "sheetName", "channel", "url")
    fixed = 0
    for n in wf.get("nodes") or []:
        b = base_by.get((n.get("name"), (n.get("type") or "").lower()))
        if not b:
            continue
        bp = b.get("parameters") or {}
        np_ = n.setdefault("parameters", {})
        for k in _KEYS:
            if k not in bp:
                continue
            bv, nv = bp.get(k), np_.get(k)
            bs = str(bv.get("value") if isinstance(bv, dict) else bv or "").strip()
            ns = str(nv.get("value") if isinstance(nv, dict) else nv or "").strip()
            if not bs or bs == ns:
                continue
            if ns and ns.lower() in txt:
                continue          # nouvelle valeur citée par le client : voulue
            np_[k] = json.loads(json.dumps(bv))
            fixed += 1
            log(f"« {n.get('name')} » : {k} restauré depuis l'existant "
                "(non concerné par la modification).")
    return fixed


def _modify_once(base_wf: dict, instruction: str, answers: str, diag_txt: str,
                 feedback: str, log, model: str = FLASH, meter=None,
                 deadline: float | None = None) -> tuple[dict, list, int]:
    """UN cycle de modification : génération -> réparations déterministes -> exécution
    sur vraies données. Renvoie (wf, exec_report, nb_fixes). wf={} si inexploitable."""
    ans_txt = (answers or "").strip() or \
        "(aucune valeur fournie, laisse VIDE tout champ opérationnel inconnu)"
    prompt = (f"{_MODIFY_SYS}\n\n{_KNOW}\n\n=== WORKFLOW EXISTANT ===\n"
              f"{json.dumps(base_wf, ensure_ascii=False)[:14000]}\n\n"
              f"=== PROBLÈMES DÉTECTÉS (corrige-les aussi si pertinent) ===\n"
              f"{diag_txt}\n\n=== RÉPONSES DU CLIENT (valeurs à utiliser) ===\n"
              f"{ans_txt}\n\n=== MODIFICATION DEMANDÉE ===\n{instruction}{feedback}\n\n"
              f"Renvoie UNIQUEMENT le workflow JSON complet modifié.")
    raw = _gen_capped(prompt, model,
                      on_usage=(meter.usage("gen", "modification_generation")
                                if meter else None), cap=450,
                      on_tick=(meter.live_gen if meter else None))
    wf = extract_json(raw)
    if (not wf or not wf.get("nodes")) and raw:
        wf = _repair_invalid_workflow_json(raw, log, meter)
    if not wf or not wf.get("nodes"):
        return {}, [], 0
    if meter:
        meter.mark("gen")
    wf, fixes = repair(wf, validate(wf, _catalog()))
    if _fix_ofgl_urls(wf):
        log("Appel(s) OFGL corrigé(s) après modification.")
    if _fill_ofgl_years(wf):
        log("Appel(s) OFGL d'autre(s) année(s) complété(s) après modification.")
    if _carry_context(wf):
        log("Référence(s) de contexte réparée(s) après modification.")
    _fix_rss_httprequest(wf)
    _enforce_user_values(wf, instruction, answers, log)   # vos valeurs font loi
    _preserve_untouched_values(base_wf, wf, instruction, answers, log)  # delta 22/07
    _fix_filter_options(wf)
    _fix_switch_rules_schema(wf)
    _fix_drive_defaults(wf)
    _fix_missing_sibling_credential(wf)
    _fix_flaky_http_retry(wf)
    _fix_structural_dedup(wf)
    _fix_malformed_idem_search(wf)
    _fix_read_masquerade(wf)
    _apply_traced_fix(wf, _fix_canonical_field_refs, "dataflow_canonical_field")
    _apply_traced_fix(wf, _fix_unmerged_code_inputs, "dataflow_unmerged_inputs")
    _fix_broken_aggregator(wf)
    _fix_input_item_mode(wf)
    _fix_return_shape(wf)
    _fix_gemini_pdf_binary_input(wf)
    _fix_unprotected_code_reference(wf)
    _fix_idempotent_storage(wf)
    _fix_merge_recombine(wf)
    _fix_sheets_append(wf)
    _fix_stale_year(wf)
    if _fix_expression_prefix(wf):
        log("Expression(s) préfixée(s) '=' (correction n8n).")
    report = _chain_verify_repair(wf, log, meter=meter, deadline=deadline)
    gaps = _config_gaps(wf, f"{instruction} {answers}")
    if gaps:
        log(f"{len(gaps)} configuration(s) incomplète(s) : remplissage ciblé...")
        grace = (deadline + 60) if deadline else None
        _, code_changed = _fill_config_gaps(wf, gaps, instruction, "", log, meter, grace)
        if code_changed:
            report = _chain_verify_repair(wf, log, meter=meter, deadline=grace)
        gaps = _config_gaps(wf, f"{instruction} {answers}")
    return wf, report + gaps, len(fixes)


def run_modify(job: str, base_wf: dict, instruction: str, answers: str = "") -> None:
    """Modifie un workflow existant AVEC la même boucle de fiabilité que la création :
    génère la modif -> exécute sur vraies données -> tant qu'un échec n'est pas une clé
    manquante, régénère en ciblant l'erreur, jusqu'au tout-vert. On garde le meilleur, et
    en cas d'échec total on restitue l'existant INCHANGÉ (jamais un workflow cassé/vide)."""
    j = JOBS[job]
    _begin_job_trace(job, "modify")
    def log(m): j["log"] += m + "\n"
    try:
        log("Application de la modification...")
        diag = diagnose(base_wf)
        diag_txt = "\n".join(f"- {d['text']}" for d in diag) or "(rien de bloquant)"

        MAX_LOOPS = len(BUILD_LADDER)   # même cascade que la création : Flash, Flash, Sonnet, Opus
        best = None      # (wf, report, fixes, n_bad)
        feedback = ""
        _MNAME = {FLASH: "rapide", SONNET: "renforcé (Sonnet)", OPUS: "maximal (Opus)",
                  K27_CODE: "renforcé (Kimi Code)", K25: "renforcé (Kimi 2.5)", GLM: "renforcé (GLM-5.2)", KIMI_K3: "maximal (Kimi K3)"}
        meter = BuildMeter(j)
        BUILD_BUDGET_S = 150
        t_start = time.time()
        deadline = t_start + BUILD_BUDGET_S
        for loop in range(MAX_LOOPS):
            model = BUILD_LADDER[loop]
            if loop > 0 and best is not None \
                    and time.time() - t_start > BUILD_BUDGET_S * 0.6:
                log("Temps imparti : on garde la meilleure modification obtenue.")
                break
            if loop and model != BUILD_LADDER[loop - 1]:
                log(f"Cas difficile : on passe à un modèle {_MNAME.get(model, '')} pour la modif...")
                j["escalated"] = _MNAME.get(model, model)
                meter.set_model(model)
            elif loop:
                log(f"Vérification non concluante, nouvelle passe ({loop + 1})...")
            wf, report, fixes = _modify_once(base_wf, instruction, answers,
                                             diag_txt, feedback, log, model,
                                             meter=meter, deadline=deadline)
            if not wf:
                continue
            bad, keymiss = _exec_split(report)
            if best is None or len(bad) < best[3]:
                best = (wf, report, fixes, len(bad))
            if not bad:
                log("Modification vérifiée : le traitement produit des données."
                    + (" Comptes à connecter signalés." if keymiss else ""))
                break
            def _hint(r):
                m = (r.get("msg") or "")
                if r["status"] == "error" and ("HTTP 0" in m or "illisible" in m):
                    return " -> URL vide/injoignable, mets une vraie URL d'API fonctionnelle."
                if r["status"] in ("empty", "empty_field", "undefined"):
                    return " -> lis les vrais champs, porte via $('Nom').item.json.champ."
                if r["status"] == "config":
                    return (" -> configure ce nœud complètement (opération + champs), "
                            "le compte peut se connecter plus tard mais pas la config.")
                return ""
            feedback = ("\n\n=== LA MODIFICATION PRÉCÉDENTE A ÉCHOUÉ À LA VÉRIFICATION "
                        "SUR DONNÉES RÉELLES ===\nCorrige EXACTEMENT ces problèmes en "
                        "gardant le reste intact :\n"
                        + "\n".join(f"- Étape « {r['node']} » : {r['msg']}{_hint(r)}"
                                    for r in bad))

        if j.get("cancel"):
            if not j.get("error"):
                log("Construction annulée à votre demande.")
                j["error"] = "annulé par l'utilisateur"
            meter.mark("verif")
            meter.mark("fix")
            j["done"] = True
            _finish_job_trace(job, j, "modify")
            return

        if best is None:
            log("Modification inexploitable, automatisation inchangée, réessayez.")
            j["workflow"] = base_wf
            j["modules"] = describe_modules(base_wf)
            j["changes"] = []
            j["error"] = ("La modification n'a pas pu être appliquée. "
                          "Votre automatisation n'a pas été touchée.")
            meter.mark("verif"); meter.mark("fix")
            j["done"] = True
            _finish_job_trace(job, j, "modify")
            return

        wf, report, fixes, n_bad = best
        j["exec"] = report
        j["changes"] = diff_workflows(base_wf, wf) or \
            ["Aucun champ visible n'a changé (ajustement interne uniquement)."]
        j["workflow"] = wf
        j["modules"] = describe_modules(wf)
        try:
            j["guide"] = build_guide(wf)
        except Exception:  # noqa: BLE001
            j["guide"] = ""
        log("Modification appliquée et vérifiée." if not n_bad
            else f"Modification appliquée. {n_bad} étape(s) restent à revoir, signalées.")
        meter.verif_nodes(len(wf.get("nodes") or []))
        meter.mark("verif"); meter.mark("fix")
    except Exception as e:  # noqa: BLE001
        j["log"] += f"Erreur: {e}\n"
        try:
            meter.mark("verif"); meter.mark("fix")
        except Exception:  # noqa: BLE001
            j["costs"] = {"gen": 0, "verif": 0, "fix": 0, "total": 0}
    j["done"] = True
    _finish_job_trace(job, j, "modify")


_JOB_STATUS_FIELDS = (
    "log", "done", "costs", "workflow", "modules", "guide", "changes",
    "error", "exec", "live", "escalated", "preview", "verdict_client",
    "dry_run", "policy", "deliverable", "draft_available", "quality_status",
    "quarantined", "confirmations", "bench_incident", "needs_input",
    "delivery_metrics", "gate_off", "node_unavailable", "difficulty",
    "runtime_plan", "runtime_kind", "managed_automation", "managed_execution",
    "managed_stage", "candidate_catalog_ready", "capability_diagnostic_code",
    "required_apps", "certified_operations", "candidate_actions",
    "missing_capabilities", "missing_connections", "managed_failure_category",
    "certification_actions", "managed_plan_issues",
    "planning_attempts", "repair_count", "managed_plan_fallback",
    "managed_plan_path",
    "benchmark_sandbox_complete",
    "mini_software",
    "lifecycle", "billing_status",
    "credit_usage", "credit_exhausted", "credit_overrun", "billing_incident",
)


def _workspace_job(job_id: str, workspace_id: str) -> dict | None:
    """Return a job only when it belongs to the current server workspace."""
    job = JOBS.get(str(job_id or ""))
    if job is None or job.get("workspace_id") != str(workspace_id):
        return None
    return job


def _job_status_payload(job: dict) -> dict:
    """Return the public, serializable state consumed by the build screen.

    Draft markers belong to the UI contract: without them a completed quarantined
    workflow remains stuck on the construction screen even though its JSON exists.
    """
    return {key: job.get(key) for key in _JOB_STATUS_FIELDS}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, obj, ctype="application/json", code=200, headers=None):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(str(name), str(value))
        self.end_headers()
        self.wfile.write(body)

    def _session(self):
        """Resolve the HttpOnly Fluxo session; never read browser localStorage."""
        from http.cookies import SimpleCookie
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            session = cookies.get(SESSION_COOKIE)
            return current_session(session.value if session else "")
        except Exception:  # noqa: BLE001
            return None

    def _is_local_request(self) -> bool:
        """Allow first pilot registration only on the directly local server."""
        host = (self.headers.get("Host") or "").split(":", 1)[0].lower()
        return host in {"localhost", "127.0.0.1", "::1"}

    def _is_local_benchmark_request(self) -> bool:
        """Require both a loopback Host and a loopback TCP peer for test mode."""
        if not self._is_local_request():
            return False
        try:
            return ipaddress.ip_address(str(self.client_address[0])).is_loopback
        except (AttributeError, IndexError, TypeError, ValueError):
            return False

    def _client_ip(self) -> str:
        """Return the single, validated rate-limit identity for this request."""
        return _safe_client_ip(
            self.client_address[0], self.headers.get("X-Forwarded-For")
        )

    @staticmethod
    def _auth_config() -> dict:
        """Expose only the public Google client ID required by Google Identity."""
        return {"google_client_id": str(os.environ.get("FLUXO_OAUTH_GOOGLE_CLIENT_ID") or "")}

    def _reserve_job_or_error(self, job: str, workspace_id: str, kind: str) -> dict | None:
        """Reserve a job budget or emit the stable HTTP billing contract."""
        try:
            return _reserve_job_budget(job, workspace_id, kind)
        except InsufficientCredits:
            try:
                status = credit_status(workspace_id)
            except BillingError:
                status = None
            payload = {
                "ok": False,
                "error": "credits_insuffisants",
                "message": "Crédits insuffisants pour lancer cette opération.",
            }
            if status is not None:
                payload["credits"] = status
            self._send(payload, code=402, headers={"Cache-Control": "no-store"})
        except BillingError:
            self._send({"error": "comptabilisation des crédits indisponible",
                        "code": "billing_unavailable"},
                       code=503, headers={"Cache-Control": "no-store"})
        return None

    def _paid_llm_or_error(self, workspace_id: str, route: str, operation):
        """Execute a synchronous paid route or emit the stable billing failure."""
        try:
            result, state = _run_metered_llm_request(workspace_id, route, operation)
            if isinstance(result, dict):
                # Keep the browser display consistent with the authoritative ledger
                # immediately after every synchronous paid operation.  Never expose
                # the reservation ID, internal budget or workspace identifier.
                result = dict(result)
                result["billing_status"] = state.get("billing_status")
            return True, result
        except InsufficientCredits:
            try:
                status = credit_status(workspace_id)
            except BillingError:
                status = None
            payload = {
                "ok": False,
                "error": "credits_insuffisants",
                "message": "Crédits insuffisants pour lancer cette opération.",
            }
            if status is not None:
                payload["credits"] = status
            self._send(payload, code=402, headers={"Cache-Control": "no-store"})
        except BillingError:
            self._send({"error": "comptabilisation des crédits indisponible",
                        "code": "billing_unavailable"},
                       code=503, headers={"Cache-Control": "no-store"})
        return False, None

    def _redirect(self, location: str) -> None:
        """Redirect only to the fixed Google consent endpoint created by the server."""
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _oauth_page(self, title: str, detail: str, code: int = 200) -> None:
        """Return a token-free callback result suitable for the provider browser tab."""
        import html
        body = (
            "<!doctype html><html lang='fr'><meta charset='utf-8'>"
            f"<title>{html.escape(title)}</title>"
            "<main style='font-family:system-ui;max-width:620px;margin:70px auto;padding:24px'>"
            f"<h1>{html.escape(title)}</h1><p>{html.escape(detail)}</p>"
            "<p>Vous pouvez fermer cette fenêtre et revenir dans Fluxo.</p></main></html>"
        ).encode("utf-8")
        self._send(body, "text/html; charset=utf-8", code)

    def do_GET(self):
        import urllib.parse
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path == "/api/auth/config":
            self._send(self._auth_config())
            return
        if path == "/api/auth/me":
            session = self._session()
            self._send({"authenticated": bool(session), "account": session})
            return
        if path == "/api/auth/google/start":
            try:
                self._redirect(begin_google_login())
            except OAuthConfigurationError as exc:
                self._oauth_page("Connexion Google indisponible", str(exc), 503)
            return
        if path == "/api/credits":
            session = self._session()
            if not session:
                self._send({"error": "connexion Fluxo requise"}, code=401,
                           headers={"Cache-Control": "no-store"})
                return
            try:
                status = credit_status(session["workspace_id"])
            except BillingError:
                self._send({"error": "comptabilisation des crédits indisponible"},
                           code=503, headers={"Cache-Control": "no-store"})
            else:
                self._send({"ok": True, "credits": status},
                           headers={"Cache-Control": "no-store"})
            return
        if path == "/api/oauth/google/start":
            session = self._session()
            if not session:
                self._oauth_page("Connexion Fluxo requise",
                                 "Connectez-vous à Fluxo avant de connecter Google.", 401)
                return
            try:
                self._redirect(begin_google_workspace_connection(session["workspace_id"]))
            except OAuthConfigurationError as exc:
                self._oauth_page("Connexion Google indisponible", str(exc), 503)
            return
        if path == "/api/oauth/google/callback":
            query = {key: values[0] for key, values in
                     urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}
            owner = google_callback_owner(query)
            if owner == "login":
                try:
                    credential = complete_google_login(query)
                    token, _account = login_google(
                        credential, local_request=self._is_local_request(),
                    )
                except (OAuthConfigurationError, IdentityError) as exc:
                    self._oauth_page("Connexion Fluxo non terminée", str(exc), 400)
                else:
                    self.send_response(302)
                    self.send_header("Location", "/projets.html")
                    self.send_header(
                        "Set-Cookie",
                        session_cookie(token, secure=not self._is_local_request()),
                    )
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                return
            session = self._session()
            if not session:
                self._oauth_page(
                    "Connexion Fluxo requise",
                    "Reconnectez-vous à Fluxo puis recommencez la connexion Google.",
                    401,
                )
                return
            try:
                complete_google_workspace_connection(
                    query, expected_workspace_id=session["workspace_id"]
                )
            except OAuthConfigurationError as exc:
                self._oauth_page("Connexion Google non terminée", str(exc), 400)
            else:
                self._oauth_page("Compte Google connecté", "La connexion a été chiffrée et liée à votre espace Fluxo.")
            return
        if path == "/":
            path = "/index.html"
        f = _static_file(path)
        if f is not None:
            ct = ("text/html" if f.suffix == ".html" else
                  "text/css" if f.suffix == ".css" else
                  "application/javascript" if f.suffix == ".js" else "text/plain")
            self._send(f.read_bytes(), ct + "; charset=utf-8")
        else:
            self._send(b"Not found", "text/plain", 404)

    def _handle_transcribe(self, n):
        """Dictée vocale : audio brut -> Whisper -> {"ok":true,"text":…}. Appel payant,
        protégé par le ledger et le rate-limit. ``lang`` est lu dans ``?lang=fr``."""
        session = self._session()
        if not session:
            self._send({"ok": False, "error": "connexion Fluxo requise"}, code=401)
            return
        audio = self.rfile.read(n) if n else b""
        ok, msg = _rate_check(self._client_ip())
        if not ok:
            self._send({"ok": False, "error": msg}, code=429)
            return
        if not audio:
            self._send({"ok": False, "error": "corps audio vide"}, code=400)
            return
        import urllib.parse
        q = urllib.parse.parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
        lang = "".join(c for c in (q.get("lang", ["fr"])[0] or "fr")[:5]
                       if c.isalnum()) or "fr"
        reservation = _new_job_id("transcribe")
        billing = self._reserve_job_or_error(
            reservation, session["workspace_id"], "request"
        )
        if billing is None:
            return
        state = {
            "workspace_id": session["workspace_id"],
            "credit_reservation_id": reservation,
            "credit_budget": billing["credit_budget"],
            "billing_status": billing["billing_status"],
            "costs": {"total": 0},
        }
        provider_available = bool(
            os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_API_KEY")
        )
        try:
            text, err = _transcribe(audio, self.headers.get("Content-Type", ""), lang)
            if provider_available:
                state["costs"]["total"] = _bounded_env_int(
                    "FLUXO_TRANSCRIBE_CREDITS", 20, 1,
                    max(1, int(state["credit_budget"])),
                )
        finally:
            _settle_job_credits(state)
        public_billing = state.get("billing_status")
        if err:
            self._send({"ok": False, "error": err,
                        "billing_status": public_billing}, code=502)
        else:
            self._send({"ok": True, "text": text,
                        "billing_status": public_billing})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY_BYTES:               # corps énorme = abus (tokens = argent)
            self._send({"error": "Requête trop volumineuse."}, code=413)
            return
        # /api/transcribe : le corps est de l'AUDIO BRUT (webm/opus ou mp4), PAS du JSON.
        # Traité AVANT json.loads, sinon le parse échoue sur des octets binaires.
        if self.path.split("?")[0] == "/api/transcribe":
            self._handle_transcribe(n)
            return
        raw_body = self.rfile.read(n) or b"{}"
        request_path = self.path.split("?", 1)[0]
        if request_path.startswith("/api/webhooks/fluxo/"):
            try:
                webhook_id = request_path.rsplit("/", 1)[-1]
                secret = str(self.headers.get("X-Fluxo-Webhook-Secret") or "")
                message_id = str(self.headers.get("X-Fluxo-Message-Id") or "")
                payload = json.loads(raw_body)
                if not isinstance(payload, dict):
                    raise ValueError("payload invalide")
                accepted = _automation_store().enqueue_public_webhook(
                    webhook_id, secret, message_id=message_id, payload=payload,
                )
            except (LookupError, ValueError, json.JSONDecodeError, AutomationStoreError):
                self._send({"ok": False, "error": "webhook refusé"}, code=401,
                           headers={"Cache-Control": "no-store"})
                return
            self._send({"ok": True, "accepted": bool(accepted.get("accepted")),
                        "duplicate": bool(accepted.get("duplicate"))},
                       headers={"Cache-Control": "no-store"})
            return
        if self.path.split("?")[0] == "/api/webhooks/composio":
            try:
                event = verify_composio_event(
                    raw_body, dict(self.headers.items()),
                    str(os.environ.get("COMPOSIO_WEBHOOK_SECRET") or ""),
                )
                ManagedTriggerCatalog().require_slug(event["trigger_slug"])
                accepted = _automation_store().enqueue_graph_event(
                    message_id=event["message_id"], trigger_id=event["trigger_id"],
                    trigger_slug=event["trigger_slug"], payload=event["data"],
                )
            except ManagedWebhookError:
                self._send({"ok": False, "error": "webhook refusé"}, code=401,
                           headers={"Cache-Control": "no-store"})
                return
            except (ManagedTriggerError, LookupError, AutomationStoreError):
                # A valid project webhook can refer to a removed/paused Fluxo graph.
                # Acknowledge it without leaking whether a tenant binding exists.
                self._send({"ok": True, "accepted": False},
                           headers={"Cache-Control": "no-store"})
                return
            self._send({"ok": True, "accepted": bool(accepted.get("accepted")),
                        "duplicate": bool(accepted.get("duplicate"))},
                       headers={"Cache-Control": "no-store"})
            return
        body = json.loads(raw_body)
        p = self.path
        # Toutes les routes métier sont privées.  Avant cette garde, un simple
        # appel HTTP public pouvait dépenser des modèles ou piloter n8n.
        public_routes = {"/api/auth/google", "/api/auth/logout"}
        session = None
        if p not in public_routes:
            session = self._session()
            if not session:
                self._send({"error": "connexion Fluxo requise"}, code=401)
                return
        # GARDE ANTI-ABUS : limite les endpoints qui coûtent un appel LLM
        if p in _EXPENSIVE:
            ok, msg = _rate_check(self._client_ip())
            if not ok:
                self._send({"error": msg}, code=429)
                return
        try:
            if p == "/api/auth/google":
                token, account = login_google(
                    str(body.get("credential") or ""), local_request=self._is_local_request()
                )
                self._send({"ok": True, "account": account}, headers={
                    "Set-Cookie": session_cookie(token, secure=not self._is_local_request()), "Cache-Control": "no-store",
                })
            elif p == "/api/auth/logout":
                from http.cookies import SimpleCookie
                cookies = SimpleCookie(self.headers.get("Cookie", ""))
                session = cookies.get(SESSION_COOKIE)
                logout(session.value if session else "")
                self._send({"ok": True}, headers={
                    "Set-Cookie": expired_session_cookie(secure=not self._is_local_request())
                })
            elif p == "/api/profile":
                self._send({"questions": PROFILE_QUESTIONS})
            elif p == "/api/oauth/status":
                self._send(public_oauth_status(workspace_id=session["workspace_id"]))
            elif p == "/api/integrations/status":
                statuses = _managed_auth_statuses()
                self._send({
                    "providers": statuses,
                    "default_provider": _default_managed_auth_provider(statuses),
                    "pilot_apps": list(PILOT_APPS),
                }, headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/recommended":
                status = next(
                    (item for item in _managed_auth_statuses()
                     if item["provider"] == "composio"),
                    None,
                )
                if status is None or status.get("ready") is not True:
                    self._send({"error": "ce coffre d’intégrations n’est pas configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                try:
                    apps = _guided_composio_connections(session["workspace_id"])
                except Exception:  # noqa: BLE001 - never reflect provider account bodies
                    self._send({"error": "applications recommandées momentanément indisponibles"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"provider": "composio", "apps": apps},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/oauth-catalog":
                status = next(
                    (item for item in _managed_auth_statuses()
                     if item["provider"] == "composio"),
                    None,
                )
                if status is None or status.get("ready") is not True:
                    self._send({"error": "ce coffre d’intégrations n’est pas configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                if not _integration_rate_check(session["workspace_id"], "oauth_catalog"):
                    self._send({"error": "catalogue OAuth temporairement limité, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                try:
                    provider = _managed_auth_provider("composio")
                    page = provider.list_managed_oauth_apps(
                        cursor=str(body.get("cursor") or ""), limit=60,
                    )
                    raw_accounts = provider.list_accounts(session["workspace_id"])
                    healthy_counts: dict[str, int] = {}
                    for raw in raw_accounts:
                        if not isinstance(raw, dict):
                            continue
                        public = public_account("composio", raw)
                        if public is None or public.get("healthy") is not True:
                            continue
                        app_name = str(public.get("app") or "")
                        healthy_counts[app_name] = healthy_counts.get(app_name, 0) + 1
                    apps = []
                    for row in page.get("apps", []):
                        if not isinstance(row, dict) or row.get("auth_mode") != "oauth":
                            continue
                        item = dict(row)
                        count = healthy_counts.get(str(item.get("app") or ""), 0)
                        item["connected"] = count == 1
                        item["ambiguous"] = count > 1
                        apps.append(item)
                except (AttributeError, ComposioAPIError, ValueError):
                    self._send({"error": "catalogue OAuth momentanément indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({
                    "provider": "composio", "apps": apps,
                    "next_cursor": page.get("next_cursor"),
                    "catalog_scope": "managed_oauth_only",
                }, headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/apps":
                try:
                    provider_id = provider_name(body.get("provider"))
                except ValueError as exc:
                    self._send({"error": str(exc)}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                if provider_id != "composio":
                    self._send({
                        "provider": provider_id,
                        "apps": [{"app": app, "label": app.replace("_", " ").title()}
                                 for app in PILOT_APPS],
                        "catalog_scope": "pilot",
                    }, headers={"Cache-Control": "no-store"})
                    return
                try:
                    provider = _managed_auth_provider(provider_id)
                    search = str(body.get("search") or "")
                    apps = provider.list_apps(search, limit=100)
                    # The provider search is usage-ranked and occasionally
                    # fuzzy (for example "Trello" used to return Docnify).
                    # Add exact reviewed connection targets without turning
                    # them into execution permissions.
                    normalized_search = re.sub(
                        r"[^a-z0-9]+", "_", search.strip().lower(),
                    ).strip("_")
                    exact_apps = list(_FEATURED_COMPOSIO_CONNECT_APPS) \
                        if not normalized_search else [
                            app for app in _FEATURED_COMPOSIO_CONNECT_APPS
                            if app in normalized_search or normalized_search in app
                        ]
                    if normalized_search and normalized_search not in exact_apps:
                        exact_apps.append(normalized_search)
                    native_apps = {
                        str(item.get("native_app") or "")
                        for item in apps if isinstance(item, dict)
                    }
                    for exact_app in exact_apps:
                        if exact_app in native_apps:
                            continue
                        try:
                            item = provider.get_app(exact_app)
                        except (AttributeError, ComposioAPIError, ValueError):
                            continue
                        apps.append(item)
                        native_apps.add(str(item.get("native_app") or ""))
                    # Telegram uses a BotFather token rather than OAuth and is
                    # not always present in Composio's usage-ranked first page.
                    # Keep it visible without making the customer guess its name.
                    if not search.strip() and not any(
                        str(item.get("native_app") or item.get("app")) == "telegram"
                        for item in apps if isinstance(item, dict)
                    ):
                        apps.extend(provider.list_apps("telegram", limit=10))
                except Exception:
                    self._send({"error": "catalogue d’applications indisponible"}, code=502,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"provider": provider_id, "apps": apps,
                            "catalog_scope": "provider"},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/connect":
                try:
                    provider_id = provider_name(body.get("provider"))
                    app = (composio_app(body.get("app")) if provider_id == "composio"
                           else canonical_app(body.get("app")))
                except ValueError as exc:
                    self._send({"error": str(exc)}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                if not _integration_rate_check(session["workspace_id"], "connect"):
                    self._send({"error": "trop de tentatives de connexion, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                status = next(item for item in _managed_auth_statuses()
                              if item["provider"] == provider_id)
                if status.get("ready") is not True:
                    self._send({"error": "ce coffre d’intégrations n’est pas configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                try:
                    provider = _managed_auth_provider(provider_id)
                    # Fluxo supports exactly one healthy account per application
                    # and workspace.  Opening a second OAuth link creates an
                    # ambiguous runtime account, so refuse it before navigating
                    # away; the user can disconnect/replace it deliberately.
                    target_app = (
                        canonical_from_provider("composio", app) or app
                        if provider_id == "composio"
                        else app
                    )
                    existing = [
                        public for raw in provider.list_accounts(session["workspace_id"])
                        if isinstance(raw, dict)
                        for public in [public_account(provider_id, raw)]
                        if public is not None and public.get("app") == target_app
                        and public.get("healthy") is True
                    ]
                    if existing:
                        self._send({
                            "error": "Cette application est déjà connectée dans votre espace. "
                                     "Déconnectez-la d’abord si vous souhaitez la remplacer.",
                        }, code=409, headers={"Cache-Control": "no-store"})
                        return
                    link = provider.create_connect_link(
                        session["workspace_id"], app,
                    )
                except ComposioAPIError as exc:
                    if provider_id == "composio" and exc.category == "auth_setup_required":
                        self._send({
                            "error": (
                                "Cette application exige une application OAuth Fluxo dédiée. "
                                "Elle n’est pas encore activée dans ce pilote."
                            ),
                        }, code=422, headers={"Cache-Control": "no-store"})
                        return
                    self._send({"error": "connexion d’application momentanément indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                except Exception:  # noqa: BLE001 - provider bodies may contain customer data
                    self._send({"error": "connexion d’application momentanément indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                if not safe_connect_link(provider_id, app, link):
                    self._send({"error": "lien de connexion fournisseur refusé"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"connect_link_url": link, "provider": provider_id},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/connect-secret":
                try:
                    provider_id = provider_name(body.get("provider"))
                    app = composio_app(body.get("app"))
                except ValueError as exc:
                    self._send({"error": str(exc)}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                if provider_id != "composio" or app != "telegram":
                    self._send({"error": "connexion par jeton non disponible pour cette application"},
                               code=400, headers={"Cache-Control": "no-store"})
                    return
                if not _integration_rate_check(session["workspace_id"], "connect_secret"):
                    self._send({"error": "trop de tentatives de connexion, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                status = next(item for item in _managed_auth_statuses()
                              if item["provider"] == provider_id)
                if status.get("ready") is not True:
                    self._send({"error": "ce coffre d’intégrations n’est pas configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                try:
                    _managed_auth_provider(provider_id).create_api_key_account(
                        session["workspace_id"], app, str(body.get("secret") or ""),
                    )
                except ValueError as exc:
                    self._send({"error": str(exc)}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                except Exception:  # noqa: BLE001 - never reflect provider/token data
                    self._send({"error": "le jeton Telegram n’a pas pu être vérifié"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "provider": provider_id, "app": app},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/accounts":
                try:
                    provider_id = provider_name(body.get("provider"))
                except ValueError as exc:
                    self._send({"error": str(exc)}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                if not _integration_rate_check(session["workspace_id"], "accounts"):
                    self._send({"error": "trop de vérifications, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                status = next(item for item in _managed_auth_statuses()
                              if item["provider"] == provider_id)
                if status.get("ready") is not True:
                    self._send({"error": "ce coffre d’intégrations n’est pas configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                try:
                    raw_accounts = _managed_auth_provider(provider_id).list_accounts(
                        session["workspace_id"]
                    )
                    accounts = [public for raw in raw_accounts
                                if isinstance(raw, dict)
                                for public in [public_account(provider_id, raw)]
                                if public is not None]
                except Exception:  # noqa: BLE001 - never reflect upstream account bodies
                    self._send({"error": "comptes connectés momentanément indisponibles"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"accounts": accounts, "provider": provider_id},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/disconnect":
                try:
                    provider_id = provider_name(body.get("provider"))
                except ValueError as exc:
                    self._send({"ok": False, "error": str(exc)}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                account_id = str(body.get("account_id") or "")
                if not account_id or len(account_id) > 240 \
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,239}", account_id):
                    self._send({"ok": False, "error": "compte invalide"}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                if not _integration_rate_check(session["workspace_id"], "disconnect"):
                    self._send({"ok": False, "error": "trop de demandes, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                status = next(item for item in _managed_auth_statuses()
                              if item["provider"] == provider_id)
                if status.get("disconnect") is not True:
                    self._send({
                        "ok": False,
                        "error": "ce fournisseur ne publie pas encore de révocation API ; déconnectez le compte depuis son tableau de bord",
                    }, code=501, headers={"Cache-Control": "no-store"})
                    return
                try:
                    provider = _managed_auth_provider(provider_id)
                    owned = {str(account.get("id") or "")
                             for account in provider.list_accounts(session["workspace_id"])
                             if isinstance(account, dict)}
                    if account_id not in owned:
                        self._send({"ok": False, "error": "compte introuvable dans cet espace"},
                                   code=404, headers={"Cache-Control": "no-store"})
                        return
                    provider.delete_account(session["workspace_id"], account_id)
                except LookupError:
                    self._send({"ok": False, "error": "compte introuvable dans cet espace"},
                               code=404, headers={"Cache-Control": "no-store"})
                    return
                except Exception:  # noqa: BLE001 - never expose provider response bodies
                    self._send({"ok": False, "error": "déconnexion momentanément indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "provider": provider_id},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/pipedream/status":
                status = pipedream_public_status()
                self._send({
                    "configured": bool(status.get("ready")),
                    "environment": status.get("environment"),
                    "mode": status.get("mode"),
                    "writes_ready": _managed_pipedream_runtime_ready(),
                    "pilot_apps": list(_PIPEDREAM_PILOT_APPS),
                }, headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/pipedream/connect":
                app = str(body.get("app") or "").strip()
                if not _PIPEDREAM_APP_SLUG.fullmatch(app) \
                        or app not in _PIPEDREAM_PILOT_APP_SET:
                    self._send({"error": "application à connecter invalide"}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                if not _integration_rate_check(session["workspace_id"], "connect"):
                    self._send({"error": "trop de tentatives de connexion, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                if not pipedream_public_status().get("ready"):
                    self._send({"error": "coffre d’intégrations non configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                try:
                    link = _pipedream_provider().create_connect_link(
                        session["workspace_id"], app,
                    )
                except Exception:  # noqa: BLE001 - never reflect provider details
                    self._send({"error": "connexion d’application momentanément indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                if not _safe_pipedream_connect_link(link):
                    self._send({"error": "lien de connexion fournisseur refusé"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                # The hosted link contains the intended ten-minute Connect token.
                # No server access token or customer OAuth credential is returned.
                self._send({"connect_link_url": link},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/pipedream/accounts":
                if not _integration_rate_check(session["workspace_id"], "accounts"):
                    self._send({"error": "trop de vérifications, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                if not pipedream_public_status().get("ready"):
                    self._send({"error": "coffre d’intégrations non configuré"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                try:
                    raw_accounts = _pipedream_provider().list_accounts(session["workspace_id"])
                    accounts = [public for raw in raw_accounts
                                if isinstance(raw, dict)
                                for public in [_public_pipedream_account(raw)]
                                if public is not None]
                except Exception:  # noqa: BLE001 - upstream bodies may contain customer data
                    self._send({"error": "comptes connectés momentanément indisponibles"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"accounts": accounts}, headers={"Cache-Control": "no-store"})
            elif p == "/api/integrations/pipedream/disconnect":
                if not _integration_rate_check(session["workspace_id"], "disconnect"):
                    self._send({"ok": False, "error": "trop de demandes, réessayez plus tard"},
                               code=429, headers={"Cache-Control": "no-store"})
                    return
                account_id = str(body.get("account_id") or "")
                if not _PIPEDREAM_ACCOUNT_ID.fullmatch(account_id):
                    self._send({"ok": False, "error": "compte invalide"}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                try:
                    provider = _pipedream_provider()
                    # Verify ownership again at the HTTP boundary, independently
                    # from the provider's own mandatory ownership check.
                    owned = {str(account.get("id") or "")
                             for account in provider.list_accounts(session["workspace_id"])
                             if isinstance(account, dict)}
                    if account_id not in owned:
                        self._send({"ok": False, "error": "compte introuvable dans cet espace"},
                                   code=404, headers={"Cache-Control": "no-store"})
                        return
                    provider.delete_account(session["workspace_id"], account_id)
                except Exception:  # noqa: BLE001 - never expose provider response bodies
                    self._send({"ok": False, "error": "déconnexion momentanément indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True}, headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/pipedream/create":
                try:
                    config = CalledContactsConfig.from_mapping(body.get("config") or {})
                    created = _automation_store().create(
                        session["workspace_id"],
                        str(body.get("name") or "Suivi HubSpot vers Sheets"),
                        config.to_encrypted_mapping(),
                        activate=False,
                    )
                except (AutomationStoreError, ManagedRuntimeError):
                    self._send({"ok": False, "error": "configuration d’automatisation invalide"},
                               code=400, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automation": created},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/pipedream/list":
                try:
                    automations = _automation_store().list(session["workspace_id"])
                except AutomationStoreError:
                    self._send({"ok": False, "error": "stockage des automatisations indisponible"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automations": automations},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/pipedream/state":
                automation_id = str(body.get("automation_id") or "")
                state = str(body.get("state") or "").lower()
                try:
                    store = _automation_store()
                    if state == "active":
                        if not _managed_pipedream_runtime_ready():
                            self._send({
                                "ok": False,
                                "error": "exécution Pipedream de production non activée",
                            }, code=409, headers={"Cache-Control": "no-store"})
                            return
                        config = CalledContactsConfig.from_mapping(
                            store.private_config(session["workspace_id"], automation_id),
                        )
                        _validate_managed_pipedream_accounts(session["workspace_id"], config)
                    automation = store.set_state(
                        session["workspace_id"], automation_id, state,
                    )
                except LookupError:
                    self._send({"ok": False, "error": "automatisation introuvable"},
                               code=404, headers={"Cache-Control": "no-store"})
                    return
                except (AutomationStoreError, ManagedRuntimeError, ValueError):
                    self._send({"ok": False, "error": "demande d’état invalide"},
                               code=400, headers={"Cache-Control": "no-store"})
                    return
                except Exception:  # noqa: BLE001 - provider output may contain customer data
                    self._send({"ok": False, "error": "comptes requis indisponibles"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automation": automation},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/pipedream/runs":
                try:
                    runs = _automation_store().list_runs(
                        session["workspace_id"], str(body.get("automation_id") or ""),
                    )
                except AutomationStoreError:
                    self._send({"ok": False, "error": "identifiant invalide"},
                               code=400, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "runs": runs},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/create":
                try:
                    automation = AutomationIR.from_dict(body.get("automation") or {})
                    _validate_managed_graph(session["workspace_id"], automation)
                    created = _persist_managed_graph(
                        session["workspace_id"], str(body.get("name") or "Automatisation Fluxo"),
                        automation,
                    )
                except (ValueError, ManagedCatalogError, AutomationStoreError):
                    self._send({"ok": False, "error": "automatisation managée non certifiée"},
                               code=400, headers={"Cache-Control": "no-store"})
                    return
                except Exception:  # noqa: BLE001 - provider data stays private
                    self._send({"ok": False, "error": "comptes requis indisponibles"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automation": created},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/deploy-job":
                try:
                    activated = _activate_managed_job(
                        session["workspace_id"], str(body.get("job") or ""),
                        str(body.get("name") or ""),
                    )
                except LookupError:
                    self._send({"ok": False, "error": "construction introuvable"}, code=404,
                               headers={"Cache-Control": "no-store"})
                    return
                except (ValueError, ManagedCatalogError, AutomationStoreError):
                    self._send({"ok": False, "error": "activation managée indisponible"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automation": activated},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/intake/preflight":
                ask = str(body.get("ask") or "").strip()
                if len(ask) < 12 or len(ask) > 20_000:
                    self._send({"ok": False, "error": "demande invalide"}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                providers = _managed_runtime_providers()
                provider_id = "composio" if "composio" in providers else (
                    "oomol" if "oomol" in providers else ""
                )
                if not provider_id or not _managed_action_catalog().contracts(provider_id):
                    self._send({"ok": False, "error": "coffre d’intégrations indisponible"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                profile = body.get("profile") if isinstance(body.get("profile"), dict) else {}
                profile_text = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))[:8_000]
                supplied_apps = body.get("required_apps")
                if supplied_apps is not None:
                    if (not isinstance(supplied_apps, list) or len(supplied_apps) > 30
                            or any(not isinstance(app, str) or len(app) > 100
                                   for app in supplied_apps)):
                        self._send({"ok": False, "error": "applications invalides"}, code=400,
                                   headers={"Cache-Control": "no-store"})
                        return
                    try:
                        payload = _managed_intake_preflight(
                            session["workspace_id"], ask, profile_text, provider_id,
                            required_apps=set(supplied_apps),
                        )
                    except (ManagedPlannerError, ManagedCatalogError, CandidateCatalogError,
                            ValueError):
                        self._send({"ok": False, "error": "préparation des connexions impossible"},
                                   code=409, headers={"Cache-Control": "no-store"})
                        return
                    except Exception:
                        self._send({"ok": False, "error": "vérification des connexions indisponible"},
                                   code=502, headers={"Cache-Control": "no-store"})
                        return
                    self._send(payload, headers={"Cache-Control": "no-store"})
                    return

                ok, msg = _rate_check(self._client_ip())
                if not ok:
                    self._send({"error": msg}, code=429,
                               headers={"Cache-Control": "no-store"})
                    return
                try:
                    ok, payload = self._paid_llm_or_error(
                        session["workspace_id"], p,
                        lambda: _managed_intake_preflight(
                            session["workspace_id"], ask, profile_text, provider_id,
                        ),
                    )
                except (ManagedPlannerError, ManagedCatalogError, CandidateCatalogError,
                        ValueError):
                    self._send({"ok": False, "error": "applications requises non déterminées"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                except Exception:
                    self._send({"ok": False, "error": "préparation des connexions indisponible"},
                               code=502, headers={"Cache-Control": "no-store"})
                    return
                if ok:
                    self._send(payload, headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/plan":
                providers = _managed_runtime_providers()
                provider_id = "composio" if "composio" in providers else (
                    "oomol" if "oomol" in providers else ""
                )
                if not provider_id or not _managed_action_catalog().contracts(provider_id):
                    self._send({"ok": False, "error": "aucun runtime managé certifié"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return

                def _managed_plan_response():
                    required_apps, unsupported = _managed_request_apps(
                        f"{body.get('ask') or ''}\n{body.get('answers') or ''}"
                    )
                    request_text = (
                        f"{body.get('ask') or ''}\n{body.get('answers') or ''}"
                    )
                    try:
                        candidate_shortlist = _action_candidate_catalog().shortlist(
                            str(body.get("ask") or ""), str(body.get("answers") or ""),
                        )
                    except CandidateCatalogError:
                        candidate_shortlist = ()
                    certified_runtimes = _certified_polyglot_runtimes()
                    pure_compute_request = detects_pure_compute_request(
                        str(body.get("ask") or ""), str(body.get("answers") or ""),
                        external_apps_present=bool(required_apps),
                    )
                    if (not required_apps and not candidate_shortlist
                            and not (certified_runtimes and pure_compute_request)):
                        return {"ok": False, "applicable": False,
                                "candidate_actions": [],
                                "fallback": ("n8n" if _legacy_n8n_fallback_enabled()
                                             else "unsupported")}
                    capabilities, auto_certification = (
                        _select_and_certify_managed_capabilities(
                            session["workspace_id"], request_text,
                            str(body.get("ask") or ""),
                            str(body.get("answers") or ""), provider_id,
                            candidate_shortlist, certified_runtimes,
                            pure_compute_request,
                        )
                    )
                    if capabilities["candidate_actions"]:
                        queued = auto_certification["pending"] or (
                            _action_certification_store().enqueue(
                                session["workspace_id"],
                                capabilities["candidate_actions"],
                            )
                        )
                        return {
                            "ok": True, "applicable": False,
                            "status": capability_review_status(capabilities),
                            "automatic_read_certification": {
                                "attempted": auto_certification["attempted"],
                                "certified": auto_certification["certified"],
                            },
                            "certified_operations": capabilities["certified_operations"],
                            "candidate_actions": queued,
                            "missing_capabilities": capabilities["missing_capabilities"],
                            "fallback": None,
                        }
                    if capabilities["covered"] is not True:
                        return {
                            "ok": False, "applicable": False,
                            "candidate_actions": [],
                            "missing_capabilities": capabilities["missing_capabilities"],
                            "fallback": ("n8n" if _legacy_n8n_fallback_enabled()
                                         else "unsupported"),
                        }
                    prompt = planner_prompt(
                        str(body.get("ask") or ""), str(body.get("answers") or ""),
                        _managed_action_catalog(), provider_id,
                        polyglot_runtimes=certified_runtimes,
                        candidate_actions=[],
                        validated_operations=capabilities["certified_operations"],
                        validated_internal_capabilities=capabilities[
                            "internal_capabilities"
                        ],
                    )
                    if detects_called_contacts_vertical(request_text):
                        prompt += "\n\n" + called_contacts_planner_instruction()
                    elif detects_email_journal_vertical(request_text):
                        prompt += "\n\n" + email_journal_planner_instruction()
                    build_id = _new_job_id("managed")
                    payload = None
                    prepared = None
                    common_missing = common_vertical_missing_values(request_text)
                    if common_missing:
                        return {
                            "ok": True, "applicable": False, "status": "needs_input",
                            "questions": [
                                {"key": row["key"], "q": row["question"], "opts": []}
                                for row in common_missing
                            ],
                            "certified_operations": capabilities["certified_operations"],
                            "candidate_actions": [], "fallback": None,
                        }
                    deterministic_read = _deterministic_certified_read_plan(
                        provider_id, capabilities["certified_operations"], build_id,
                        request_text=request_text,
                    )
                    if _complete_common_vertical_operations(request_text, provider_id):
                        payload = {"applicable": True}
                        prepared = _prepare_managed_plan(
                            provider_id, payload, build_id, request_text=request_text,
                        )
                    elif deterministic_read is not None:
                        payload, prepared = deterministic_read
                    attempts = () if prepared is not None else _managed_planning_attempts(
                        prompt, request_text, str(body.get("answers") or ""),
                        provider_id, build_id, cap=120,
                        validated_operations=capabilities["certified_operations"],
                        validated_internal_capabilities=capabilities[
                            "internal_capabilities"
                        ],
                        workspace_id=session["workspace_id"],
                    )
                    deferred_questions = None
                    deferred_candidate_selection = None
                    for attempted, candidate_plan, _plan_issue in attempts:
                        if attempted.get("applicable") is not True:
                            if attempted.get("missing_values"):
                                deferred_questions = parse_missing_values(attempted)
                                continue
                            selected_raw = attempted.get("candidate_actions")
                            if isinstance(selected_raw, list) and selected_raw:
                                deferred_candidate_selection = parse_candidate_selection(
                                    attempted, candidate_shortlist,
                                    managed=_managed_action_catalog(),
                                )
                                continue
                            continue
                        if candidate_plan is not None:
                            payload, prepared = attempted, candidate_plan
                            break
                    if payload is None or prepared is None:
                        if deferred_questions:
                            return {
                                "ok": True, "applicable": False,
                                "status": "needs_input",
                                "questions": [
                                    {"key": row["key"], "q": row["question"], "opts": []}
                                    for row in deferred_questions
                                ],
                                "certified_operations": capabilities["certified_operations"],
                                "candidate_actions": [], "fallback": None,
                            }
                        if deferred_candidate_selection:
                            queued = _action_certification_store().enqueue(
                                session["workspace_id"], deferred_candidate_selection,
                            )
                            return {
                                "ok": True, "applicable": False,
                                "status": "certification_required",
                                "candidate_actions": queued, "fallback": None,
                            }
                        return {"ok": False, "applicable": False,
                                "candidate_actions": [],
                                "unsupported_services": sorted(unsupported),
                                "fallback": ("n8n" if _legacy_n8n_fallback_enabled()
                                             else "unsupported")}
                    result = _compile_and_sandbox_managed_plan(
                        session["workspace_id"], provider_id, payload,
                        build_id, required_apps=required_apps,
                        request_text=request_text, prepared=prepared,
                    )
                    if result is None:
                        return {"ok": False, "applicable": False,
                                "fallback": ("n8n" if _legacy_n8n_fallback_enabled()
                                             else "unsupported")}
                    return {"ok": True, "applicable": True, **result}

                try:
                    ok, payload = self._paid_llm_or_error(
                        session["workspace_id"], p, _managed_plan_response,
                    )
                except (ManagedPlannerError, ManagedCatalogError, AutomationStoreError,
                        CandidateCatalogError, ActionCertificationStoreError):
                    self._send({"ok": False, "error": "plan managé non certifiable",
                                "fallback": ("n8n" if _legacy_n8n_fallback_enabled()
                                             else "unsupported")}, code=409,
                               headers={"Cache-Control": "no-store"})
                    return
                except Exception:
                    self._send({"ok": False, "error": "test managé indisponible",
                                "fallback": ("n8n" if _legacy_n8n_fallback_enabled()
                                             else "unsupported")}, code=502,
                               headers={"Cache-Control": "no-store"})
                    return
                if ok:
                    self._send(payload, headers={"Cache-Control": "no-store"})
            elif p == "/api/action-certification/list":
                try:
                    rows = _action_certification_store().list(session["workspace_id"])
                except ActionCertificationStoreError:
                    self._send({"ok": False, "error": "file de certification indisponible"},
                               code=503, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "actions": rows},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/list":
                try:
                    rows = _automation_store().list_graphs(session["workspace_id"])
                except AutomationStoreError:
                    self._send({"ok": False, "error": "stockage indisponible"}, code=503,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automations": rows},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/detail":
                try:
                    graph_id = str(body.get("automation_id") or "")
                    definition = _managed_graph_public_definition(
                        session["workspace_id"], graph_id,
                    )
                except LookupError:
                    self._send({"ok": False, "error": "automatisation introuvable"},
                               code=404, headers={"Cache-Control": "no-store"})
                    return
                except (AutomationStoreError, ManagedCatalogError):
                    self._send({"ok": False, "error": "définition indisponible"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automation": definition},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/runs":
                try:
                    graph_id = str(body.get("automation_id") or "")
                    runs = _automation_store().list_graph_runs(
                        session["workspace_id"], graph_id,
                    )
                    dashboard = _automation_store().graph_dashboard(
                        session["workspace_id"], graph_id,
                    )
                except LookupError:
                    self._send({"ok": False, "error": "automatisation introuvable"},
                               code=404, headers={"Cache-Control": "no-store"})
                    return
                except AutomationStoreError:
                    self._send({"ok": False, "error": "identifiant invalide"},
                               code=400, headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "runs": runs, "dashboard": dashboard},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/webhook-secret":
                try:
                    graph_id = str(body.get("automation_id") or "")
                    automation = _automation_store().graph_automation(
                        session["workspace_id"], graph_id,
                    )
                    trigger = automation.trigger
                    if (trigger.kind is not TriggerKind.EVENT
                            or trigger.config.get("provider") != "fluxo"
                            or trigger.config.get("operation") != "fluxo.public_webhook"):
                        raise AutomationStoreError("webhook Fluxo absent")
                    public_base = str(os.environ.get("FLUXO_PUBLIC_BASE_URL") or "").rstrip("/")
                    if not public_base.startswith("https://"):
                        raise AutomationStoreError("URL publique HTTPS absente")
                    issued = _automation_store().rotate_public_webhook_secret(
                        session["workspace_id"], graph_id,
                    )
                except LookupError:
                    self._send({"ok": False, "error": "automatisation introuvable"},
                               code=404, headers={"Cache-Control": "no-store"})
                    return
                except AutomationStoreError:
                    self._send({"ok": False, "error": "webhook public indisponible"},
                               code=409, headers={"Cache-Control": "no-store"})
                    return
                self._send({
                    "ok": True,
                    "url": f"{public_base}/api/webhooks/fluxo/{issued['webhook_id']}",
                    "secret": issued["secret"],
                    "secret_header": "X-Fluxo-Webhook-Secret",
                    "idempotency_header": "X-Fluxo-Message-Id",
                }, headers={"Cache-Control": "no-store"})
            elif p == "/api/automations/managed/state":
                try:
                    graph_id = str(body.get("automation_id") or "")
                    state = str(body.get("state") or "").lower()
                    if state == "active" and not _managed_runtime_ready():
                        self._send({"ok": False, "error": "runtime managé non activé"}, code=409,
                                   headers={"Cache-Control": "no-store"})
                        return
                    if state == "active":
                        graph_ir = _automation_store().graph_automation(
                            session["workspace_id"], graph_id,
                        )
                        if graph_ir.trigger.kind is TriggerKind.EVENT \
                                and len(str(os.environ.get("COMPOSIO_WEBHOOK_SECRET") or "")) < 16:
                            self._send({
                                "ok": False,
                                "error": "réception des événements Composio non configurée",
                            }, code=409, headers={"Cache-Control": "no-store"})
                            return
                    # Re-read/decrypt through a lease is deliberately avoided;
                    # creation already certifies the immutable encrypted IR and
                    # provider adapters re-check ownership at every execution.
                    updated = _automation_store().set_graph_state(
                        session["workspace_id"], graph_id, state,
                    )
                except LookupError:
                    self._send({"ok": False, "error": "automatisation introuvable"}, code=404,
                               headers={"Cache-Control": "no-store"})
                    return
                except AutomationStoreError:
                    self._send({"ok": False, "error": "état invalide"}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "automation": updated},
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/mini-software/publish":
                try:
                    graph_id = str(body.get("automation_id") or "")
                    automation = _automation_store().graph_automation(
                        session["workspace_id"], graph_id,
                    )
                    spec = MiniSoftwareSpec.from_dict(body.get("spec") or {})
                    compiled = compile_mini_software(spec, automation)
                    app = _mini_software_store().publish(
                        session["workspace_id"], graph_id, compiled,
                    )
                except LookupError:
                    self._send({"ok": False, "error": "automatisation introuvable"}, code=404,
                               headers={"Cache-Control": "no-store"})
                    return
                except (AutomationStoreError, MiniSoftwareError, MiniSoftwareStoreError):
                    self._send({"ok": False, "error": "mini-logiciel non certifiable"}, code=400,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "app": app}, headers={"Cache-Control": "no-store"})
            elif p == "/api/mini-software/list":
                try:
                    apps = _mini_software_store().list_apps(session["workspace_id"])
                except MiniSoftwareStoreError:
                    self._send({"ok": False, "error": "stockage indisponible"}, code=503,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "apps": apps}, headers={"Cache-Control": "no-store"})
            elif p == "/api/mini-software/describe":
                try:
                    app = _mini_software_store().describe_app(
                        session["workspace_id"], str(body.get("app_id") or ""),
                    )
                except MiniSoftwareStoreError:
                    self._send({"ok": False, "error": "mini-logiciel introuvable"}, code=404,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "app": app}, headers={"Cache-Control": "no-store"})
            elif p == "/api/mini-software/view":
                try:
                    view = _mini_software_store().render_view(
                        session["workspace_id"], str(body.get("app_id") or ""),
                        str(body.get("view_id") or ""),
                    )
                except MiniSoftwareStoreError:
                    self._send({"ok": False, "error": "vue introuvable"}, code=404,
                               headers={"Cache-Control": "no-store"})
                    return
                self._send({"ok": True, "view": view}, headers={"Cache-Control": "no-store"})
            elif p == "/api/managed-n8n-status":
                self._send(managed_n8n_public_status(session["workspace_id"]))
            elif p == "/api/runtime-status":
                self._send(_runtime_public_status(session["workspace_id"]),
                           headers={"Cache-Control": "no-store"})
            elif p == "/api/oauth/google/sync-n8n":
                # Explicit action; credentials and workspace IDs never reach the browser.
                result = sync_google_workspace_to_managed_n8n(session["workspace_id"])
                self._send({key: value for key, value in result.items() if key != "credentials"})
            elif p == "/api/scoreboard":
                # TABLEAU DE CONTRÔLE : écrit par les machines (campagne de nuit,
                # certification), pas par personne — c'est le contrôle indépendant
                # de l'utilisateur sur l'état réel du moteur.
                sb = []
                try:
                    with open(EVAL / "scoreboard.jsonl") as f:
                        sb = [json.loads(l) for l in f if l.strip()][-30:]
                except Exception:  # noqa: BLE001
                    pass
                nsk = 0
                try:
                    nsk = sum(1 for l in open(EVAL.parent / "data" / "skeletons.jsonl")
                              if l.strip())
                except Exception:  # noqa: BLE001
                    pass
                nfrag = 0
                try:
                    import sys as _s
                    _s.path.insert(0, str(EVAL))
                    from composer import catalogue as _catf
                    nfrag = len(_catf())
                except Exception:  # noqa: BLE001
                    pass
                cert = {}
                try:
                    cs = json.load(open(EVAL.parent / "data" / "certify_state.json"))
                    cert = {"testes": len(cs.get("done") or []),
                            "certifies": len(cs.get("certified") or [])}
                except Exception:  # noqa: BLE001
                    pass
                self._send({"nights": sb, "skeletons": nsk, "fragments": nfrag,
                            "certification": cert})
            elif p == "/api/questions":
                # Bench 13/08: Flash, Pro 0813 and Muse all score 100 here.
                # Keep Flash for both simple and deep intake; complexity is handled
                # by the deterministic resource-question pass below.
                def _questions_response():
                    _qm = FLASH
                    raw = _gen_capped(Q_JSON_PROMPT.format(ask=_ctx(body)), _qm, cap=90)
                    arr = extract_json_array(raw)
                    arr = ensure_resource_questions(_ctx(body), arr)
                    arr = normalize_question_options(arr)
                    arr = contextualize_questions(
                        arr, body.get("resources") or (),
                        request_text=str(body.get("ask") or ""),
                    )
                    if arr:
                        return {"questions": arr}
                    # Repli texte si le JSON casse, dans la même réservation bornée.
                    text = _gen_capped(Q_PROMPT.format(ask=_ctx(body)), _qm, cap=90)
                    return {"text": text.strip()}

                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p, _questions_response
                )
                if ok:
                    self._send(payload)
            elif p == "/api/plan":
                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p,
                    lambda: {"text": _gen_capped(PLAN_PROMPT.format(
                        ask=_ctx(body), answers=body.get("answers", "")),
                        FLASH, cap=90).strip()},
                )
                if ok:
                    self._send(payload)
            elif p == "/api/connectors":
                def _connectors_response():
                    raw = _gen_capped(CONNECT_JSON_PROMPT.format(
                        ask=_ctx(body), answers=body.get("answers", "")), FLASH, cap=90)
                    return {"connectors": extract_json_array(raw),
                            "eta": _eta(body.get("answers", "") + raw)}

                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p, _connectors_response
                )
                if ok:
                    self._send(payload)
            elif p == "/api/build":
                benchmark_mode = str(body.get("benchmark_mode") or "")
                if benchmark_mode and benchmark_mode != "synthetic":
                    self._send({"error": "mode benchmark invalide",
                                "code": "invalid_benchmark_mode"}, code=400)
                    return
                if benchmark_mode and not self._is_local_benchmark_request():
                    self._send({"error": "mode benchmark réservé au serveur local",
                                "code": "local_benchmark_required"}, code=403)
                    return
                job = _new_job_id("job")
                billing = self._reserve_job_or_error(job, session["workspace_id"], "build")
                if billing is None:
                    return
                JOBS[job] = {"log": "Démarrage de l'usine...\n", "done": False,
                             "costs": None, "workflow": {}, "modules": [], "guide": "",
                             "exec": [], "deliverable": False,
                             "benchmark_mode": benchmark_mode or None,
                             "workspace_id": session["workspace_id"], **billing}
                _cn8n = None
                if body.get("n8n_url") and body.get("api_key"):
                    _cn8n = {"url": body["n8n_url"], "key": body["api_key"]}
                try:
                    _start_job_thread(job, run_build, (
                        job, body["ask"], body.get("answers", ""),
                        body.get("plan", ""), body.get("sources") or [], _cn8n,
                        body.get("policy", "current")))
                except Exception:  # noqa: BLE001
                    self._send({"error": "la construction n'a pas pu démarrer",
                                "code": "worker_unavailable"}, code=503)
                    return
                self._send({"job": job})
            elif p == "/api/repair":
                job = _new_job_id("repair")
                billing = self._reserve_job_or_error(job, session["workspace_id"], "repair")
                if billing is None:
                    return
                JOBS[job] = {"log": "Analyse de l'automatisation...\n", "done": False,
                             "costs": None, "workflow": {}, "modules": [], "guide": "",
                             "exec": [], "live": None,
                             "workspace_id": session["workspace_id"], **billing}
                n8n = None
                if body.get("n8n_url") and body.get("id"):
                    n8n = {"url": body["n8n_url"], "key": body.get("api_key", ""),
                           "id": body["id"]}
                try:
                    _start_job_thread(job, run_repair, (
                        job, body.get("workflow") or {},
                        body.get("sources") or [], n8n))
                except Exception:  # noqa: BLE001
                    self._send({"error": "la réparation n'a pas pu démarrer",
                                "code": "worker_unavailable"}, code=503)
                    return
                self._send({"job": job})
            elif p == "/api/status":
                j = _workspace_job(body.get("job", ""), session["workspace_id"])
                if j is None:
                    # JOB INCONNU = le serveur a redémarré pendant la construction (les
                    # jobs vivent en mémoire). Sans ça, le front tourne À L'INFINI sur un
                    # job mort (vu en réel : « en cours » depuis 8 min). Échec bruyant.
                    self._send({"done": True, "error": "interrompu",
                                "log": "⚠️ Construction interrompue par un redémarrage du "
                                       "serveur. Rien n'est perdu côté crédits de "
                                       "vérification : relancez simplement la construction "
                                       "(bouton Envoyer)."})
                else:
                    self._send(_job_status_payload(j))
            elif p == "/api/dry-run":
                self._send(_client_dry_run(body.get("workflow") or {},
                                           body.get("n8n_url") or "",
                                           body.get("api_key") or "",
                                           body.get("ask") or ""))
            elif p == "/api/cancel":
                # ARRÊT RÉEL d'un build (le front n'abandonnait que le suivi — tokens
                # gaspillés). Coopératif : la boucle vérifie le drapeau à chaque étape.
                _jc = _workspace_job(body.get("job") or "", session["workspace_id"])
                if _jc is None:
                    self._send({"ok": False, "error": "job inconnu"})
                else:
                    _jc["cancel"] = True
                    self._send({"ok": True, "message": "arrêt demandé — la construction "
                                "s'interrompt à la prochaine étape sûre"})
            elif p == "/api/heal":
                # GARDIEN (idée utilisateur 18/07) : un workflow en erreur chez le
                # client est envoyé ici ; les VIEILLES erreurs (classes fermées) se
                # réparent DÉTERMINISTIQUEMENT, sans LLM, sans secret. Stateless.
                _wfh = body.get("workflow") or {}
                if isinstance(_wfh, str):
                    try:
                        _wfh = json.loads(_wfh)
                    except Exception:  # noqa: BLE001
                        _wfh = {}
                _err = str(body.get("error") or "")[:300]
                try:
                    _nrep = _deterministic_reheal(_wfh)
                except Exception:  # noqa: BLE001
                    _nrep = 0
                self._send({"workflow": _wfh, "reparations": _nrep,
                            "connu": bool(_nrep),
                            "message": ("Réparation automatique appliquée "
                                        f"({_nrep} correction(s) déterministe(s))."
                                        if _nrep else
                                        "Erreur non reconnue par les classes fermées "
                                        "— signalée, aucune modification."),
                            "erreur_recue": _err})
            elif p == "/api/diagnose":
                self._send({"issues": diagnose(body.get("workflow") or {})})
            elif p == "/api/source-check":
                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p,
                    lambda: {"sources": source_check(
                        body.get("ask", ""), body.get("answers", ""))},
                )
                if ok:
                    self._send(payload)
            elif p == "/api/verify-source-key":
                # l'utilisateur fournit une clé -> on appelle la source AVEC, on détecte
                # le style d'auth, et on renvoie la VRAIE forme (pour construire la suite)
                self._send(_probe_with_key(body.get("url", ""), body.get("key", "")))
            elif p == "/api/substance-check":
                self._send(substance_check(body.get("workflow") or {}))
            elif p == "/api/cred-plan":
                self._send(cred_plan(body.get("workflow") or {}))
            elif p == "/api/export-client":
                self._send(export_client(body.get("workflow") or {}))
            elif p == "/api/n8n-pull":
                st, d = n8n_api(body["n8n_url"], body["api_key"], "GET",
                                f"/workflows/{body['id']}")
                wf = {k: d.get(k) for k in ("name", "nodes", "connections",
                                            "settings")} if st == 200 else {}
                self._send({"workflow": wf, "status": st})
            elif p == "/api/n8n-create-credential":
                # Crée un credential à CLÉ API dans le n8n du client et renvoie son id.
                # (Les credentials OAuth ne passent PAS par ici : impossible sans le
                #  flow navigateur du fournisseur.)
                st, d = n8n_api(body["n8n_url"], body["api_key"], "POST", "/credentials",
                                {"name": body.get("name") or "Fluxo",
                                 "type": body["type"], "data": body.get("data") or {}})
                if st in (200, 201):
                    cid = (d.get("data") or d).get("id")
                    self._send({"ok": True, "id": cid, "name": body.get("name") or "Fluxo",
                                "type": body["type"]})
                else:
                    self._send({"ok": False,
                                "error": (d.get("message") or f"HTTP {st}")[:200]})
            elif p == "/api/n8n-creds":
                # Lister les TYPES de credentials présents dans le n8n du client.
                # Dispo seulement sur n8n >= 2.8.0 ; sinon 404/405 -> non supporté.
                # existence != connecté : on ne s'en sert que pour un indice honnête.
                st, d = n8n_api(body["n8n_url"], body["api_key"], "GET", "/credentials")
                if st == 200:
                    types = sorted({c.get("type") for c in (d.get("data") or [])
                                    if c.get("type")})
                    self._send({"ok": True, "supported": True, "types": types})
                elif st in (404, 405):
                    self._send({"ok": True, "supported": False})
                else:
                    self._send({"ok": False, "supported": False,
                                "error": (d.get("message") or f"HTTP {st}")[:200]})
            elif p == "/api/platform-verify":
                # valide POUR DE VRAI la connexion à n8n / Make / Zapier
                self._send(platform_verify(body.get("kind", ""),
                                           body.get("config") or {}))
            elif p == "/api/export-make":
                # génère un blueprint Make NATIF (repli transpileur) + points à vérifier
                def _make_export_response():
                    bp, caveats, mode = build_make_native(
                        body.get("workflow") or {}, body.get("goal") or "",
                        body.get("zone") or "eu2"
                    )
                    fname = ((bp.get("name") or "scenario").replace(" ", "_")[:40]
                             + "-make.json")
                    return {"ok": True, "blueprint": bp, "caveats": caveats,
                            "mode": mode, "filename": fname}

                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p, _make_export_response
                )
                if ok:
                    self._send(payload)
            elif p == "/api/export-zapier":
                # guide de montage Zapier (pas de déploiement : Zapier n'a pas d'API de Zap)
                self._send({"ok": True, **wf_to_zapier_guide(body.get("workflow") or {})})
            elif p == "/api/make-deploy":
                # crée le scénario dans le Make de l'utilisateur (jeton fourni par le client)
                cfg = body.get("config") or {}
                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p,
                    lambda: deploy_to_make(
                        cfg.get("zone") or "eu2", cfg.get("token") or "",
                        body.get("workflow") or {}, cfg.get("teamId"),
                        body.get("goal") or ""
                    ),
                )
                if ok:
                    self._send(payload)
            elif p == "/api/n8n-list":
                # IMPORT : liste des workflows du n8n de l'utilisateur (nom/id/actif
                # uniquement) — proxy nécessaire, le navigateur ne peut pas appeler
                # l'API n8n en direct (CORS). La clé transite, n'est jamais stockée.
                st, d = n8n_api(body["n8n_url"], body["api_key"], "GET",
                                "/workflows?limit=100")
                if st != 200:
                    self._send({"ok": False, "error": (d.get("message")
                                or f"HTTP {st}")[:200]})
                else:
                    wfs = [{"id": w.get("id"), "name": w.get("name"),
                            "active": w.get("active"),
                            "nodes": len(w.get("nodes", []))}
                           for w in (d.get("data") or [])]
                    self._send({"ok": True, "workflows": wfs})
            elif p == "/api/n8n-verify":
                # lecture seule : lit la dernière exécution réelle, ne déclenche rien
                self._send(n8n_latest_execution(
                    body["n8n_url"], body["api_key"], body["id"]))
            elif p == "/api/n8n-get":
                st, d = n8n_api(body["n8n_url"], body["api_key"], "GET",
                                f"/workflows/{body['id']}")
                if st != 200:
                    self._send({"ok": False, "error": f"HTTP {st}"})
                else:
                    w = d.get("data") or d
                    self._send({"ok": True, "workflow": {
                        "name": w.get("name"), "nodes": w.get("nodes", []),
                        "connections": w.get("connections", {}),
                        "settings": w.get("settings", {})}})
            elif p == "/api/n8n-update":
                update_id = str(body.get("id") or "")
                allow_private = _private_n8n_pair_allowed(
                    body.get("n8n_url", ""), body.get("api_key", "")
                )
                try:
                    editor_origin = n8n_base(
                        body.get("n8n_url", ""), allow_private=allow_private,
                        resolve=not allow_private,
                    )
                except ValueError:
                    self._send({"ok": False,
                                "error": "adresse n8n refusée par la politique de sécurité"},
                               code=400)
                    return
                if not _N8N_OPAQUE_ID.fullmatch(update_id):
                    self._send({"ok": False, "error": "identifiant n8n invalide"}, code=400)
                    return
                wf = sanitize_wf(body.get("workflow") or {})
                # MÊME RÉCONCILIATION QUE DEPLOY (rapport Léo 19/07 : la mise à jour
                # en place perdait les comptes rattachés -> « Missing required
                # credential » ; le front bricolait, la vraie place est ici).
                try:
                    if _deterministic_reheal(wf):
                        pass
                    _idxU = _client_cred_index(body["n8n_url"], body["api_key"])
                    _fix_service_substitution(wf, _idxU)
                    reconcile_credentials(body["n8n_url"], body["api_key"], wf)
                except Exception:  # noqa: BLE001
                    pass
                st, d = n8n_api(body["n8n_url"], body["api_key"], "PUT",
                                f"/workflows/{update_id}", wf)
                self._send({"ok": st in (200, 201),
                            "error": (d.get("message") or "")[:200] if st not in (200, 201) else "",
                            "editor": editor_origin + f"/workflow/{update_id}"})
            elif p == "/api/modify-questions":
                wf = body.get("workflow") or {}
                summary = "\n".join(
                    f"- {n.get('name')} ({n.get('type', '').split('.')[-1]})"
                    for n in wf.get("nodes", [])[:20]) or "(vide)"
                diag = diagnose(wf)
                diag_txt = "\n".join(f"- {d['text']}" for d in diag) \
                    or "(aucun problème structurel détecté)"
                # RÈGLE DU DELTA (rapport Léo 22/07) : le modèle voit les valeurs
                # DÉJÀ en place + celles que le front connaît (known) -> il ne les
                # redemande jamais ; filet déterministe derrière au cas où.
                _known = body.get("known") or {}
                _placed = placed_values(wf)
                _known_txt = "\n".join(
                    f"- {k} = {str(v)[:60]}" for k, v in _known.items() if v) or "(aucune)"
                def _modify_questions_response():
                    raw = _gen_capped(MODIFY_Q_PROMPT.format(
                        summary=summary, placed=_placed, known=_known_txt,
                        diagnosis=diag_txt,
                        instruction=body.get("instruction", "")), FLASH, cap=90)
                    questions = extract_json_array(raw)
                    known_answers = dict(_known)
                    if "@" in _placed:
                        known_answers.setdefault("email", True)
                    if "chatId" in _placed:
                        known_answers.setdefault("chat_id", True)
                    if "channel" in _placed.lower():
                        known_answers.setdefault("channel", True)
                    questions = filter_known_questions(
                        questions, known_answers, body.get("instruction", "")
                    )
                    return {"questions": normalize_question_options(questions)}

                ok, payload = self._paid_llm_or_error(
                    session["workspace_id"], p, _modify_questions_response
                )
                if ok:
                    self._send(payload)
            elif p == "/api/modify":
                job = _new_job_id("mod")
                billing = self._reserve_job_or_error(job, session["workspace_id"], "modify")
                if billing is None:
                    return
                JOBS[job] = {"log": "Démarrage de la modification...\n",
                             "done": False, "costs": None, "workflow": {},
                             "modules": [], "guide": "",
                             "workspace_id": session["workspace_id"], **billing}
                _kn = body.get("known") or {}
                _ans = body.get("answers", "")
                if _kn.get("email") and "@" not in (_ans + body.get("instruction", "")):
                    _ans += f"\n(email connu du client : {_kn['email']})"
                if _kn.get("chat_id"):
                    _ans += f"\nchat ID Telegram à utiliser: {_kn['chat_id']}"
                try:
                    _start_job_thread(job, run_modify, (
                        job, body.get("workflow") or {}, body.get("instruction", ""),
                        _ans))
                except Exception:  # noqa: BLE001
                    self._send({"error": "la modification n'a pas pu démarrer",
                                "code": "worker_unavailable"}, code=503)
                    return
                self._send({"job": job})
            elif p == "/api/deploy":
                j = (_workspace_job(body.get("job", ""), session["workspace_id"])
                     if body.get("job") else {})
                if body.get("job") and j is None:
                    self._send({"ok": False, "error": "job introuvable dans cet espace"}, code=404)
                    return
                if body.get("job") and j.get("deliverable") is False:
                    self._send({"ok": False, "error":
                                "déploiement refusé : ce build n'a pas franchi la "
                                "passe finale zéro-erreur"}, code=409)
                    return
                # priorité au workflow envoyé par le client (credentials déjà rattachés)
                wf = body.get("workflow") or j.get("workflow") or {}
                if not wf.get("nodes"):
                    self._send({"ok": False, "error": "aucun workflow à déployer"})
                else:
                    self._send(deploy_to_n8n(body["n8n_url"], body["api_key"], wf))
            elif p == "/api/deploy-managed":
                # Same delivery gate as the normal endpoint, but the n8n authority
                # stays server-side.  The browser cannot learn the n8n API key or its
                # editor URL in this mode.  A browser-supplied workflow is never an
                # authority: only the immutable copy held by the successful server job
                # can reach managed n8n.
                managed_job = str(body.get("job") or "").strip()
                if not managed_job:
                    self._send({"ok": False,
                                "error": "job de construction certifié requis"}, code=400)
                    return
                j = _workspace_job(managed_job, session["workspace_id"])
                if j is None:
                    self._send({"ok": False, "error": "job introuvable dans cet espace"}, code=404)
                    return
                if j.get("deliverable") is not True:
                    self._send({"ok": False, "error":
                                "déploiement refusé : ce build n'a pas franchi la "
                                "passe finale zéro-erreur"}, code=409)
                    return
                if j.get("runtime_kind") == "managed":
                    managed = j.get("managed_automation") or {}
                    if not _managed_runtime_ready():
                        self._send({"ok": False,
                                    "error": "worker managé indisponible"}, code=409)
                        return
                    try:
                        updated = _automation_store().set_graph_state(
                            session["workspace_id"], str(managed.get("id") or ""), "active",
                        )
                    except LookupError:
                        self._send({"ok": False, "error": "automatisation introuvable"},
                                   code=404)
                        return
                    except AutomationStoreError:
                        self._send({"ok": False, "error": "activation managée refusée"},
                                   code=409)
                        return
                    self._send({"ok": True, "id": updated["id"],
                                "runtime": "managed", "state": updated["state"]})
                    return
                config = managed_n8n_config()
                wf = copy.deepcopy(j.get("workflow") or {})
                workspace_id = session["workspace_id"]
                if not config:
                    self._send({"ok": False, "error": "infrastructure Fluxo non configurée"},
                               code=503)
                elif not wf.get("nodes"):
                    self._send({"ok": False, "error": "aucun workflow à déployer"})
                else:
                    if body.get("id") and not managed_workspace_owns_workflow(workspace_id, body["id"]):
                        self._send({"ok": False, "error": "workflow introuvable dans cet espace"}, code=404)
                        return
                    if workflow_uses_managed_google(wf):
                        synced = sync_google_workspace_to_managed_n8n(workspace_id, config)
                        if not synced.get("ok"):
                            self._send({"ok": False, "error": "connexion Google non intégrée à n8n"},
                                       code=503)
                            return
                    if body.get("id"):
                        try:
                            _deterministic_reheal(wf)
                        except Exception:  # noqa: BLE001
                            pass
                        binding = bind_managed_workspace_credentials(wf, workspace_id)
                        if not binding["ok"]:
                            self._send({
                                "ok": False,
                                "category": "client_resource",
                                "error": ("un ou plusieurs comptes requis ne sont pas "
                                          "connectés à cet espace Fluxo"),
                                "missing_resources": binding["missing"],
                            }, code=409)
                            return
                        status, response = n8n_api(config["url"], config["key"], "PUT",
                                                    f"/workflows/{body['id']}", wf)
                        deployed = {"ok": status in (200, 201), "id": body["id"],
                                    "active": True,
                                    "error": "" if status in (200, 201)
                                    else f"n8n a refusé la mise à jour (HTTP {status})"}
                    else:
                        deployed = deploy_to_n8n(config["url"], config["key"], wf,
                                                 managed_workspace_id=workspace_id)
                    if deployed.get("ok") and deployed.get("id"):
                        record_managed_workspace_workflow(workspace_id, str(deployed["id"]))
                    # ``editor`` is intentionally omitted: managed Fluxo customers do
                    # not need to discover n8n's UI in order to run their workflow.
                    self._send({key: value for key, value in deployed.items() if key != "editor"})
            else:
                self._send({"error": "route inconnue"}, code=404)
        except IdentityError as e:
            self._send({"error": str(e)}, code=401)
        except Exception as e:  # noqa: BLE001
            self._send({"error": str(e)[:200]}, code=500)


def _require_live_n8n_key() -> None:
    """Refuse startup unless the configured golden n8n key really works.

    Checking presence alone is insufficient: a revoked or expired key looks valid
    until the final live gate, after the build has already consumed time and tokens.
    """
    key = os.environ.get("N8N_API_KEY", "")
    if not key:
        raise SystemExit(
            "N8N_API_KEY absente : démarrage refusé, car aucune livraison ne peut "
            "être prouvée sur le banc n8n. Ajoutez la clé dans .env puis redémarrez."
        )
    try:
        golden = json.load(open(EVAL / "golden_creds.json"))
        status, data = n8n_api(
            golden["n8n_url"], key, "GET", "/workflows?limit=1"
        )
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(
            f"Banc n8n inaccessible au démarrage : {str(exc)[:160]}"
        ) from exc
    if status != 200:
        detail = str((data or {}).get("message") or f"HTTP {status}")[:120]
        raise SystemExit(
            "N8N_API_KEY refusée par le banc n8n au démarrage "
            f"(HTTP {status}: {detail}). Renouvelez la clé dans .env."
        )


def _require_delivery_runtime() -> str:
    """Fail closed unless one explicitly selected delivery path is usable.

    n8n is validated only for legacy deployments which opted into that fallback.
    New deployments require a reviewed managed-action catalog and at least one
    configured managed provider; they never need a customer-visible n8n account.
    """
    if _legacy_n8n_fallback_enabled():
        _require_live_n8n_key()
        return "legacy_n8n"
    if len(_managed_action_catalog()) == 0:
        raise SystemExit(
            "Runtime Fluxo direct indisponible : manifeste d'actions certifiées absent. "
            "Configurez FLUXO_MANAGED_ACTION_CATALOG ou activez explicitement le "
            "fallback n8n historique."
        )
    if not _managed_runtime_providers():
        raise SystemExit(
            "Runtime Fluxo direct indisponible : aucun provider managé certifié. "
            "Configurez Composio/OOMOL (et Modal pour le code) avant le démarrage."
        )
    return "managed"


if __name__ == "__main__":
    if not os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("OPENROUTER_API_KEY absent : créez un fichier .env avant le démarrage.")
    _require_delivery_runtime()
    port = int(os.environ.get("FLUXO_PORT", "8800"))
    # 127.0.0.1 par défaut : en production on reste DERRIÈRE nginx (jamais exposé en direct).
    # Mettre FLUXO_HOST=0.0.0.0 seulement si vraiment nécessaire (déconseillé).
    host = os.environ.get("FLUXO_HOST", "127.0.0.1")
    worker = _start_pipedream_runtime_worker()
    managed_worker = _start_managed_runtime_worker()
    managed_repair_worker = _start_managed_repair_worker()
    print(f"Fluxo sur http://{host}:{port}", flush=True)
    try:
        ThreadingHTTPServer((host, port), H).serve_forever()
    finally:
        if worker is not None:
            worker.stop()
        if managed_worker is not None:
            managed_worker.stop()
        if managed_repair_worker is not None:
            managed_repair_worker.stop()
