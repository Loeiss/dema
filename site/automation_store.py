"""Durable tenant-scoped state for Fluxo managed automations.

The first production slice deliberately stores no provider token and no raw
contact identifier.  Business configuration is encrypted at rest, while
deduplication and outbox identifiers are keyed digests.  SQLite is sufficient
for a single pilot worker; the public API of this module is intentionally small
so Postgres can replace it without changing the runtime contract.
"""
from __future__ import annotations

from collections.abc import Mapping
import base64
import hashlib
import hmac
import json
import os
import pathlib
import re
import sqlite3
import secrets
import time
import uuid
from typing import Any
from datetime import datetime, timezone

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - configuration fails closed
    Fernet = None  # type: ignore[assignment,misc]
    InvalidToken = Exception  # type: ignore[assignment,misc]


ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
_OPAQUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_STATES = {"draft", "active", "paused"}
_RUN_STATES = {"running", "succeeded", "failed"}


class AutomationStoreError(RuntimeError):
    """Raised when durable automation state is unsafe or inconsistent."""


def _opaque(value: Any, name: str) -> str:
    result = str(value or "").strip()
    if not _OPAQUE_RE.fullmatch(result):
        raise AutomationStoreError(f"{name} invalide")
    return result


def _database_path(values: Mapping[str, str]) -> pathlib.Path:
    configured = str(values.get("FLUXO_AUTOMATION_DB") or "").strip()
    return pathlib.Path(configured) if configured else DATA / "fluxo_automations.sqlite3"


