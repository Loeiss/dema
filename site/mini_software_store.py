"""Encrypted tenant-scoped projections for bounded Fluxo mini software."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import pathlib
import re
import sqlite3
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover
    Fernet = None  # type: ignore[assignment,misc]
    InvalidToken = Exception  # type: ignore[assignment,misc]

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
_OPAQUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class MiniSoftwareStoreError(RuntimeError):
    """Raised when a projection crosses its schema or tenant boundary."""


def _opaque(value: Any, label: str) -> str:
    result = str(value or "").strip()
    if not _OPAQUE.fullmatch(result):
        raise MiniSoftwareStoreError(f"{label} invalide")
    return result


def _key_material(env: Mapping[str, str]) -> bytes:
    raw = str(env.get("FLUXO_AUTOMATION_ENCRYPTION_KEY") or "").strip()
    try:
        decoded = base64.urlsafe_b64decode(raw.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise MiniSoftwareStoreError("clé de chiffrement invalide") from exc
    if len(decoded) != 32:
        raise MiniSoftwareStoreError("clé de chiffrement invalide")
    return decoded


class MiniSoftwareStore:
    """Persist strict app manifests and encrypted materialized rows."""

    def __init__(self, env: Mapping[str, str] | None = None, *, clock: Any = time.time) -> None:
        self._env = dict(os.environ if env is None else env)
        configured = str(self._env.get("FLUXO_MINI_SOFTWARE_DB") or "").strip()
        self._path = pathlib.Path(configured) if configured else DATA / "fluxo_mini_software.sqlite3"
        if Fernet is None:
            raise MiniSoftwareStoreError("cryptography est requis")
        material = _key_material(self._env)
        derived = hashlib.sha256(b"fluxo-mini-software-encryption-v1\0" + material).digest()
        self._cipher = Fernet(base64.urlsafe_b64encode(derived))
        self._digest_secret = hashlib.sha256(
            b"fluxo-mini-software-row-digests-v1\0" + material
        ).digest()
        self._clock = clock
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        if self._path.is_symlink():
            raise MiniSoftwareStoreError("base symbolique refusée")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys = ON")
        database.execute("PRAGMA journal_mode = WAL")
        database.execute("PRAGMA busy_timeout = 10000")
        try:
            self._path.chmod(0o600)
            for suffix in ("-wal", "-shm"):
                sidecar = pathlib.Path(f"{self._path}{suffix}")
                if sidecar.exists():
                    sidecar.chmod(0o600)
        except OSError:
            pass
        return database

    def _initialize(self) -> None:
        database = self._connect()
        try:
            database.executescript(
                """
                CREATE TABLE IF NOT EXISTS mini_apps (
                  id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                  source_graph_id TEXT NOT NULL, name TEXT NOT NULL,
                  manifest_ciphertext TEXT NOT NULL,
                  state TEXT NOT NULL CHECK(state IN ('active','paused')),
                  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS mini_apps_workspace
                  ON mini_apps(workspace_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS mini_rows (
                  app_id TEXT NOT NULL REFERENCES mini_apps(id) ON DELETE CASCADE,
                  workspace_id TEXT NOT NULL, table_id TEXT NOT NULL,
                  primary_digest TEXT NOT NULL, row_ciphertext TEXT NOT NULL,
                  updated_at INTEGER NOT NULL,
                  PRIMARY KEY(app_id,workspace_id,table_id,primary_digest)
                );
                CREATE INDEX IF NOT EXISTS mini_rows_tenant
                  ON mini_rows(workspace_id,app_id,table_id,updated_at DESC);
                """
            )
        finally:
            database.close()

    def _encrypt(self, value: Mapping[str, Any]) -> str:
        payload = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return self._cipher.encrypt(payload).decode("ascii")

    def _decrypt(self, ciphertext: str) -> dict[str, Any]:
        try:
            value = json.loads(self._cipher.decrypt(ciphertext.encode("ascii")))
        except (InvalidToken, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise MiniSoftwareStoreError("projection chiffrée invalide") from exc
        if not isinstance(value, dict):
            raise MiniSoftwareStoreError("projection chiffrée invalide")
        return value

    def publish(
        self, workspace_id: str, source_graph_id: str,
        compiled_manifest: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Publish a manifest after strict revalidation; executable input is impossible."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(source_graph_id, "source_graph_id")
        allowed = {
            "schema_version", "name", "build_id", "tables", "views", "roles", "runtime_ready"
        }
        if (not isinstance(compiled_manifest, Mapping) or set(compiled_manifest) != allowed
                or compiled_manifest.get("schema_version") != 1
                or compiled_manifest.get("runtime_ready") is not False):
            raise MiniSoftwareStoreError("manifeste compilé invalide")
        try:
            from eval.mini_software import MiniSoftwareSpec
            spec = MiniSoftwareSpec.from_dict({
                "name": compiled_manifest["name"],
                "tables": compiled_manifest["tables"],
                "views": compiled_manifest["views"],
            })
        except Exception as exc:  # noqa: BLE001
            raise MiniSoftwareStoreError("manifeste compilé invalide") from exc
        app_id, now = f"app_{uuid.uuid4().hex}", int(self._clock())
        private_manifest = spec.to_dict() | {
            "schema_version": 1,
            "build_id": _opaque(compiled_manifest["build_id"], "build_id"),
        }
        database = self._connect()
        try:
            database.execute(
                """INSERT INTO mini_apps(
                       id,workspace_id,source_graph_id,name,manifest_ciphertext,state,created_at,updated_at
                   ) VALUES(?,?,?,?,?,'active',?,?)""",
                (app_id, workspace, graph, spec.name, self._encrypt(private_manifest), now, now),
            )
        finally:
            database.close()
        return {"app_id": app_id, "name": spec.name, "state": "active", "runtime_ready": True}

    def delete_empty_app(
        self, workspace_id: str, app_id: str, source_graph_id: str,
    ) -> bool:
        """Compensate a failed first projection without deleting customer data.

        The exact workspace and source graph must match, and the app must still
        contain zero materialized rows. Once any row exists, deletion fails
        closed so a runtime incident can never erase a previously useful table.
        """
        workspace = _opaque(workspace_id, "workspace_id")
        app = _opaque(app_id, "app_id")
        graph = _opaque(source_graph_id, "source_graph_id")
        database = self._connect()
        try:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                """SELECT COUNT(r.primary_digest) AS row_count
                   FROM mini_apps a LEFT JOIN mini_rows r
                     ON r.app_id=a.id AND r.workspace_id=a.workspace_id
                   WHERE a.id=? AND a.workspace_id=? AND a.source_graph_id=?
                   GROUP BY a.id""",
                (app, workspace, graph),
            ).fetchone()
            if row is None or int(row["row_count"] or 0) != 0:
                database.execute("ROLLBACK")
                return False
            cursor = database.execute(
                "DELETE FROM mini_apps WHERE id=? AND workspace_id=? AND source_graph_id=?",
                (app, workspace, graph),
            )
            database.execute("COMMIT")
            return cursor.rowcount == 1
        except Exception:
            if database.in_transaction:
                database.execute("ROLLBACK")
            raise
        finally:
            database.close()

    def list_apps(self, workspace_id: str) -> list[dict[str, Any]]:
        """Return tenant metadata only, never manifests or projected values."""
        workspace = _opaque(workspace_id, "workspace_id")
        database = self._connect()
        try:
            rows = database.execute(
                """SELECT a.id,a.name,a.state,a.created_at,a.updated_at,
                          COUNT(r.primary_digest) AS row_count
                   FROM mini_apps a LEFT JOIN mini_rows r
                     ON r.app_id=a.id AND r.workspace_id=a.workspace_id
                   WHERE a.workspace_id=? GROUP BY a.id ORDER BY a.created_at DESC""",
                (workspace,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            database.close()

    def describe_app(self, workspace_id: str, app_id: str) -> dict[str, Any]:
        """Return safe view metadata for the generic dashboard renderer."""
        workspace = _opaque(workspace_id, "workspace_id")
        app = _opaque(app_id, "app_id")
        database = self._connect()
        try:
            row = database.execute(
                "SELECT name,state FROM mini_apps WHERE id=? AND workspace_id=?",
                (app, workspace),
            ).fetchone()
            if row is None:
                raise MiniSoftwareStoreError("mini-logiciel introuvable")
            manifest = self._manifest(database, workspace, app)
        finally:
            database.close()
        return {
            "app_id": app, "name": str(row["name"]), "state": str(row["state"]),
            "views": [{
                "view_id": view["view_id"], "label": view["label"], "type": view["type"],
            } for view in manifest["views"]],
        }

    def _manifest(self, database: sqlite3.Connection, workspace: str, app_id: str) -> dict[str, Any]:
        row = database.execute(
            "SELECT manifest_ciphertext FROM mini_apps WHERE id=? AND workspace_id=?",
            (app_id, workspace),
        ).fetchone()
        if row is None:
            raise MiniSoftwareStoreError("mini-logiciel introuvable")
        return self._decrypt(str(row["manifest_ciphertext"]))

    @staticmethod
    def _valid_value(value: Any, kind: str) -> bool:
        if value is None:
            return True
        if kind == "string":
            return isinstance(value, str)
        if kind == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        if kind == "boolean":
            return isinstance(value, bool)
        if kind == "datetime" and isinstance(value, str):
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                return True
            except ValueError:
                return False
        return False

    def upsert_rows(
        self, workspace_id: str, app_id: str, table_id: str,
        rows: Sequence[Mapping[str, Any]],
    ) -> dict[str, int]:
        """Validate and atomically upsert at most 1,000 rows."""
        workspace, app = _opaque(workspace_id, "workspace_id"), _opaque(app_id, "app_id")
        table_name = str(table_id or "")
        if not _IDENTIFIER.fullmatch(table_name):
            raise MiniSoftwareStoreError("table_id invalide")
        if (not isinstance(rows, Sequence) or isinstance(rows, (str, bytes))
                or len(rows) > 1_000):
            raise MiniSoftwareStoreError("lot de lignes invalide")
        database = self._connect()
        try:
            manifest = self._manifest(database, workspace, app)
            table = next((item for item in manifest["tables"] if item["table_id"] == table_name), None)
            if table is None:
                raise MiniSoftwareStoreError("table inconnue")
            types = {column["key"]: column["type"] for column in table["columns"]}
            primary = table["primary_key"]
            prepared: list[tuple[str, str]] = []
            for value in rows:
                if not isinstance(value, Mapping) or set(value) != set(types):
                    raise MiniSoftwareStoreError("ligne hors schéma")
                if value.get(primary) in (None, ""):
                    raise MiniSoftwareStoreError("clé primaire absente")
                if any(not self._valid_value(value[key], kind) for key, kind in types.items()):
                    raise MiniSoftwareStoreError("type de valeur invalide")
                if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 64 * 1024:
                    raise MiniSoftwareStoreError("ligne trop volumineuse")
                digest = hmac.new(
                    self._digest_secret,
                    f"{workspace}\0{app}\0{table_name}\0{value[primary]}".encode(),
                    hashlib.sha256,
                ).hexdigest()
                prepared.append((digest, self._encrypt(dict(value))))
            now = int(self._clock())
            database.execute("BEGIN IMMEDIATE")
            for digest, ciphertext in prepared:
                database.execute(
                    """INSERT INTO mini_rows(
                           app_id,workspace_id,table_id,primary_digest,row_ciphertext,updated_at
                       ) VALUES(?,?,?,?,?,?)
                       ON CONFLICT(app_id,workspace_id,table_id,primary_digest) DO UPDATE SET
                         row_ciphertext=excluded.row_ciphertext,updated_at=excluded.updated_at""",
                    (app, workspace, table_name, digest, ciphertext, now),
                )
            database.execute(
                "UPDATE mini_apps SET updated_at=? WHERE id=? AND workspace_id=?",
                (now, app, workspace),
            )
            database.execute("COMMIT")
            return {"upserted": len(prepared)}
        except Exception:
            if database.in_transaction:
                database.execute("ROLLBACK")
            raise
        finally:
            database.close()

    def read_table(
        self, workspace_id: str, app_id: str, table_id: str, *, limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Return decrypted rows only after an exact workspace/app lookup."""
        workspace, app = _opaque(workspace_id, "workspace_id"), _opaque(app_id, "app_id")
        table = str(table_id or "")
        if not _IDENTIFIER.fullmatch(table) or not 1 <= limit <= 1_000:
            raise MiniSoftwareStoreError("lecture invalide")
        database = self._connect()
        try:
            self._manifest(database, workspace, app)
            rows = database.execute(
                """SELECT row_ciphertext FROM mini_rows
                   WHERE app_id=? AND workspace_id=? AND table_id=?
                   ORDER BY updated_at DESC LIMIT ?""",
                (app, workspace, table, limit),
            ).fetchall()
            return [self._decrypt(str(row["row_ciphertext"])) for row in rows]
        finally:
            database.close()

    def render_view(
        self, workspace_id: str, app_id: str, view_id: str,
        *, limit: int = 200,
    ) -> dict[str, Any]:
        """Render one generic view from its strict manifest, without executable code."""
        workspace, app = _opaque(workspace_id, "workspace_id"), _opaque(app_id, "app_id")
        view_name = str(view_id or "")
        if not _IDENTIFIER.fullmatch(view_name):
            raise MiniSoftwareStoreError("view_id invalide")
        database = self._connect()
        try:
            manifest = self._manifest(database, workspace, app)
        finally:
            database.close()
        view = next((item for item in manifest["views"] if item["view_id"] == view_name), None)
        if view is None:
            raise MiniSoftwareStoreError("vue inconnue")
        rows = self.read_table(workspace, app, view["table_id"], limit=limit)
        fields = list(view["fields"])
        if view["type"] == "table":
            table = next(item for item in manifest["tables"]
                         if item["table_id"] == view["table_id"])
            columns = {column["key"]: column for column in table["columns"]}
            return {
                "view_id": view_name, "type": "table", "label": view["label"],
                "fields": fields,
                "columns": [{
                    "key": field,
                    "label": columns[field]["label"],
                    "type": columns[field]["type"],
                } for field in fields],
                "rows": [{field: row.get(field) for field in fields} for row in rows],
            }
        values = [row.get(fields[-1]) for row in rows]
        aggregation = view["aggregation"]
        if aggregation == "count":
            value: int | float | None = len(rows)
        else:
            numeric = [item for item in values
                       if isinstance(item, (int, float)) and not isinstance(item, bool)]
            if not numeric:
                value = None
            elif aggregation == "sum":
                value = sum(numeric)
            elif aggregation == "average":
                value = sum(numeric) / len(numeric)
            elif aggregation == "minimum":
                value = min(numeric)
            else:
                value = max(numeric)
        return {
            "view_id": view_name, "type": view["type"], "label": view["label"],
            "fields": fields, "aggregation": aggregation, "value": value,
        }

    def project_step_output(
        self, workspace_id: str, source_graph_id: str, step_id: str, output: Any,
    ) -> dict[str, int]:
        """Materialize matching table paths for one successful read step."""
        workspace = _opaque(workspace_id, "workspace_id")
        graph = _opaque(source_graph_id, "source_graph_id")
        step = str(step_id or "")
        if not _IDENTIFIER.fullmatch(step):
            raise MiniSoftwareStoreError("step_id invalide")
        database = self._connect()
        try:
            apps = database.execute(
                """SELECT id,manifest_ciphertext FROM mini_apps
                   WHERE workspace_id=? AND source_graph_id=? AND state='active'""",
                (workspace, graph),
            ).fetchall()
        finally:
            database.close()
        projected = 0
        for app in apps:
            manifest = self._decrypt(str(app["manifest_ciphertext"]))
            for table in manifest["tables"]:
                if table["source_step"] != step:
                    continue
                current = output
                for part in table["source_path"]:
                    if not isinstance(current, Mapping) or part not in current:
                        raise MiniSoftwareStoreError("chemin de projection absent")
                    current = current[part]
                if not isinstance(current, list) or any(not isinstance(row, Mapping) for row in current):
                    raise MiniSoftwareStoreError("sortie de projection invalide")
                self.upsert_rows(workspace, str(app["id"]), table["table_id"], current)
                projected += len(current)
        return {"rows_projected": projected}
