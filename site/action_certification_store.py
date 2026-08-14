"""Tenant-scoped, metadata-only queue for on-demand action certification."""
from __future__ import annotations

import os
import pathlib
import re
import sqlite3
import time
from typing import Any, Iterable

from eval.action_candidate_planner import CandidateAction


ROOT = pathlib.Path(__file__).resolve().parent.parent
_OPAQUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,240}$")


class ActionCertificationStoreError(RuntimeError):
    """Raised when certification metadata is invalid or unavailable."""


def _safe(value: Any, label: str) -> str:
    result = str(value or "")
    if not _OPAQUE.fullmatch(result):
        raise ActionCertificationStoreError(f"{label} invalide")
    return result


class ActionCertificationStore:
    """Persist exact candidate requests without prompts, values, tokens or PII."""

    def __init__(self, env: dict[str, str] | None = None, *, clock: Any = time.time) -> None:
        config = os.environ if env is None else env
        self._path = pathlib.Path(config.get(
            "FLUXO_ACTION_CERTIFICATION_DB", ROOT / "data/fluxo_action_certification.sqlite3",
        ))
        self._clock = clock
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        if self._path.is_symlink():
            raise ActionCertificationStoreError("base symbolique refusée")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        try:
            self._path.chmod(0o600)
            for suffix in ("-wal", "-shm"):
                sidecar = pathlib.Path(f"{self._path}{suffix}")
                if sidecar.exists():
                    sidecar.chmod(0o600)
        except OSError:
            pass
        return db

    def _initialize(self) -> None:
        db = self._connect()
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS action_certification_requests (
                  workspace_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
                  provider TEXT NOT NULL, app TEXT NOT NULL, action TEXT NOT NULL,
                  version TEXT NOT NULL, effect TEXT NOT NULL, state TEXT NOT NULL,
                  request_count INTEGER NOT NULL, first_requested_at INTEGER NOT NULL,
                  last_requested_at INTEGER NOT NULL,
                  certified_operation TEXT,
                  output_shape TEXT,
                  delivery_semantics TEXT,
                  replay_verified INTEGER,
                  certified_at INTEGER,
                  failure_category TEXT,
                  PRIMARY KEY(workspace_id,candidate_id)
                );
                CREATE INDEX IF NOT EXISTS certification_state
                  ON action_certification_requests(state,last_requested_at DESC);
            """)
            columns = {
                str(row[1]) for row in db.execute(
                    "PRAGMA table_info(action_certification_requests)"
                ).fetchall()
            }
            for name, declaration in (
                ("certified_operation", "TEXT"),
                ("output_shape", "TEXT"),
                ("delivery_semantics", "TEXT"),
                ("replay_verified", "INTEGER"),
                ("certified_at", "INTEGER"),
                ("failure_category", "TEXT"),
            ):
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE action_certification_requests "
                        f"ADD COLUMN {name} {declaration}"
                    )
        finally:
            db.close()

    @staticmethod
    def _state(candidate: CandidateAction) -> str:
        if candidate.effect == "destructive":
            return "blocked_destructive"
        if candidate.effect == "write":
            return "needs_write_review"
        if candidate.effect == "read" and candidate.sandbox_read_eligible:
            return "needs_read_fixture"
        return "needs_effect_review"

    def enqueue(self, workspace_id: str, candidates: Iterable[CandidateAction]) -> list[dict[str, Any]]:
        workspace = _safe(workspace_id, "workspace_id")
        rows = tuple(candidates)
        if not 1 <= len(rows) <= 12:
            raise ActionCertificationStoreError("lot de certification invalide")
        now = int(self._clock())
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            for candidate in rows:
                db.execute("""
                    INSERT INTO action_certification_requests(
                      workspace_id,candidate_id,provider,app,action,version,effect,state,
                      request_count,first_requested_at,last_requested_at
                    ) VALUES(?,?,?,?,?,?,?,?,1,?,?)
                    ON CONFLICT(workspace_id,candidate_id) DO UPDATE SET
                      request_count=request_count+1,last_requested_at=excluded.last_requested_at
                """, (workspace, candidate.key, candidate.provider, candidate.app,
                       candidate.action, candidate.version, candidate.effect,
                       self._state(candidate), now, now))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        return self.list(workspace, candidate_ids={row.key for row in rows})

    def list(self, workspace_id: str, *, candidate_ids: set[str] | None = None) -> list[dict[str, Any]]:
        workspace = _safe(workspace_id, "workspace_id")
        db = self._connect()
        try:
            rows = db.execute("""
                SELECT candidate_id,app,action,effect,state,request_count,
                       first_requested_at,last_requested_at,
                       certified_operation,output_shape,delivery_semantics,replay_verified,
                       certified_at,failure_category
                FROM action_certification_requests WHERE workspace_id=?
                ORDER BY last_requested_at DESC,candidate_id
            """, (workspace,)).fetchall()
        finally:
            db.close()
        return [dict(row) for row in rows
                if candidate_ids is None or str(row["candidate_id"]) in candidate_ids]

    def finish(
        self, workspace_id: str, candidate_id: str, *, certified: bool,
        operation: str | None = None, output_shape: str | None = None,
        failure_category: str | None = None,
    ) -> dict[str, Any]:
        """Close one queued review using metadata-only certification evidence."""
        workspace = _safe(workspace_id, "workspace_id")
        candidate = _safe(candidate_id, "candidate_id")
        now = int(self._clock())
        if certified:
            operation_value = _safe(operation, "operation")
            shape = str(output_shape or "")
            if shape not in {"object", "array", "string", "number", "boolean", "null"}:
                raise ActionCertificationStoreError("forme de sortie invalide")
            state, failure = "certified_read", None
        else:
            operation_value, shape = None, None
            failure = _safe(failure_category or "certification_failed", "failure_category")
            state = "certification_failed"
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT effect,state FROM action_certification_requests
                WHERE workspace_id=? AND candidate_id=?
            """, (workspace, candidate)).fetchone()
            if row is None:
                raise LookupError("demande de certification introuvable")
            if certified and (
                str(row["effect"]) != "read"
                or str(row["state"]) not in {"needs_read_fixture", "certification_failed"}
            ):
                raise ActionCertificationStoreError("lecture non certifiable")
            db.execute("""
                UPDATE action_certification_requests
                SET state=?,certified_operation=?,output_shape=?,certified_at=?,
                    failure_category=?,last_requested_at=?
                WHERE workspace_id=? AND candidate_id=?
            """, (state, operation_value, shape, now if certified else None,
                  failure, now, workspace, candidate))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        rows = self.list(workspace, candidate_ids={candidate})
        if len(rows) != 1:  # pragma: no cover - protected by transaction
            raise ActionCertificationStoreError("résultat de certification absent")
        return rows[0]

    def finish_write(
        self, workspace_id: str, candidate_id: str, *, operation: str,
        delivery_semantics: str,
    ) -> dict[str, Any]:
        """Promote one write only after its controlled real-effect/replay test.

        This method intentionally has no ``certified=False`` shortcut: a failed
        real effect remains a queued review rather than becoming an executable
        contract.  No destination, argument, provider response, or credential is
        stored here.
        """
        workspace = _safe(workspace_id, "workspace_id")
        candidate = _safe(candidate_id, "candidate_id")
        operation_value = _safe(operation, "operation")
        semantics = str(delivery_semantics or "").strip().lower()
        if semantics not in {"idempotent", "at_most_once"}:
            raise ActionCertificationStoreError("sémantique de livraison invalide")
        now = int(self._clock())
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT effect,state FROM action_certification_requests
                WHERE workspace_id=? AND candidate_id=?
            """, (workspace, candidate)).fetchone()
            if row is None:
                raise LookupError("demande de certification introuvable")
            if str(row["effect"]) != "write" or str(row["state"]) not in {
                "needs_write_review", "certification_failed",
            }:
                raise ActionCertificationStoreError("écriture non certifiable")
            db.execute("""
                UPDATE action_certification_requests
                SET state='certified_write',certified_operation=?,
                    delivery_semantics=?,replay_verified=1,certified_at=?,
                    output_shape=NULL,failure_category=NULL,last_requested_at=?
                WHERE workspace_id=? AND candidate_id=?
            """, (operation_value, semantics, now, now, workspace, candidate))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        rows = self.list(workspace, candidate_ids={candidate})
        if len(rows) != 1:  # pragma: no cover - protected by transaction
            raise ActionCertificationStoreError("résultat de certification absent")
        return rows[0]
