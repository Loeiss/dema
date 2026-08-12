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
_OPAQUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,240}$")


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
                  PRIMARY KEY(workspace_id,candidate_id)
                );
                CREATE INDEX IF NOT EXISTS certification_state
                  ON action_certification_requests(state,last_requested_at DESC);
            """)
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
                       first_requested_at,last_requested_at
                FROM action_certification_requests WHERE workspace_id=?
                ORDER BY last_requested_at DESC,candidate_id
            """, (workspace,)).fetchall()
        finally:
            db.close()
        return [dict(row) for row in rows
                if candidate_ids is None or str(row["candidate_id"]) in candidate_ids]
