"""Global contract proofs plus tenant-scoped, metadata-only demand telemetry."""
from __future__ import annotations

import hashlib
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
    """Persist reusable proofs without prompts, values, tokens or PII.

    Demand remains tenant-scoped so operators can see which workspace needs a
    capability.  Certification authority is global: once an exact provider
    action/schema/effect tuple is proven, every workspace can reuse it without
    repeating the same certification campaign.
    """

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
                  version TEXT NOT NULL, schema_hash TEXT NOT NULL DEFAULT '',
                  effect TEXT NOT NULL, state TEXT NOT NULL,
                  request_count INTEGER NOT NULL, first_requested_at INTEGER NOT NULL,
                  last_requested_at INTEGER NOT NULL,
                  certified_operation TEXT,
                  output_shape TEXT,
                  delivery_semantics TEXT,
                  replay_verified INTEGER,
                  proof_environment TEXT,
                  target_ownership_verified INTEGER,
                  cleanup_verified INTEGER,
                  certified_at INTEGER,
                  failure_category TEXT,
                  PRIMARY KEY(workspace_id,candidate_id)
                );
                CREATE INDEX IF NOT EXISTS certification_state
                  ON action_certification_requests(state,last_requested_at DESC);
                CREATE TABLE IF NOT EXISTS global_action_certification_proofs (
                  proof_id TEXT PRIMARY KEY,
                  provider TEXT NOT NULL, app TEXT NOT NULL, action TEXT NOT NULL,
                  schema_hash TEXT NOT NULL, effect TEXT NOT NULL,
                  state TEXT NOT NULL, certified_operation TEXT NOT NULL,
                  output_shape TEXT, delivery_semantics TEXT,
                  replay_verified INTEGER, proof_environment TEXT NOT NULL DEFAULT 'legacy_unclassified',
                  target_ownership_verified INTEGER NOT NULL DEFAULT 0,
                  cleanup_verified INTEGER NOT NULL DEFAULT 0,
                  certified_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS global_certification_action
                  ON global_action_certification_proofs(provider,app,action,effect);
            """)
            columns = {
                str(row[1]) for row in db.execute(
                    "PRAGMA table_info(action_certification_requests)"
                ).fetchall()
            }
            for name, declaration in (
                ("schema_hash", "TEXT NOT NULL DEFAULT ''"),
                ("certified_operation", "TEXT"),
                ("output_shape", "TEXT"),
                ("delivery_semantics", "TEXT"),
                ("replay_verified", "INTEGER"),
                ("proof_environment", "TEXT"),
                ("target_ownership_verified", "INTEGER"),
                ("cleanup_verified", "INTEGER"),
                ("certified_at", "INTEGER"),
                ("failure_category", "TEXT"),
            ):
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE action_certification_requests "
                        f"ADD COLUMN {name} {declaration}"
                    )
            proof_columns = {
                str(row[1]) for row in db.execute(
                    "PRAGMA table_info(global_action_certification_proofs)"
                ).fetchall()
            }
            for name, declaration in (
                ("proof_environment", "TEXT NOT NULL DEFAULT 'legacy_unclassified'"),
                ("target_ownership_verified", "INTEGER NOT NULL DEFAULT 0"),
                ("cleanup_verified", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in proof_columns:
                    db.execute(
                        f"ALTER TABLE global_action_certification_proofs "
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
        if candidate.effect == "read" and (
            candidate.sandbox_read_eligible or candidate.schema_hash
        ):
            return "needs_read_fixture"
        return "needs_effect_review"

    @staticmethod
    def _proof_id(candidate: CandidateAction) -> str:
        """Key proofs by stable action + schema, not by tenant or toolkit version."""
        schema = str(candidate.schema_hash or "").lower()
        identity = (
            f"{candidate.provider.lower()}:{candidate.app.lower()}:"
            f"{candidate.action.upper()}#{schema}"
            if schema else candidate.key
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def _proof_row(db: sqlite3.Connection, candidate: CandidateAction) -> sqlite3.Row | None:
        return db.execute("""
            SELECT proof_id,provider,app,action,schema_hash,effect,state,
                   certified_operation,output_shape,delivery_semantics,
                   replay_verified,proof_environment,target_ownership_verified,
                   cleanup_verified,certified_at
            FROM global_action_certification_proofs WHERE proof_id=?
        """, (ActionCertificationStore._proof_id(candidate),)).fetchone()

    def global_proof(self, candidate: CandidateAction) -> dict[str, Any] | None:
        """Return reusable metadata-only evidence for one exact schema."""
        db = self._connect()
        try:
            row = self._proof_row(db, candidate)
        finally:
            db.close()
        return dict(row) if row is not None else None

    def global_proof_count(self) -> int:
        """Return a secret-free readiness metric for operator diagnostics."""
        db = self._connect()
        try:
            row = db.execute(
                "SELECT COUNT(*) FROM global_action_certification_proofs"
            ).fetchone()
        finally:
            db.close()
        return int(row[0]) if row is not None else 0

    def register_sandbox_readiness(
        self, candidate: CandidateAction, *, operation: str,
        proof_environment: str, replay_verified: bool,
        target_ownership_verified: bool, cleanup_verified: bool,
    ) -> dict[str, Any]:
        """Persist planning evidence which grants no production authority."""
        operation_value = _safe(operation, "operation")
        if (
            candidate.effect not in {"write", "destructive"}
            or proof_environment != "synthetic"
            or not replay_verified or not target_ownership_verified
            or not cleanup_verified
        ):
            raise ActionCertificationStoreError("preuve de préparation sandbox invalide")
        now = int(self._clock())
        proof_id = self._proof_id(candidate)
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO global_action_certification_proofs(
                  proof_id,provider,app,action,schema_hash,effect,state,
                  certified_operation,output_shape,delivery_semantics,
                  replay_verified,proof_environment,target_ownership_verified,
                  cleanup_verified,certified_at
                ) VALUES(?,?,?,?,?,?,?, ?,NULL,NULL, ?,?,?,?,?)
                ON CONFLICT(proof_id) DO UPDATE SET
                  state=excluded.state,
                  certified_operation=excluded.certified_operation,
                  replay_verified=excluded.replay_verified,
                  proof_environment=excluded.proof_environment,
                  target_ownership_verified=excluded.target_ownership_verified,
                  cleanup_verified=excluded.cleanup_verified,
                  certified_at=excluded.certified_at
            """, (
                proof_id, candidate.provider, candidate.app, candidate.action,
                candidate.schema_hash, candidate.effect, "synthetic_ready",
                operation_value, 1, "synthetic", 1, 1, now,
            ))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        return self.global_proof(candidate) or {}

    def register_global_proof(
        self, candidate: CandidateAction, *, operation: str,
        output_shape: str | None = None, delivery_semantics: str | None = None,
        replay_verified: bool = False, schema_bound: bool = False,
        proof_environment: str | None = None,
        target_ownership_verified: bool = False,
        cleanup_verified: bool = False,
    ) -> dict[str, Any]:
        """Register one proof and make it immediately reusable by all tenants."""
        operation_value = _safe(operation, "operation")
        environment = str(proof_environment or (
            "schema_only" if schema_bound else "live"
        )).strip().lower()
        if environment not in {
            "schema_only", "synthetic", "official_sandbox", "live",
            "legacy_unclassified",
        }:
            raise ActionCertificationStoreError("environnement de preuve invalide")
        ownership = 1 if target_ownership_verified else 0
        cleanup = 1 if cleanup_verified else 0
        if candidate.effect == "read":
            shape = str(output_shape or "object")
            if shape not in {"object", "array", "string", "number", "boolean", "null"}:
                raise ActionCertificationStoreError("forme de sortie invalide")
            semantics, replay, state = None, None, "certified_read"
        elif candidate.effect == "write":
            semantics = str(delivery_semantics or "").strip().lower()
            if semantics not in {"idempotent", "at_most_once"}:
                raise ActionCertificationStoreError("preuve d'écriture globale invalide")
            if schema_bound:
                # This grants bounded planning/activation authority for an exact
                # non-destructive provider tool. No fixture effect is claimed;
                # at-most-once delivery and live schema checks remain mandatory.
                shape, replay, state = None, 0, "schema_bound_write"
            elif replay_verified:
                shape, replay, state = None, 1, "certified_write"
            else:
                raise ActionCertificationStoreError("preuve d'écriture globale invalide")
        elif candidate.effect == "destructive":
            if environment not in {"synthetic", "official_sandbox"} \
                    or not replay_verified or not ownership or not cleanup:
                raise ActionCertificationStoreError("preuve destructive isolée invalide")
            semantics, shape, replay, state = None, None, 1, "sandbox_verified_destructive"
        else:
            raise ActionCertificationStoreError("effet non certifiable globalement")
        now = int(self._clock())
        proof_id = self._proof_id(candidate)
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO global_action_certification_proofs(
                  proof_id,provider,app,action,schema_hash,effect,state,
                  certified_operation,output_shape,delivery_semantics,
                  replay_verified,proof_environment,target_ownership_verified,
                  cleanup_verified,certified_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(proof_id) DO UPDATE SET
                  state=excluded.state,
                  certified_operation=excluded.certified_operation,
                  output_shape=excluded.output_shape,
                  delivery_semantics=excluded.delivery_semantics,
                  replay_verified=excluded.replay_verified,
                  proof_environment=excluded.proof_environment,
                  target_ownership_verified=excluded.target_ownership_verified,
                  cleanup_verified=excluded.cleanup_verified,
                  certified_at=excluded.certified_at
            """, (
                proof_id, candidate.provider, candidate.app, candidate.action,
                str(candidate.schema_hash or ""), candidate.effect, state,
                operation_value, shape, semantics, replay, environment,
                ownership, cleanup, now,
            ))
            db.execute("""
                UPDATE action_certification_requests
                SET state='certified_global',certified_operation=?,output_shape=?,
                    delivery_semantics=?,replay_verified=?,proof_environment=?,
                    target_ownership_verified=?,cleanup_verified=?,certified_at=?,
                    failure_category=NULL,last_requested_at=?
                WHERE provider=? AND app=? AND action=? AND schema_hash=? AND effect=?
            """, (
                operation_value, shape, semantics, replay, environment,
                ownership, cleanup, now, now,
                candidate.provider, candidate.app, candidate.action,
                str(candidate.schema_hash or ""), candidate.effect,
            ))
            if state == "sandbox_verified_destructive":
                db.execute("""
                    UPDATE action_certification_requests
                    SET state='sandbox_verified_activation_required'
                    WHERE provider=? AND app=? AND action=? AND schema_hash=? AND effect='destructive'
                """, (
                    candidate.provider, candidate.app, candidate.action,
                    str(candidate.schema_hash or ""),
                ))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        proof = self.global_proof(candidate)
        if proof is None:  # pragma: no cover - protected by transaction
            raise ActionCertificationStoreError("preuve globale absente")
        return proof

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
                proof = self._proof_row(db, candidate)
                grants_authority = proof is not None and str(proof["state"]) in {
                    "certified_read", "certified_write", "schema_bound_write",
                }
                initial_state = (
                    "certified_global" if grants_authority
                    else "sandbox_verified_activation_required"
                    if proof is not None and str(proof["state"]) == "sandbox_verified_destructive"
                    else "synthetic_ready_activation_required"
                    if proof is not None and str(proof["state"]) == "synthetic_ready"
                    else self._state(candidate)
                )
                db.execute("""
                    INSERT INTO action_certification_requests(
                      workspace_id,candidate_id,provider,app,action,version,schema_hash,effect,state,
                      request_count,first_requested_at,last_requested_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,1,?,?)
                    ON CONFLICT(workspace_id,candidate_id) DO UPDATE SET
                      request_count=request_count+1,last_requested_at=excluded.last_requested_at,
                      schema_hash=excluded.schema_hash,
                      state=CASE WHEN excluded.state IN (
                                   'certified_global','synthetic_ready_activation_required'
                                 ) THEN excluded.state ELSE state END,
                      certified_operation=CASE WHEN excluded.state IN (
                                                 'certified_global','synthetic_ready_activation_required'
                                               )
                                               THEN excluded.certified_operation
                                               ELSE certified_operation END
                """, (workspace, candidate.key, candidate.provider, candidate.app,
                       candidate.action, candidate.version, candidate.schema_hash,
                       candidate.effect, initial_state, now, now))
                if proof is not None:
                    db.execute("""
                        UPDATE action_certification_requests
                        SET certified_operation=?,output_shape=?,delivery_semantics=?,
                            replay_verified=?,proof_environment=?,
                            target_ownership_verified=?,cleanup_verified=?,certified_at=?,
                            failure_category=NULL
                        WHERE workspace_id=? AND candidate_id=?
                    """, (
                        proof["certified_operation"], proof["output_shape"],
                        proof["delivery_semantics"], proof["replay_verified"],
                        proof["proof_environment"], proof["target_ownership_verified"],
                        proof["cleanup_verified"], proof["certified_at"],
                        workspace, candidate.key,
                    ))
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
                SELECT candidate_id,provider,app,action,version,schema_hash,effect,state,request_count,
                       first_requested_at,last_requested_at,
                       certified_operation,output_shape,delivery_semantics,replay_verified,
                       proof_environment,target_ownership_verified,cleanup_verified,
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
                SELECT provider,app,action,version,schema_hash,effect,state
                FROM action_certification_requests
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
        if certified:
            row = rows[0]
            self.register_global_proof(CandidateAction(
                provider=str(row["provider"]), app=str(row["app"]),
                action=str(row["action"]), version=str(row["version"]),
                name=str(row["action"]), effect="read", status="certified",
                sandbox_read_eligible=True, managed_auth_available=True,
                required_inputs=(), schema_hash=str(row["schema_hash"] or ""),
            ), operation=str(operation_value), output_shape=str(shape),
                proof_environment="live")
            rows = self.list(workspace, candidate_ids={candidate})
            # Preserve the local completion state while all other tenants reuse
            # the proof through ``certified_global``.
            db = self._connect()
            try:
                db.execute("""
                    UPDATE action_certification_requests SET state='certified_read'
                    WHERE workspace_id=? AND candidate_id=?
                """, (workspace, candidate))
            finally:
                db.close()
            rows = self.list(workspace, candidate_ids={candidate})
        return rows[0]

    def finish_write(
        self, workspace_id: str, candidate_id: str, *, operation: str,
        delivery_semantics: str, proof_environment: str = "live",
        target_ownership_verified: bool = True, cleanup_verified: bool = True,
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
                SELECT provider,app,action,version,schema_hash,effect,state
                FROM action_certification_requests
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
        row = rows[0]
        self.register_global_proof(CandidateAction(
            provider=str(row["provider"]), app=str(row["app"]),
            action=str(row["action"]), version=str(row["version"]),
            name=str(row["action"]), effect="write", status="certified",
            sandbox_read_eligible=False, managed_auth_available=True,
            required_inputs=(), schema_hash=str(row["schema_hash"] or ""),
        ), operation=operation_value, delivery_semantics=semantics,
            replay_verified=True, proof_environment=proof_environment,
            target_ownership_verified=target_ownership_verified,
            cleanup_verified=cleanup_verified)
        db = self._connect()
        try:
            db.execute("""
                UPDATE action_certification_requests SET state='certified_write'
                WHERE workspace_id=? AND candidate_id=?
            """, (workspace, candidate))
        finally:
            db.close()
        rows = self.list(workspace, candidate_ids={candidate})
        return rows[0]