def _cipher(values: Mapping[str, str]) -> Any:
    if Fernet is None:
        raise AutomationStoreError("cryptography est requis pour les automatisations")
    raw = str(values.get("FLUXO_AUTOMATION_ENCRYPTION_KEY") or "").strip()
    try:
        return Fernet(raw.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise AutomationStoreError("clé de chiffrement des automatisations invalide") from exc


def _digest_key(values: Mapping[str, str]) -> bytes:
    raw = str(values.get("FLUXO_AUTOMATION_ENCRYPTION_KEY") or "").strip()
    try:
        decoded = base64.urlsafe_b64decode(raw.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise AutomationStoreError("clé de chiffrement des automatisations invalide") from exc
    if len(decoded) != 32:
        raise AutomationStoreError("clé de chiffrement des automatisations invalide")
    return hashlib.sha256(b"fluxo-automation-digests-v1\0" + decoded).digest()


class AutomationStore:
    """Encrypted, workspace-scoped repository for managed runtime state."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        clock: Any = time.time,
    ) -> None:
        self._env = dict(os.environ if env is None else env)
        self._clock = clock
        self._cipher = _cipher(self._env)
        self._digest_secret = _digest_key(self._env)
        self._path = _database_path(self._env)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        if self._path.is_symlink():
            raise AutomationStoreError("base automatisations symbolique refusée")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            self._path.chmod(0o600)
            for suffix in ("-wal", "-shm"):
                sidecar = pathlib.Path(f"{self._path}{suffix}")
                if sidecar.exists():
                    sidecar.chmod(0o600)
        except OSError:
            pass
        return connection

    def _initialize(self) -> None:
        database = self._connect()
        try:
            database.executescript(
                """
                CREATE TABLE IF NOT EXISTS managed_automations (
                  id TEXT PRIMARY KEY,
                  workspace_id TEXT NOT NULL,
                  name TEXT NOT NULL,
                  kind TEXT NOT NULL CHECK(kind = 'hubspot_called_to_sheets_gmail'),
                  state TEXT NOT NULL CHECK(state IN ('draft','active','paused')),
                  interval_seconds INTEGER NOT NULL CHECK(interval_seconds = 1800),
                  config_ciphertext TEXT NOT NULL,
                  next_run_at INTEGER NOT NULL,
                  lease_until INTEGER,
                  current_run_id TEXT,
                  created_at INTEGER NOT NULL,
                  updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS managed_automation_due
                  ON managed_automations(state,next_run_at,lease_until);
                CREATE INDEX IF NOT EXISTS managed_automation_workspace
                  ON managed_automations(workspace_id,created_at);

                CREATE TABLE IF NOT EXISTS managed_runs (
                  id TEXT PRIMARY KEY,
                  automation_id TEXT NOT NULL REFERENCES managed_automations(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL,
                  scheduled_for INTEGER NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('running','succeeded','failed')),
                  started_at INTEGER NOT NULL,
                  finished_at INTEGER,
                  error_category TEXT,
                  contacts_read INTEGER NOT NULL DEFAULT 0,
                  rows_upserted INTEGER NOT NULL DEFAULT 0,
                  emails_sent INTEGER NOT NULL DEFAULT 0,
                  UNIQUE(automation_id, scheduled_for)
                );
                CREATE INDEX IF NOT EXISTS managed_runs_workspace
                  ON managed_runs(workspace_id,started_at DESC);

                CREATE TABLE IF NOT EXISTS managed_processed_contacts (
                  automation_id TEXT NOT NULL REFERENCES managed_automations(id) ON DELETE CASCADE,
                  contact_digest TEXT NOT NULL,
                  version_digest TEXT NOT NULL,
                  processed_at INTEGER NOT NULL,
                  PRIMARY KEY(automation_id,contact_digest)
                );

                CREATE TABLE IF NOT EXISTS managed_outbox (
                  automation_id TEXT NOT NULL REFERENCES managed_automations(id) ON DELETE CASCADE,
                  effect_digest TEXT NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('in_flight','sent','unknown')),
                  created_at INTEGER NOT NULL,
                  updated_at INTEGER NOT NULL,
                  PRIMARY KEY(automation_id,effect_digest)
                );

                CREATE TABLE IF NOT EXISTS managed_provider_usage (
                  period TEXT NOT NULL,
                  workspace_id TEXT NOT NULL,
                  actions INTEGER NOT NULL CHECK(actions >= 0),
                  updated_at INTEGER NOT NULL,
                  PRIMARY KEY(period,workspace_id)
                );

                CREATE TABLE IF NOT EXISTS managed_graphs (
                  id TEXT PRIMARY KEY,
                  workspace_id TEXT NOT NULL,
                  name TEXT NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('draft','active','paused')),
                  trigger_kind TEXT NOT NULL DEFAULT 'schedule'
                    CHECK(trigger_kind IN ('schedule','event')),
                  interval_seconds INTEGER NOT NULL CHECK(interval_seconds >= 60),
                  ir_ciphertext TEXT NOT NULL,
                  next_run_at INTEGER NOT NULL,
                  lease_until INTEGER,
                  current_run_id TEXT,
                  created_at INTEGER NOT NULL,
                  updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS managed_graphs_due
                  ON managed_graphs(state,next_run_at,lease_until);
                CREATE INDEX IF NOT EXISTS managed_graphs_workspace
                  ON managed_graphs(workspace_id,created_at);
                CREATE TABLE IF NOT EXISTS managed_graph_runs (
                  id TEXT PRIMARY KEY,
                  graph_id TEXT NOT NULL REFERENCES managed_graphs(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL,
                  scheduled_for INTEGER NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('running','succeeded','failed')),
                  started_at INTEGER NOT NULL,
                  finished_at INTEGER,
                  error_category TEXT,
                  result_ciphertext TEXT,
                  UNIQUE(graph_id,scheduled_for)
                );
                CREATE INDEX IF NOT EXISTS managed_graph_runs_workspace
                  ON managed_graph_runs(workspace_id,started_at DESC);
                CREATE TABLE IF NOT EXISTS managed_graph_outbox (
                  graph_id TEXT NOT NULL REFERENCES managed_graphs(id) ON DELETE CASCADE,
                  effect_digest TEXT NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('in_flight','sent','unknown')),
                  created_at INTEGER NOT NULL,
                  updated_at INTEGER NOT NULL,
                  PRIMARY KEY(graph_id,effect_digest)
                );
                CREATE TABLE IF NOT EXISTS managed_graph_repairs (
                  id TEXT PRIMARY KEY,
                  graph_id TEXT NOT NULL REFERENCES managed_graphs(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL,
                  run_id TEXT NOT NULL,
                  repair_class TEXT,
                  step_id TEXT,
                  error_category TEXT,
                  state TEXT NOT NULL CHECK(state IN ('queued','processing','resolved','failed')),
                  verification_state TEXT CHECK(verification_state IN ('pending','succeeded','failed')),
                  verification_run_id TEXT,
                  created_at INTEGER NOT NULL,
                  updated_at INTEGER NOT NULL,
                  UNIQUE(graph_id,run_id)
                );
                CREATE INDEX IF NOT EXISTS managed_graph_repairs_pending
                  ON managed_graph_repairs(state,created_at);
                CREATE TABLE IF NOT EXISTS managed_graph_triggers (
                  trigger_id TEXT PRIMARY KEY,
                  graph_id TEXT NOT NULL UNIQUE REFERENCES managed_graphs(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL,
                  provider TEXT NOT NULL,
                  operation TEXT NOT NULL,
                  trigger_slug TEXT NOT NULL,
                  created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS managed_graph_triggers_workspace
                  ON managed_graph_triggers(workspace_id,created_at);
                CREATE TABLE IF NOT EXISTS managed_graph_events (
                  id TEXT PRIMARY KEY,
                  message_id TEXT NOT NULL UNIQUE,
                  trigger_id TEXT NOT NULL REFERENCES managed_graph_triggers(trigger_id) ON DELETE CASCADE,
                  graph_id TEXT NOT NULL REFERENCES managed_graphs(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL,
                  payload_ciphertext TEXT NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed')),
                  lease_until INTEGER,
                  run_id TEXT,
                  received_at INTEGER NOT NULL,
                  finished_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS managed_graph_events_pending
                  ON managed_graph_events(state,lease_until,received_at);
                CREATE TABLE IF NOT EXISTS managed_public_webhooks (
                  webhook_id TEXT PRIMARY KEY,
                  graph_id TEXT NOT NULL UNIQUE REFERENCES managed_graphs(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL,
                  secret_digest TEXT,
                  created_at INTEGER NOT NULL,
                  updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS managed_public_webhooks_workspace
                  ON managed_public_webhooks(workspace_id,created_at);
                """
            )
            graph_columns = {
                str(row[1]) for row in database.execute("PRAGMA table_info(managed_graphs)")
            }
            if "trigger_kind" not in graph_columns:
                database.execute(
                    "ALTER TABLE managed_graphs ADD COLUMN trigger_kind TEXT NOT NULL DEFAULT 'schedule'"
                )
            repair_columns = {
                str(row[1]) for row in database.execute(
                    "PRAGMA table_info(managed_graph_repairs)"
                )
            }
            if "step_id" not in repair_columns:
                database.execute(
                    "ALTER TABLE managed_graph_repairs ADD COLUMN step_id TEXT"
                )
            if "error_category" not in repair_columns:
                database.execute(
                    "ALTER TABLE managed_graph_repairs ADD COLUMN error_category TEXT"
                )
            if "verification_state" not in repair_columns:
                database.execute(
                    "ALTER TABLE managed_graph_repairs ADD COLUMN verification_state TEXT"
                )
            if "verification_run_id" not in repair_columns:
                database.execute(
                    "ALTER TABLE managed_graph_repairs ADD COLUMN verification_run_id TEXT"
                )
        finally:
            database.close()

    def _encrypt(self, config: Mapping[str, Any]) -> str:
        try:
            plaintext = json.dumps(dict(config), separators=(",", ":"), allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise AutomationStoreError("configuration non JSON") from exc
        if len(plaintext) > 100_000:
            raise AutomationStoreError("configuration trop volumineuse")
        return self._cipher.encrypt(plaintext).decode("ascii")

    def _decrypt(self, ciphertext: str) -> dict[str, Any]:
        try:
            value = json.loads(self._cipher.decrypt(ciphertext.encode("ascii")).decode("utf-8"))
        except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AutomationStoreError("configuration chiffrée illisible") from exc
        if not isinstance(value, dict):
            raise AutomationStoreError("configuration chiffrée invalide")
        return value

    def _digest(self, domain: str, *parts: str) -> str:
        message = "\0".join((domain, *map(str, parts))).encode("utf-8")
        return hmac.new(self._digest_secret, message, hashlib.sha256).hexdigest()

    @staticmethod
    def _positive_limit(value: Any, default: int, name: str) -> int:
        try:
            result = int(str(value if value not in {None, ""} else default))
        except (TypeError, ValueError) as exc:
            raise AutomationStoreError(f"{name} invalide") from exc
        if not 1 <= result <= 10_000_000:
            raise AutomationStoreError(f"{name} invalide")
        return result

    @staticmethod
    def _public_automation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "kind": str(row["kind"]),
            "state": str(row["state"]),
            "interval_seconds": int(row["interval_seconds"]),
            "next_run_at": int(row["next_run_at"]),
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def create(
        self,
        workspace_id: str,
        name: str,
        config: Mapping[str, Any],
        *,
        activate: bool = False,
    ) -> dict[str, Any]:
        """Create one encrypted 30-minute automation for a workspace."""
        workspace = _opaque(workspace_id, "workspace_id")
        title = str(name or "").strip()
        if not title or len(title) > 160:
            raise AutomationStoreError("nom invalide")
        now = int(self._clock())
        automation_id = str(uuid.uuid4())
        state = "active" if activate else "draft"
        database = self._connect()
        try:
            database.execute(
                """INSERT INTO managed_automations(
                       id,workspace_id,name,kind,state,interval_seconds,config_ciphertext,
                       next_run_at,created_at,updated_at)
                   VALUES(?,?,?,?,?,1800,?,?,?,?)""",
                (
                    automation_id, workspace, title, "hubspot_called_to_sheets_gmail",
                    state, self._encrypt(config), now, now, now,
                ),
            )
            row = database.execute(
                "SELECT * FROM managed_automations WHERE id=?", (automation_id,),
            ).fetchone()
            assert row is not None
            return self._public_automation(row)
        finally:
            database.close()

    def list(self, workspace_id: str) -> list[dict[str, Any]]:
        """List only safe metadata for the authenticated workspace."""
        workspace = _opaque(workspace_id, "workspace_id")
        database = self._connect()
        try:
            rows = database.execute(
                """SELECT * FROM managed_automations WHERE workspace_id=?
                   ORDER BY created_at DESC,id""", (workspace,),
            ).fetchall()
            return [self._public_automation(row) for row in rows]
        finally:
            database.close()

    def get(self, workspace_id: str, automation_id: str) -> dict[str, Any] | None:
        """Return safe automation metadata when workspace ownership matches."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(automation_id, "automation_id")
        database = self._connect()
        try:
            row = database.execute(
                "SELECT * FROM managed_automations WHERE id=? AND workspace_id=?",
                (identifier, workspace),
            ).fetchone()
            return self._public_automation(row) if row is not None else None
        finally:
            database.close()

    def private_config(self, workspace_id: str, automation_id: str) -> dict[str, Any]:
        """Decrypt configuration for the trusted worker/activation boundary only."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(automation_id, "automation_id")
        database = self._connect()
        try:
            row = database.execute(
                """SELECT config_ciphertext FROM managed_automations
                   WHERE id=? AND workspace_id=?""", (identifier, workspace),
            ).fetchone()
            if row is None:
                raise LookupError("automatisation introuvable")
            return self._decrypt(str(row["config_ciphertext"]))
        finally:
            database.close()

    def set_state(self, workspace_id: str, automation_id: str, state: str) -> dict[str, Any]:
        """Activate or pause exactly one workspace-owned automation."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(automation_id, "automation_id")
        normalized = str(state or "").strip().lower()
        if normalized not in {"active", "paused"}:
            raise AutomationStoreError("état invalide")
        now = int(self._clock())
        database = self._connect()
        try:
            cursor = database.execute(
                """UPDATE managed_automations SET state=?,updated_at=?,
                       next_run_at=CASE WHEN ?='active' THEN ? ELSE next_run_at END
                   WHERE id=? AND workspace_id=?""",
                (normalized, now, normalized, now, identifier, workspace),
            )
            if cursor.rowcount != 1:
                raise LookupError("automatisation introuvable")
            row = database.execute(
                "SELECT * FROM managed_automations WHERE id=?", (identifier,),
            ).fetchone()
            assert row is not None
            return self._public_automation(row)
        finally:
            database.close()

    def assert_active(self, workspace_id: str, automation_id: str) -> None:
        """Fail before a side effect when an operator paused the automation."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(automation_id, "automation_id")
        database = self._connect()
        try:
            row = database.execute(
                """SELECT state FROM managed_automations
                   WHERE id=? AND workspace_id=?""", (identifier, workspace),
            ).fetchone()
            if row is None:
                raise LookupError("automatisation introuvable")
            if str(row["state"]) != "active":
                raise AutomationStoreError("automation_paused")
        finally:
            database.close()

    def claim_due(self, *, lease_seconds: int = 300) -> dict[str, Any] | None:
        """Atomically lease one due automation and return its decrypted config."""
        if not 30 <= int(lease_seconds) <= 3600:
            raise AutomationStoreError("durée de lease invalide")
        now = int(self._clock())
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT * FROM managed_automations
                   WHERE state='active' AND next_run_at<=?
                     AND (lease_until IS NULL OR lease_until<=?)
                   ORDER BY next_run_at,id LIMIT 1""", (now, now),
            ).fetchone()
            if row is None:
                database.execute("COMMIT")
                return None
            run_id = str(row["current_run_id"] or "")
            if run_id:
                run = database.execute(
                    "SELECT * FROM managed_runs WHERE id=? AND state='running'", (run_id,),
                ).fetchone()
            else:
                run = None
            if run is None:
                run_id = str(uuid.uuid4())
                database.execute(
                    """INSERT INTO managed_runs(
                           id,automation_id,workspace_id,scheduled_for,state,started_at)
                       VALUES(?,?,?,?,?,?)""",
                    (run_id, row["id"], row["workspace_id"], row["next_run_at"], "running", now),
                )
            database.execute(
                """UPDATE managed_automations SET lease_until=?,current_run_id=?,updated_at=?
                   WHERE id=?""", (now + int(lease_seconds), run_id, now, row["id"]),
            )
            database.execute("COMMIT")
            return {
                "automation_id": str(row["id"]),
                "workspace_id": str(row["workspace_id"]),
                "run_id": run_id,
                "scheduled_for": int(row["next_run_at"]),
                "config": self._decrypt(str(row["config_ciphertext"])),
            }
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def finish_run(
        self,
        workspace_id: str,
        automation_id: str,
        run_id: str,
        *,
        state: str,
        error_category: str | None = None,
        contacts_read: int = 0,
        rows_upserted: int = 0,
        emails_sent: int = 0,
    ) -> None:
        """Settle a leased run and schedule the next 30-minute slot."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(automation_id, "automation_id")
        run = _opaque(run_id, "run_id")
        normalized = str(state or "")
        if normalized not in _RUN_STATES - {"running"}:
            raise AutomationStoreError("état final invalide")
        counts = (contacts_read, rows_upserted, emails_sent)
        if any(not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 1_000_000
               for value in counts):
            raise AutomationStoreError("compteur invalide")
        category = str(error_category or "")[:80] or None
        now = int(self._clock())
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT a.next_run_at FROM managed_automations a
                   JOIN managed_runs r ON r.automation_id=a.id
                   WHERE a.id=? AND a.workspace_id=? AND r.id=? AND r.workspace_id=?
                     AND r.state='running' AND a.current_run_id=?""",
                (identifier, workspace, run, workspace, run),
            ).fetchone()
            if row is None:
                raise LookupError("run actif introuvable")
            next_run = int(row["next_run_at"])
            while next_run <= now:
                next_run += 1800
            database.execute(
                """UPDATE managed_runs SET state=?,finished_at=?,error_category=?,
                       contacts_read=?,rows_upserted=?,emails_sent=? WHERE id=?""",
                (normalized, now, category, *counts, run),
            )
            database.execute(
                """UPDATE managed_automations SET next_run_at=?,lease_until=NULL,
                       current_run_id=NULL,updated_at=? WHERE id=?""",
                (next_run, now, identifier),
            )
            database.execute("COMMIT")
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def contact_is_current(
        self, automation_id: str, contact_id: str, source_version: str,
    ) -> bool:
        """Check an HMAC-only contact/version marker."""
        identifier = _opaque(automation_id, "automation_id")
        contact = self._digest("contact", identifier, str(contact_id))
        version = self._digest("version", identifier, str(source_version))
        database = self._connect()
        try:
            row = database.execute(
                """SELECT version_digest FROM managed_processed_contacts
                   WHERE automation_id=? AND contact_digest=?""", (identifier, contact),
            ).fetchone()
            return row is not None and hmac.compare_digest(str(row["version_digest"]), version)
        finally:
            database.close()

    def mark_contact_processed(
        self, automation_id: str, contact_id: str, source_version: str,
    ) -> None:
        """Persist an HMAC-only marker after a successful idempotent upsert."""
        identifier = _opaque(automation_id, "automation_id")
        contact = self._digest("contact", identifier, str(contact_id))
        version = self._digest("version", identifier, str(source_version))
        database = self._connect()
        try:
            database.execute(
                """INSERT INTO managed_processed_contacts(
                       automation_id,contact_digest,version_digest,processed_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(automation_id,contact_digest) DO UPDATE SET
                     version_digest=excluded.version_digest,
                     processed_at=excluded.processed_at""",
                (identifier, contact, version, int(self._clock())),
            )
        finally:
            database.close()

    def prepare_outbox(self, automation_id: str, business_key: str) -> str | None:
        """Reserve one irreversible notification; existing keys are never retried."""
        identifier = _opaque(automation_id, "automation_id")
        digest = self._digest("outbox", identifier, str(business_key))
        now = int(self._clock())
        database = self._connect()
        try:
            cursor = database.execute(
                """INSERT OR IGNORE INTO managed_outbox(
                       automation_id,effect_digest,state,created_at,updated_at)
                   VALUES(?,?,'in_flight',?,?)""", (identifier, digest, now, now),
            )
            return digest if cursor.rowcount == 1 else None
        finally:
            database.close()

    def settle_outbox(self, automation_id: str, effect_digest: str, *, sent: bool) -> None:
        """Mark a prepared notification sent or ambiguous; neither state retries."""
        identifier = _opaque(automation_id, "automation_id")
        digest = str(effect_digest or "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise AutomationStoreError("outbox invalide")
        database = self._connect()
        try:
            cursor = database.execute(
                """UPDATE managed_outbox SET state=?,updated_at=?
                   WHERE automation_id=? AND effect_digest=? AND state='in_flight'""",
                ("sent" if sent else "unknown", int(self._clock()), identifier, digest),
            )
            if cursor.rowcount != 1:
                raise LookupError("outbox introuvable")
        finally:
            database.close()

    def reserve_provider_action(self, workspace_id: str) -> dict[str, int | str]:
        """Atomically consume one provider action under global and tenant caps.

        A reservation is intentionally not refunded: a timed-out upstream call
        may already have consumed a Pipedream credit.
        """
        workspace = _opaque(workspace_id, "workspace_id")
        global_limit = self._positive_limit(
            self._env.get("FLUXO_MANAGED_MONTHLY_ACTION_LIMIT")
            or self._env.get("FLUXO_PIPEDREAM_MONTHLY_ACTION_LIMIT"), 9_000,
            "limite provider globale",
        )
        workspace_limit = self._positive_limit(
            self._env.get("FLUXO_MANAGED_WORKSPACE_ACTION_LIMIT")
            or self._env.get("FLUXO_PIPEDREAM_WORKSPACE_ACTION_LIMIT"), 2_000,
            "limite provider workspace",
        )
        now = int(self._clock())
        period = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            total = int(database.execute(
                "SELECT COALESCE(SUM(actions),0) FROM managed_provider_usage WHERE period=?",
                (period,),
            ).fetchone()[0])
            row = database.execute(
                """SELECT actions FROM managed_provider_usage
                   WHERE period=? AND workspace_id=?""", (period, workspace),
            ).fetchone()
            current = int(row["actions"]) if row is not None else 0
            if total >= global_limit:
                raise AutomationStoreError("provider_global_budget_exhausted")
            if current >= workspace_limit:
                raise AutomationStoreError("provider_workspace_budget_exhausted")
            database.execute(
                """INSERT INTO managed_provider_usage(period,workspace_id,actions,updated_at)
                   VALUES(?,?,1,?) ON CONFLICT(period,workspace_id) DO UPDATE SET
                     actions=actions+1,updated_at=excluded.updated_at""",
                (period, workspace, now),
            )
            database.execute("COMMIT")
            return {
                "period": period,
                "global_remaining": global_limit - total - 1,
                "workspace_remaining": workspace_limit - current - 1,
            }
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def provider_usage_status(self, workspace_id: str) -> dict[str, int | str]:
        """Return current tenant usage without exposing any other workspace."""
        workspace = _opaque(workspace_id, "workspace_id")
        workspace_limit = self._positive_limit(
            self._env.get("FLUXO_MANAGED_WORKSPACE_ACTION_LIMIT")
            or self._env.get("FLUXO_PIPEDREAM_WORKSPACE_ACTION_LIMIT"), 2_000,
            "limite provider workspace",
        )
        now = int(self._clock())
        period = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")
        with self._connect() as database:
            row = database.execute(
                """SELECT actions FROM managed_provider_usage
                   WHERE period=? AND workspace_id=?""", (period, workspace),
            ).fetchone()
        used = int(row["actions"] or 0) if row is not None else 0
        return {
            "period": period, "used": used, "limit": workspace_limit,
            "remaining": max(0, workspace_limit - used),
        }

    def list_runs(self, workspace_id: str, automation_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return safe run telemetry scoped to one workspace and automation."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(automation_id, "automation_id")
        bounded = min(max(int(limit), 1), 100)
        database = self._connect()
        try:
            rows = database.execute(
                """SELECT r.id,r.scheduled_for,r.state,r.started_at,r.finished_at,
                          r.error_category,r.contacts_read,r.rows_upserted,r.emails_sent
                   FROM managed_runs r JOIN managed_automations a ON a.id=r.automation_id
                   WHERE r.automation_id=? AND r.workspace_id=? AND a.workspace_id=?
                   ORDER BY r.started_at DESC,r.id LIMIT ?""",
                (identifier, workspace, workspace, bounded),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            database.close()

    def create_graph(self, workspace_id: str, name: str, automation: Any,
                     *, activate: bool = False) -> dict[str, Any]:
        """Persist a validated provider-neutral IR with a durable schedule."""
        try:
            from eval.automation_ir import AutomationIR, TriggerKind
        except ImportError:  # pragma: no cover
            from automation_ir import AutomationIR, TriggerKind
        if not isinstance(automation, AutomationIR):
            # The legacy server can import eval modules both as ``automation_ir``
            # and ``eval.automation_ir``. Rebuild across that module boundary
            # instead of trusting duck typing; ``from_dict`` performs the full
            # secret, graph and version validation again.
            try:
                automation = AutomationIR.from_dict(automation.to_dict())
            except (AttributeError, TypeError, ValueError) as exc:
                raise AutomationStoreError("IR validée requise") from exc
        workspace = _opaque(workspace_id, "workspace_id")
        title = str(name or "").strip()
        if not title or len(title) > 160:
            raise AutomationStoreError("nom invalide")
        if automation.trigger.kind not in {TriggerKind.SCHEDULE, TriggerKind.EVENT}:
            raise AutomationStoreError("déclencheur durable requis")
        interval = (
            int(automation.trigger.config["interval_seconds"])
            if automation.trigger.kind is TriggerKind.SCHEDULE else 60
        )
        trigger_kind = automation.trigger.kind.value
        now = int(self._clock())
        identifier = str(uuid.uuid4())
        state = "active" if activate else "draft"
        ciphertext = self._encrypt({"ir": automation.to_dict()})
        database = self._connect()
        try:
            database.execute(
                """INSERT INTO managed_graphs(id,workspace_id,name,state,trigger_kind,interval_seconds,
                       ir_ciphertext,next_run_at,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (identifier, workspace, title, state, trigger_kind, interval,
                 ciphertext, now, now, now),
            )
            return {"id": identifier, "name": title, "state": state,
                    "trigger_kind": trigger_kind,
                    "interval_seconds": interval, "next_run_at": now}
        finally:
            database.close()

    def list_graphs(self, workspace_id: str) -> list[dict[str, Any]]:
        """Return graph metadata for one authenticated workspace."""
        workspace = _opaque(workspace_id, "workspace_id")
        with self._connect() as database:
            rows = database.execute(
                """SELECT g.id,g.name,g.state,g.trigger_kind,g.interval_seconds,
                          g.next_run_at,g.created_at,g.updated_at,
                          CASE WHEN w.webhook_id IS NULL THEN 0 ELSE 1 END AS public_webhook
                   FROM managed_graphs g LEFT JOIN managed_public_webhooks w ON w.graph_id=g.id
                   WHERE g.workspace_id=? ORDER BY g.created_at DESC""",
                (workspace,),
            ).fetchall()
        return [dict(row) for row in rows]

    def bind_graph_trigger(
        self, workspace_id: str, graph_id: str, *, trigger_id: str,
        provider: str, operation: str, trigger_slug: str,
    ) -> None:
        """Bind one provider trigger instance to exactly one tenant graph."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        trigger = _opaque(trigger_id, "trigger_id")
        provider_id = _opaque(provider, "provider")
        operation_id = _opaque(operation, "operation")
        slug = _opaque(trigger_slug, "trigger_slug")
        now = int(self._clock())
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            owner = database.execute(
                "SELECT trigger_kind FROM managed_graphs WHERE id=? AND workspace_id=?",
                (graph, workspace),
            ).fetchone()
            if owner is None:
                raise LookupError("automatisation introuvable")
            if str(owner["trigger_kind"]) != "event":
                raise AutomationStoreError("automatisation non événementielle")
            database.execute(
                """INSERT INTO managed_graph_triggers(
                       trigger_id,graph_id,workspace_id,provider,operation,trigger_slug,created_at
                   ) VALUES(?,?,?,?,?,?,?)""",
                (trigger, graph, workspace, provider_id, operation_id, slug, now),
            )
            database.execute("COMMIT")
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def bind_public_webhook(self, workspace_id: str, graph_id: str) -> dict[str, str]:
        """Bind a local event graph and return no reusable secret."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        identifier = f"wh_{secrets.token_urlsafe(24)}"
        now = int(self._clock())
        with self._connect() as database:
            database.execute("BEGIN IMMEDIATE")
            owner = database.execute(
                "SELECT trigger_kind FROM managed_graphs WHERE id=? AND workspace_id=?",
                (graph, workspace),
            ).fetchone()
            if owner is None:
                database.execute("ROLLBACK")
                raise LookupError("automatisation introuvable")
            if str(owner["trigger_kind"]) != "event":
                database.execute("ROLLBACK")
                raise AutomationStoreError("automatisation non événementielle")
            database.execute(
                """INSERT INTO managed_graph_triggers(
                     trigger_id,graph_id,workspace_id,provider,operation,trigger_slug,created_at
                   ) VALUES(?,?,?,?,?,?,?)""",
                (identifier, graph, workspace, "fluxo", "fluxo.public_webhook",
                 "FLUXO_PUBLIC_WEBHOOK", now),
            )
            database.execute(
                """INSERT INTO managed_public_webhooks(
                     webhook_id,graph_id,workspace_id,secret_digest,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?)""",
                (identifier, graph, workspace, None, now, now),
            )
            database.execute("COMMIT")
        return {"webhook_id": identifier}

    def rotate_public_webhook_secret(
        self, workspace_id: str, graph_id: str,
    ) -> dict[str, str]:
        """Create a new webhook secret, returned once and stored only as a digest."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        secret = secrets.token_urlsafe(32)
        now = int(self._clock())
        with self._connect() as database:
            row = database.execute(
                """SELECT webhook_id FROM managed_public_webhooks
                   WHERE graph_id=? AND workspace_id=?""",
                (graph, workspace),
            ).fetchone()
            if row is None:
                raise LookupError("webhook introuvable")
            digest = self._digest("public-webhook-secret", str(row["webhook_id"]), secret)
            database.execute(
                """UPDATE managed_public_webhooks SET secret_digest=?,updated_at=?
                   WHERE graph_id=? AND workspace_id=?""",
                (digest, now, graph, workspace),
            )
        return {"webhook_id": str(row["webhook_id"]), "secret": secret}

    def enqueue_public_webhook(
        self, webhook_id: str, secret: str, *, message_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, bool]:
        """Authenticate and enqueue one local webhook without revealing ownership."""
        webhook = _opaque(webhook_id, "webhook_id")
        supplied_message = _opaque(message_id, "message_id")
        supplied = str(secret or "")
        if len(supplied) < 32 or len(supplied) > 200:
            raise LookupError("webhook inconnu")
        now = int(self._clock())
        encrypted = self._encrypt({"data": dict(payload)})
        with self._connect() as database:
            database.execute("BEGIN IMMEDIATE")
            binding = database.execute(
                """SELECT w.graph_id,w.workspace_id,w.secret_digest,g.state
                   FROM managed_public_webhooks w JOIN managed_graphs g ON g.id=w.graph_id
                   WHERE w.webhook_id=?""", (webhook,),
            ).fetchone()
            expected = self._digest("public-webhook-secret", webhook, supplied)
            if (binding is None or not binding["secret_digest"]
                    or not hmac.compare_digest(str(binding["secret_digest"]), expected)):
                database.execute("ROLLBACK")
                raise LookupError("webhook inconnu")
            message = "pub_" + self._digest(
                "public-webhook-message", webhook, supplied_message,
            )
            existing = database.execute(
                "SELECT id FROM managed_graph_events WHERE message_id=?", (message,),
            ).fetchone()
            if existing is not None:
                database.execute("COMMIT")
                return {"accepted": True, "duplicate": True}
            if str(binding["state"]) != "active":
                database.execute("COMMIT")
                return {"accepted": False, "duplicate": False}
            database.execute(
                """INSERT INTO managed_graph_events(
                     id,message_id,trigger_id,graph_id,workspace_id,payload_ciphertext,
                     state,received_at)
                   VALUES(?,?,?,?,?,?, 'queued',?)""",
                (str(uuid.uuid4()), message, webhook, binding["graph_id"],
                 binding["workspace_id"], encrypted, now),
            )
            database.execute("COMMIT")
        return {"accepted": True, "duplicate": False}

    def enqueue_graph_event(
        self, *, message_id: str, trigger_id: str, trigger_slug: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist one authenticated event once, scoped by its trigger binding."""
        message = _opaque(message_id, "message_id")
        trigger = _opaque(trigger_id, "trigger_id")
        slug = _opaque(trigger_slug, "trigger_slug")
        now = int(self._clock())
        encrypted = self._encrypt({"data": dict(payload)})
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            binding = database.execute(
                """SELECT t.graph_id,t.workspace_id,t.trigger_slug,g.state
                   FROM managed_graph_triggers t JOIN managed_graphs g ON g.id=t.graph_id
                   WHERE t.trigger_id=?""", (trigger,),
            ).fetchone()
            if binding is None or str(binding["trigger_slug"]) != slug:
                raise LookupError("déclencheur inconnu")
            existing = database.execute(
                "SELECT id,state FROM managed_graph_events WHERE message_id=?", (message,),
            ).fetchone()
            if existing is not None:
                database.execute("COMMIT")
                return {"accepted": True, "duplicate": True}
            if str(binding["state"]) != "active":
                database.execute("COMMIT")
                return {"accepted": False, "duplicate": False}
            database.execute(
                """INSERT INTO managed_graph_events(
                       id,message_id,trigger_id,graph_id,workspace_id,payload_ciphertext,
                       state,received_at
                   ) VALUES(?,?,?,?,?,?, 'queued',?)""",
                (str(uuid.uuid4()), message, trigger, binding["graph_id"],
                 binding["workspace_id"], encrypted, now),
            )
            database.execute("COMMIT")
            return {"accepted": True, "duplicate": False}
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def delete_draft_graph(self, workspace_id: str, graph_id: str) -> bool:
        """Delete only an owned draft graph during an incomplete publication.

        Active or previously executed graphs are never eligible for compensation.
        """
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(graph_id, "graph_id")
        with self._connect() as database:
            database.execute("BEGIN IMMEDIATE")
            runs = database.execute(
                "SELECT 1 FROM managed_graph_runs WHERE graph_id=? LIMIT 1",
                (identifier,),
            ).fetchone()
            if runs is not None:
                database.execute("ROLLBACK")
                return False
            cursor = database.execute(
                "DELETE FROM managed_graphs WHERE id=? AND workspace_id=? AND state='draft'",
                (identifier, workspace),
            )
            database.execute("COMMIT")
            return cursor.rowcount == 1

    def graph_automation(self, workspace_id: str, graph_id: str) -> Any:
        """Decrypt one tenant-owned immutable graph for an internal compiler."""
        try:
            from eval.automation_ir import AutomationIR
        except ImportError:  # pragma: no cover
            from automation_ir import AutomationIR
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        with self._connect() as database:
            row = database.execute(
                "SELECT ir_ciphertext FROM managed_graphs WHERE id=? AND workspace_id=?",
                (graph, workspace),
            ).fetchone()
        if row is None:
            raise LookupError("automatisation introuvable")
        payload = self._decrypt(str(row["ir_ciphertext"]))
        try:
            return AutomationIR.from_dict(payload["ir"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AutomationStoreError("IR chiffrée invalide") from exc

    def set_graph_state(self, workspace_id: str, graph_id: str, state: str) -> dict[str, Any]:
        """Activate or pause one tenant-owned graph."""
        workspace = _opaque(workspace_id, "workspace_id")
        identifier = _opaque(graph_id, "graph_id")
        normalized = str(state).lower()
        if normalized not in {"active", "paused"}:
            raise AutomationStoreError("état invalide")
        now = int(self._clock())
        with self._connect() as database:
            cursor = database.execute(
                """UPDATE managed_graphs SET state=?,updated_at=?,
                       next_run_at=CASE WHEN ?='active' THEN ? ELSE next_run_at END
                   WHERE id=? AND workspace_id=?""",
                (normalized, now, normalized, now, identifier, workspace),
            )
            if cursor.rowcount != 1:
                raise LookupError("automatisation introuvable")
            row = database.execute(
                """SELECT id,name,state,interval_seconds,next_run_at,created_at,updated_at
                   FROM managed_graphs WHERE id=?""", (identifier,),
            ).fetchone()
        return dict(row)

    def list_graph_runs(
        self, workspace_id: str, graph_id: str, *, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return tenant-scoped operational metadata, never decrypted outputs."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        bounded = min(max(int(limit), 1), 100)
        with self._connect() as database:
            rows = database.execute(
                """SELECT r.id,r.scheduled_for,r.state,r.started_at,r.finished_at,
                          r.error_category
                   FROM managed_graph_runs r JOIN managed_graphs g ON g.id=r.graph_id
                   WHERE r.graph_id=? AND r.workspace_id=? AND g.workspace_id=?
                   ORDER BY r.started_at DESC,r.id LIMIT ?""",
                (graph, workspace, workspace, bounded),
            ).fetchall()
        return [dict(row) for row in rows]

    def graph_dashboard(self, workspace_id: str, graph_id: str) -> dict[str, Any]:
        """Aggregate health counters without exposing step data or provider payloads."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        with self._connect() as database:
            owner = database.execute(
                "SELECT state,next_run_at FROM managed_graphs WHERE id=? AND workspace_id=?",
                (graph, workspace),
            ).fetchone()
            if owner is None:
                raise LookupError("automatisation introuvable")
            row = database.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN state='succeeded' THEN 1 ELSE 0 END) AS succeeded,
                          SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END) AS failed,
                          MAX(finished_at) AS last_finished_at
                   FROM managed_graph_runs WHERE graph_id=? AND workspace_id=?""",
                (graph, workspace),
            ).fetchone()
            repair_rows = database.execute(
                """SELECT state,verification_state,COUNT(*) AS count,
                          MAX(updated_at) AS latest_at
                   FROM managed_graph_repairs WHERE graph_id=? AND workspace_id=?
                   GROUP BY state,verification_state""", (graph, workspace),
            ).fetchall()
            repair_counts = {
                "queued": 0, "processing": 0, "resolved": 0, "failed": 0,
            }
            verification_counts = {"pending": 0, "succeeded": 0, "failed": 0}
            repair_latest_at = None
            for repair_row in repair_rows:
                repair_counts[str(repair_row["state"])] += int(repair_row["count"] or 0)
                verification = str(repair_row["verification_state"] or "")
                if verification in verification_counts:
                    verification_counts[verification] += int(repair_row["count"] or 0)
                latest_at = int(repair_row["latest_at"] or 0) or None
                if latest_at is not None:
                    repair_latest_at = max(repair_latest_at or 0, latest_at)
        return {
            "state": str(owner["state"]), "next_run_at": int(owner["next_run_at"]),
            "runs": int(row["total"] or 0), "succeeded": int(row["succeeded"] or 0),
            "failed": int(row["failed"] or 0),
            "last_finished_at": int(row["last_finished_at"] or 0) or None,
            "repairs_pending": repair_counts["queued"] + repair_counts["processing"],
            "repairs": repair_counts,
            "repair_verifications": verification_counts,
            "last_repair_at": repair_latest_at,
            "provider_actions": self.provider_usage_status(workspace),
        }

    def claim_due_graph(self, *, lease_seconds: int = 300) -> dict[str, Any] | None:
        """Lease one due graph; an expired lease resumes the same logical slot."""
        if not 30 <= lease_seconds <= 3600:
            raise AutomationStoreError("durée de lease invalide")
        try:
            from eval.automation_ir import AutomationIR
        except ImportError:  # pragma: no cover
            from automation_ir import AutomationIR
        now = int(self._clock())
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT * FROM managed_graphs WHERE state='active'
                   AND trigger_kind='schedule' AND next_run_at<=?
                   AND (lease_until IS NULL OR lease_until<=?)
                   ORDER BY next_run_at,id LIMIT 1""", (now, now),
            ).fetchone()
            if row is None:
                database.execute("COMMIT")
                return None
            run_id = str(row["current_run_id"] or "")
            run = database.execute(
                "SELECT id,started_at FROM managed_graph_runs WHERE id=? AND state='running'",
                (run_id,),
            ).fetchone() if run_id else None
            resumed = run is not None
            if run is None:
                run_id = str(uuid.uuid4())
                database.execute(
                    """INSERT INTO managed_graph_runs(id,graph_id,workspace_id,scheduled_for,state,started_at)
                       VALUES(?,?,?,?, 'running',?)""",
                    (run_id, row["id"], row["workspace_id"], row["next_run_at"], now),
                )
                run_started_at = now
            else:
                run_started_at = int(run["started_at"])
            database.execute(
                "UPDATE managed_graphs SET lease_until=?,current_run_id=?,updated_at=? WHERE id=?",
                (now + lease_seconds, run_id, now, row["id"]),
            )
            database.execute("COMMIT")
            payload = self._decrypt(str(row["ir_ciphertext"]))
            return {"graph_id": str(row["id"]), "workspace_id": str(row["workspace_id"]),
                    "run_id": run_id, "scheduled_for": int(row["next_run_at"]),
                    "run_started_at": run_started_at, "claimed_at": now,
                    "resumed": resumed,
                    "automation": AutomationIR.from_dict(payload["ir"])}
        except Exception:
            try: database.execute("ROLLBACK")
            except sqlite3.OperationalError: pass
            raise
        finally:
            database.close()

    def claim_graph_event(self, *, lease_seconds: int = 300) -> dict[str, Any] | None:
        """Lease one authenticated event and create its durable run record."""
        if not 30 <= lease_seconds <= 3600:
            raise AutomationStoreError("durée de lease invalide")
        try:
            from eval.automation_ir import AutomationIR
        except ImportError:  # pragma: no cover
            from automation_ir import AutomationIR
        now = int(self._clock())
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT e.*,g.ir_ciphertext FROM managed_graph_events e
                   JOIN managed_graphs g ON g.id=e.graph_id
                   WHERE g.state='active' AND e.state IN ('queued','running')
                     AND e.received_at<=?
                     AND (e.state='queued' OR e.lease_until<=?)
                   ORDER BY e.received_at,e.id LIMIT 1""", (now, now),
            ).fetchone()
            if row is None:
                database.execute("COMMIT")
                return None
            run_id = str(row["run_id"] or "")
            running = database.execute(
                "SELECT id,started_at FROM managed_graph_runs WHERE id=? AND state='running'",
                (run_id,),
            ).fetchone() if run_id else None
            resumed = running is not None
            if running is None:
                run_id = str(uuid.uuid4())
                scheduled_for = int(row["received_at"])
                while database.execute(
                    "SELECT 1 FROM managed_graph_runs WHERE graph_id=? AND scheduled_for=?",
                    (row["graph_id"], scheduled_for),
                ).fetchone() is not None:
                    scheduled_for += 1
                database.execute(
                    """INSERT INTO managed_graph_runs(
                           id,graph_id,workspace_id,scheduled_for,state,started_at
                       ) VALUES(?,?,?,?, 'running',?)""",
                    (run_id, row["graph_id"], row["workspace_id"], scheduled_for, now),
                )
                run_started_at = now
            else:
                run_started_at = int(running["started_at"])
            database.execute(
                """UPDATE managed_graph_events SET state='running',lease_until=?,run_id=?
                   WHERE id=?""", (now + lease_seconds, run_id, row["id"]),
            )
            database.execute("COMMIT")
            ir_payload = self._decrypt(str(row["ir_ciphertext"]))
            event_payload = self._decrypt(str(row["payload_ciphertext"]))
            return {
                "event_id": str(row["id"]), "graph_id": str(row["graph_id"]),
                "workspace_id": str(row["workspace_id"]), "run_id": run_id,
                "run_started_at": run_started_at, "claimed_at": now,
                "resumed": resumed,
                "automation": AutomationIR.from_dict(ir_payload["ir"]),
                "trigger_payload": event_payload["data"],
            }
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def finish_graph_event(
        self, workspace_id: str, graph_id: str, event_id: str, run_id: str,
        *, state: str, result: Mapping[str, Any],
        retry_delay_seconds: int | None = None,
    ) -> dict[str, str] | None:
        """Settle an event or durably defer its same logical run."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        event = _opaque(event_id, "event_id")
        run = _opaque(run_id, "run_id")
        normalized = str(state)
        if normalized not in {"succeeded", "failed"}:
            raise AutomationStoreError("état final invalide")
        if retry_delay_seconds is not None and not 1 <= int(retry_delay_seconds) <= 3600:
            raise AutomationStoreError("délai retry invalide")
        now = int(self._clock())
        safe_steps = [{
            "step_id": str(item.get("step_id") or "")[:128],
            "status": str(item.get("status") or "")[:40],
            "error_category": str(item.get("error_category") or "")[:80] or None,
            "output_type": str(item.get("output_type") or "")[:40] or None,
        } for item in list(result.get("steps") or [])[:500] if isinstance(item, Mapping)]
        safe_result = {"status": str(result.get("status") or "failed")[:40],
                       "steps": safe_steps}
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            if retry_delay_seconds is not None:
                cursor = database.execute(
                    """UPDATE managed_graph_events SET state='queued',received_at=?,
                           lease_until=NULL WHERE id=? AND graph_id=? AND workspace_id=?
                           AND run_id=? AND state='running'""",
                    (now + int(retry_delay_seconds), event, graph, workspace, run),
                )
                if cursor.rowcount != 1:
                    raise LookupError("événement actif introuvable")
                database.execute("COMMIT")
                return None
            cursor = database.execute(
                """UPDATE managed_graph_events SET state=?,finished_at=?,lease_until=NULL
                   WHERE id=? AND graph_id=? AND workspace_id=? AND run_id=?
                     AND state='running'""",
                (normalized, now, event, graph, workspace, run),
            )
            if cursor.rowcount != 1:
                raise LookupError("événement actif introuvable")
            database.execute(
                """UPDATE managed_graph_runs SET state=?,finished_at=?,error_category=?,
                       result_ciphertext=? WHERE id=? AND graph_id=? AND workspace_id=?
                       AND state='running'""",
                (normalized, now,
                 next((row["error_category"] for row in safe_steps
                       if row["error_category"]), None),
                self._encrypt(safe_result), run, graph, workspace),
            )
            verification = self._settle_repair_verification(
                database, graph, run, normalized, now,
            )
            database.execute("COMMIT")
            return verification
        except Exception:
            try:
                database.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
        finally:
            database.close()

    def finish_graph_run(self, workspace_id: str, graph_id: str, run_id: str,
                         *, state: str, result: Mapping[str, Any],
                         retry_delay_seconds: int | None = None) -> dict[str, str] | None:
        """Atomically settle a run and move the next schedule forward."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        run = _opaque(run_id, "run_id")
        normalized = str(state)
        if normalized not in {"succeeded", "failed"}:
            raise AutomationStoreError("état final invalide")
        now = int(self._clock())
        if retry_delay_seconds is not None and not 1 <= int(retry_delay_seconds) <= 3600:
            raise AutomationStoreError("délai retry invalide")
        safe_result = {
            "status": str(result.get("status") or "failed")[:40],
            "steps": [{
                "step_id": str(item.get("step_id") or "")[:128],
                "status": str(item.get("status") or "")[:40],
                "error_category": str(item.get("error_category") or "")[:80] or None,
                "output_type": str(item.get("output_type") or "")[:40] or None,
            } for item in list(result.get("steps") or [])[:500] if isinstance(item, Mapping)],
        }
        recovery = result.get("recovery")
        if isinstance(recovery, Mapping):
            safe_result["recovery"] = {
                "total": max(0, int(recovery.get("total") or 0)),
                "applied": max(0, int(recovery.get("applied") or 0)),
                "retry_scheduled": bool(recovery.get("retry_scheduled")),
                "repair_queued": bool(recovery.get("repair_queued")),
                "client_action_required": bool(recovery.get("client_action_required")),
            }
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT next_run_at,interval_seconds FROM managed_graphs
                   WHERE id=? AND workspace_id=? AND current_run_id=?""",
                (graph, workspace, run),
            ).fetchone()
            if row is None:
                raise LookupError("run actif introuvable")
            if retry_delay_seconds is not None:
                database.execute(
                    """UPDATE managed_graphs SET next_run_at=?,lease_until=NULL,updated_at=?
                       WHERE id=? AND workspace_id=? AND current_run_id=?""",
                    (now + int(retry_delay_seconds), now, graph, workspace, run),
                )
                database.execute("COMMIT")
                return None
            next_run = int(row["next_run_at"])
            while next_run <= now:
                next_run += int(row["interval_seconds"])
            database.execute(
                """UPDATE managed_graph_runs SET state=?,finished_at=?,error_category=?,result_ciphertext=?
                   WHERE id=? AND workspace_id=? AND state='running'""",
                (normalized, now, next((x["error_category"] for x in safe_result["steps"] if x["error_category"]), None),
                 self._encrypt(safe_result), run, workspace),
            )
            database.execute(
                """UPDATE managed_graphs SET next_run_at=?,lease_until=NULL,current_run_id=NULL,
                       updated_at=? WHERE id=?""", (next_run, now, graph),
            )
            verification = self._settle_repair_verification(
                database, graph, run, normalized, now,
            )
            database.execute("COMMIT")
            return verification
        except Exception:
            try: database.execute("ROLLBACK")
            except sqlite3.OperationalError: pass
            raise
        finally:
            database.close()

    @staticmethod
    def _settle_repair_verification(
        database: sqlite3.Connection, graph_id: str, run_id: str,
        state: str, now: int,
    ) -> dict[str, str] | None:
        """Link the first completed production run to one validated repair."""
        row = database.execute(
            """SELECT id,repair_class FROM managed_graph_repairs
               WHERE graph_id=? AND state='resolved' AND verification_state='pending'
               ORDER BY updated_at,id LIMIT 1""", (graph_id,),
        ).fetchone()
        if row is None:
            return None
        database.execute(
            """UPDATE managed_graph_repairs SET verification_state=?,verification_run_id=?,
                   updated_at=? WHERE id=? AND verification_state='pending'""",
            (state, run_id, now, row["id"]),
        )
        return {
            "repair_id": str(row["id"]),
            "repair_class": str(row["repair_class"] or "unknown"),
            "state": state,
        }

    def enqueue_graph_repair(
        self, workspace_id: str, graph_id: str, run_id: str,
        repair_class: str | None, *, step_id: str | None = None,
        error_category: str | None = None,
    ) -> str:
        """Queue one engine repair without storing errors, outputs or customer data."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(graph_id, "graph_id")
        run = _opaque(run_id, "run_id")
        category = str(repair_class or "unknown").strip()[:80]
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", category):
            category = "unknown"
        step = _opaque(step_id, "step_id") if step_id is not None else None
        error = str(error_category or category).strip()[:80]
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", error):
            error = "unknown"
        identifier = str(uuid.uuid4())
        now = int(self._clock())
        with self._connect() as database:
            database.execute(
                """INSERT OR IGNORE INTO managed_graph_repairs(
                     id,graph_id,workspace_id,run_id,repair_class,step_id,error_category,
                     state,created_at,updated_at)
                   SELECT ?,g.id,g.workspace_id,?,?,?,?, 'queued',?,?
                   FROM managed_graphs g WHERE g.id=? AND g.workspace_id=?""",
                (identifier, run, category, step, error, now, now, graph, workspace),
            )
            row = database.execute(
                """SELECT id FROM managed_graph_repairs
                   WHERE graph_id=? AND run_id=? AND workspace_id=?""",
                (graph, run, workspace),
            ).fetchone()
        if row is None:
            raise LookupError("graphe introuvable")
        return str(row["id"])

    def claim_graph_repair(self, *, lease_seconds: int = 300) -> dict[str, Any] | None:
        """Lease one queued/stale repair and decrypt only its tenant-owned IR."""
        if not 30 <= int(lease_seconds) <= 3600:
            raise AutomationStoreError("durée de lease invalide")
        try:
            from eval.automation_ir import AutomationIR
        except ImportError:  # pragma: no cover
            from automation_ir import AutomationIR
        now = int(self._clock())
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT r.*,g.ir_ciphertext FROM managed_graph_repairs r
                   JOIN managed_graphs g ON g.id=r.graph_id AND g.workspace_id=r.workspace_id
                   WHERE r.state='queued' OR (r.state='processing' AND r.updated_at<=?)
                   ORDER BY r.created_at,r.id LIMIT 1""", (now - int(lease_seconds),),
            ).fetchone()
            if row is None:
                database.execute("COMMIT")
                return None
            database.execute(
                "UPDATE managed_graph_repairs SET state='processing',updated_at=? WHERE id=?",
                (now, row["id"]),
            )
            database.execute("COMMIT")
            payload = self._decrypt(str(row["ir_ciphertext"]))
            return {
                "repair_id": str(row["id"]), "graph_id": str(row["graph_id"]),
                "workspace_id": str(row["workspace_id"]),
                "repair_class": str(row["repair_class"] or "unknown"),
                "step_id": str(row["step_id"] or "") or None,
                "error_category": str(row["error_category"] or "unknown"),
                "automation": AutomationIR.from_dict(payload["ir"]),
            }
        except Exception:
            try: database.execute("ROLLBACK")
            except sqlite3.OperationalError: pass
            raise
        finally:
            database.close()

    def finish_graph_repair(self, repair_id: str, *, resolved: bool,
                            automation: Any | None = None) -> None:
        """Atomically publish a validated repaired IR or mark the attempt failed."""
        repair = _opaque(repair_id, "repair_id")
        now = int(self._clock())
        ciphertext = None
        if resolved:
            if automation is None or not hasattr(automation, "to_dict"):
                raise AutomationStoreError("IR réparée absente")
            ciphertext = self._encrypt({"ir": automation.to_dict()})
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                "SELECT graph_id FROM managed_graph_repairs WHERE id=? AND state='processing'",
                (repair,),
            ).fetchone()
            if row is None:
                raise LookupError("réparation active introuvable")
            if resolved:
                latest_slot = database.execute(
                    "SELECT MAX(scheduled_for) FROM managed_graph_runs WHERE graph_id=?",
                    (row["graph_id"],),
                ).fetchone()[0]
                verification_slot = max(now, int(latest_slot or 0) + 1)
                database.execute(
                    """UPDATE managed_graphs SET ir_ciphertext=?,state='active',next_run_at=?,
                           lease_until=NULL,current_run_id=NULL,updated_at=? WHERE id=?""",
                    (ciphertext, verification_slot, now, row["graph_id"]),
                )
            database.execute(
                """UPDATE managed_graph_repairs SET state=?,verification_state=?,
                       verification_run_id=NULL,updated_at=? WHERE id=?""",
                ("resolved" if resolved else "failed",
                 "pending" if resolved else "failed", now, repair),
            )
            database.execute("COMMIT")
        except Exception:
            try: database.execute("ROLLBACK")
            except sqlite3.OperationalError: pass
            raise
        finally:
            database.close()

    def prepare_graph_effect(self, graph_id: str, business_key: str) -> str | None:
        """Reserve one graph write; existing/ambiguous effects never retry."""
        identifier = _opaque(graph_id, "graph_id")
        digest = self._digest("graph-outbox", identifier, str(business_key))
        now = int(self._clock())
        with self._connect() as database:
            cursor = database.execute(
                """INSERT OR IGNORE INTO managed_graph_outbox(
                       graph_id,effect_digest,state,created_at,updated_at)
                   VALUES(?,?,'in_flight',?,?)""", (identifier, digest, now, now),
            )
        return digest if cursor.rowcount == 1 else None

    def settle_graph_effect(self, graph_id: str, effect_digest: str, *, succeeded: bool) -> None:
        """Settle a graph write as sent or ambiguous after a provider call."""
        identifier = _opaque(graph_id, "graph_id")
        digest = str(effect_digest or "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise AutomationStoreError("outbox invalide")
        with self._connect() as database:
            cursor = database.execute(
                """UPDATE managed_graph_outbox SET state=?,updated_at=?
                   WHERE graph_id=? AND effect_digest=? AND state='in_flight'""",
                ("sent" if succeeded else "unknown", int(self._clock()), identifier, digest),
            )
        if cursor.rowcount != 1:
            raise LookupError("outbox introuvable")

    def graph_effect_status(self, graph_id: str, business_key: str) -> str | None:
        """Return only sent/unknown state for a keyed effect."""
        identifier = _opaque(graph_id, "graph_id")
        digest = self._digest("graph-outbox", identifier, str(business_key))
        with self._connect() as database:
            row = database.execute(
                "SELECT state FROM managed_graph_outbox WHERE graph_id=? AND effect_digest=?",
                (identifier, digest),
            ).fetchone()
        return str(row["state"]) if row is not None else None
