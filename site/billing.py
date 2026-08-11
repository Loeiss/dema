"""Server-authoritative credit accounting for Fluxo pilot workspaces.

The browser may display a credit balance, but it must never be the authority
that decides whether an expensive job may start.  This module keeps a small,
transactional ledger in the same private SQLite database as pilot identities.

Credits reset per UTC calendar month.  A job first reserves its maximum budget,
then settles the amount actually used (refunding the difference) or releases the
whole reservation when it never starts.  All state transitions are idempotent so
HTTP retries and worker restarts cannot double-charge a workspace.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import os
import pathlib
import re
import sqlite3
import time
from typing import Any


ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DEFAULT_MONTHLY_CREDITS = 8_000
DEFAULT_RESERVATION_TTL_SECONDS = 3_600
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class BillingError(RuntimeError):
    """Raised when a credit operation or its configuration is invalid."""


class InsufficientCredits(BillingError):
    """Raised when a workspace cannot reserve the requested job budget."""


def _database_path(env: Mapping[str, str] | None = None) -> pathlib.Path:
    """Return the private pilot database path shared with server identities."""
    values = os.environ if env is None else env
    configured = str(values.get("FLUXO_IDENTITY_DB") or "").strip()
    return pathlib.Path(configured) if configured else DATA / "fluxo_identity.sqlite3"


def _monthly_allowance(env: Mapping[str, str] | None = None) -> int:
    """Read and validate the server-controlled monthly credit allowance."""
    values = os.environ if env is None else env
    raw = str(values.get("FLUXO_MONTHLY_CREDITS") or DEFAULT_MONTHLY_CREDITS).strip()
    try:
        allowance = int(raw)
    except ValueError as exc:
        raise BillingError("FLUXO_MONTHLY_CREDITS doit être un entier positif ou nul.") from exc
    if allowance < 0:
        raise BillingError("FLUXO_MONTHLY_CREDITS doit être un entier positif ou nul.")
    return allowance


def _reservation_ttl(env: Mapping[str, str] | None = None) -> int:
    """Return the server-controlled timeout for abandoned job reservations."""
    values = os.environ if env is None else env
    raw = str(
        values.get("FLUXO_CREDIT_RESERVATION_TTL_SECONDS")
        or DEFAULT_RESERVATION_TTL_SECONDS
    ).strip()
    try:
        ttl = int(raw)
    except ValueError as exc:
        raise BillingError(
            "FLUXO_CREDIT_RESERVATION_TTL_SECONDS doit être un entier strictement positif."
        ) from exc
    if ttl <= 0:
        raise BillingError(
            "FLUXO_CREDIT_RESERVATION_TTL_SECONDS doit être un entier strictement positif."
        )
    return ttl


def _opaque_id(value: str, label: str) -> str:
    """Accept only opaque identifiers, never an email address or free-form PII."""
    candidate = str(value or "").strip()
    if not _OPAQUE_ID.fullmatch(candidate):
        raise BillingError(f"{label} doit être un identifiant opaque valide.")
    return candidate


def _amount(value: int, label: str, *, allow_zero: bool = True) -> int:
    """Validate a non-negative integral credit amount without bool coercion."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise BillingError(f"{label} doit être un entier.")
    if value < 0 or (not allow_zero and value == 0):
        qualifier = "strictement positif" if not allow_zero else "positif ou nul"
        raise BillingError(f"{label} doit être {qualifier}.")
    return value


def _period(timestamp: int | float | None = None) -> str:
    """Return the UTC billing period for a Unix timestamp."""
    moment = time.time() if timestamp is None else timestamp
    return datetime.fromtimestamp(moment, tz=timezone.utc).strftime("%Y-%m")


def _secure_database_files(path: pathlib.Path) -> None:
    """Keep the ledger and SQLite sidecars private when the OS permits it."""
    for candidate in (path, path.with_name(f"{path.name}-wal"), path.with_name(f"{path.name}-shm")):
        if not candidate.exists():
            continue
        try:
            candidate.chmod(0o600)
        except OSError:
            pass


def _connect(env: Mapping[str, str] | None = None) -> sqlite3.Connection:
    """Open the private ledger and ensure its schema exists."""
    path = _database_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(path, timeout=15, isolation_level=None)
    database.row_factory = sqlite3.Row
    database.execute("PRAGMA foreign_keys = ON")
    database.execute("PRAGMA busy_timeout = 15000")
    database.execute("PRAGMA journal_mode = WAL")
    database.executescript(
        """
        CREATE TABLE IF NOT EXISTS credit_accounts (
          workspace_id TEXT NOT NULL,
          period TEXT NOT NULL,
          allowance INTEGER NOT NULL CHECK(allowance >= 0),
          spent INTEGER NOT NULL DEFAULT 0 CHECK(spent >= 0),
          reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved >= 0),
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          PRIMARY KEY (workspace_id, period),
          CHECK(spent + reserved <= allowance)
        );
        CREATE TABLE IF NOT EXISTS credit_reservations (
          reservation_id TEXT PRIMARY KEY,
          workspace_id TEXT NOT NULL,
          period TEXT NOT NULL,
          reserved_amount INTEGER NOT NULL CHECK(reserved_amount > 0),
          charged_amount INTEGER CHECK(charged_amount >= 0),
          state TEXT NOT NULL CHECK(state IN ('reserved', 'settled', 'released')),
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          FOREIGN KEY (workspace_id, period)
            REFERENCES credit_accounts(workspace_id, period)
        );
        CREATE INDEX IF NOT EXISTS credit_reservations_workspace
          ON credit_reservations(workspace_id, period, state);
        """
    )
    _secure_database_files(path)
    return database


def _account_row(
    database: sqlite3.Connection,
    workspace_id: str,
    period: str,
    allowance: int,
    now: int,
) -> sqlite3.Row:
    """Create the current monthly account once and return its immutable allowance."""
    database.execute(
        """INSERT OR IGNORE INTO credit_accounts
           (workspace_id,period,allowance,spent,reserved,created_at,updated_at)
           VALUES(?,?,?,0,0,?,?)""",
        (workspace_id, period, allowance, now, now),
    )
    row = database.execute(
        """SELECT workspace_id,period,allowance,spent,reserved
           FROM credit_accounts WHERE workspace_id=? AND period=?""",
        (workspace_id, period),
    ).fetchone()
    if row is None:  # Defensive: INSERT OR IGNORE must have produced or found it.
        raise BillingError("Le compte de crédits n'a pas pu être initialisé.")
    return row


def _safe_status(row: sqlite3.Row) -> dict[str, Any]:
    """Return only display-safe, non-identifying accounting fields."""
    allowance = int(row["allowance"])
    spent = int(row["spent"])
    reserved = int(row["reserved"])
    return {
        "period": str(row["period"]),
        "allowance": allowance,
        "spent": spent,
        "reserved": reserved,
        "available": allowance - spent - reserved,
    }


def _release_expired_reservations(
    database: sqlite3.Connection,
    workspace_id: str,
    now: int,
    ttl_seconds: int,
) -> int:
    """Atomically refund reservations left behind by a crashed worker.

    The default TTL is deliberately much longer than the longest current build
    budget (330 seconds).  Cleanup is scoped to one authenticated workspace and
    covers old billing periods too, preserving each account's audit history.
    """
    cutoff = now - ttl_seconds
    rows = database.execute(
        """SELECT period,SUM(reserved_amount) AS amount
           FROM credit_reservations
           WHERE workspace_id=? AND state='reserved' AND updated_at<=?
           GROUP BY period""",
        (workspace_id, cutoff),
    ).fetchall()
    released = 0
    for row in rows:
        amount = int(row["amount"] or 0)
        if amount <= 0:
            continue
        cursor = database.execute(
            """UPDATE credit_accounts SET reserved=reserved-?,updated_at=?
               WHERE workspace_id=? AND period=? AND reserved>=?""",
            (amount, now, workspace_id, str(row["period"]), amount),
        )
        if cursor.rowcount != 1:
            raise BillingError("Le registre de crédits est incohérent.")
        released += amount
    if released:
        database.execute(
            """UPDATE credit_reservations
               SET charged_amount=0,state='released',updated_at=?
               WHERE workspace_id=? AND state='reserved' AND updated_at<=?""",
            (now, workspace_id, cutoff),
        )
    return released


def credit_status(
    workspace_id: str,
    env: Mapping[str, str] | None = None,
    *,
    now: int | float | None = None,
) -> dict[str, Any]:
    """Return the authoritative balance for a workspace's current UTC month."""
    workspace = _opaque_id(workspace_id, "workspace_id")
    period = _period(now)
    timestamp = int(time.time() if now is None else now)
    database = _connect(env)
    try:
        database.execute("BEGIN IMMEDIATE")
        row = _account_row(database, workspace, period, _monthly_allowance(env), timestamp)
        _release_expired_reservations(
            database, workspace, timestamp, _reservation_ttl(env)
        )
        row = database.execute(
            """SELECT period,allowance,spent,reserved FROM credit_accounts
               WHERE workspace_id=? AND period=?""",
            (workspace, period),
        ).fetchone()
        database.execute("COMMIT")
        return _safe_status(row)
    except Exception:
        try:
            database.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass
        raise
    finally:
        database.close()


def reserve_credits(
    workspace_id: str,
    reservation_id: str,
    amount: int,
    env: Mapping[str, str] | None = None,
    *,
    now: int | float | None = None,
) -> dict[str, Any]:
    """Atomically reserve a maximum job budget.

    Repeating the exact call is a no-op.  Reusing an id for another workspace or
    amount is rejected rather than silently altering an existing reservation.
    """
    workspace = _opaque_id(workspace_id, "workspace_id")
    reservation = _opaque_id(reservation_id, "reservation_id")
    requested = _amount(amount, "amount", allow_zero=False)
    period = _period(now)
    timestamp = int(time.time() if now is None else now)
    database = _connect(env)
    try:
        database.execute("BEGIN IMMEDIATE")
        row = _account_row(database, workspace, period, _monthly_allowance(env), timestamp)
        _release_expired_reservations(
            database, workspace, timestamp, _reservation_ttl(env)
        )
        row = database.execute(
            """SELECT period,allowance,spent,reserved FROM credit_accounts
               WHERE workspace_id=? AND period=?""",
            (workspace, period),
        ).fetchone()
        existing = database.execute(
            """SELECT workspace_id,period,reserved_amount,state
               FROM credit_reservations WHERE reservation_id=?""",
            (reservation,),
        ).fetchone()
        if existing is not None:
            if (
                str(existing["workspace_id"]) != workspace
                or str(existing["period"]) != period
                or int(existing["reserved_amount"]) != requested
            ):
                raise BillingError("Cet identifiant de réservation est déjà utilisé autrement.")
            if str(existing["state"]) != "reserved":
                raise BillingError("Cette réservation est déjà terminée.")
            database.execute("COMMIT")
            return _safe_status(row)

        available = int(row["allowance"]) - int(row["spent"]) - int(row["reserved"])
        if requested > available:
            raise InsufficientCredits(
                f"Crédits insuffisants : {requested} requis, {available} disponibles."
            )
        database.execute(
            """INSERT INTO credit_reservations
               (reservation_id,workspace_id,period,reserved_amount,charged_amount,state,created_at,updated_at)
               VALUES(?,?,?,?,NULL,'reserved',?,?)""",
            (reservation, workspace, period, requested, timestamp, timestamp),
        )
        database.execute(
            """UPDATE credit_accounts SET reserved=reserved+?,updated_at=?
               WHERE workspace_id=? AND period=?""",
            (requested, timestamp, workspace, period),
        )
        updated = database.execute(
            "SELECT period,allowance,spent,reserved FROM credit_accounts WHERE workspace_id=? AND period=?",
            (workspace, period),
        ).fetchone()
        database.execute("COMMIT")
        return _safe_status(updated)
    except Exception:
        try:
            database.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass
        raise
    finally:
        database.close()


def reserve_available_credits(
    workspace_id: str,
    reservation_id: str,
    maximum: int,
    env: Mapping[str, str] | None = None,
    *,
    minimum: int = 20,
    now: int | float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Reserve ``min(maximum, available)`` in one database transaction.

    This is the job-start primitive used by the HTTP server.  Looking up a
    balance and then reserving it in two calls would introduce a race between
    concurrent requests.  The returned amount is the hard budget assigned to
    the job; fewer than ``minimum`` available credits fails closed.
    """
    workspace = _opaque_id(workspace_id, "workspace_id")
    reservation = _opaque_id(reservation_id, "reservation_id")
    cap = _amount(maximum, "maximum", allow_zero=False)
    floor = _amount(minimum, "minimum", allow_zero=False)
    if floor > cap:
        raise BillingError("Le minimum de réservation dépasse son maximum.")
    period = _period(now)
    timestamp = int(time.time() if now is None else now)
    database = _connect(env)
    try:
        database.execute("BEGIN IMMEDIATE")
        _account_row(database, workspace, period, _monthly_allowance(env), timestamp)
        _release_expired_reservations(
            database, workspace, timestamp, _reservation_ttl(env)
        )
        row = database.execute(
            """SELECT period,allowance,spent,reserved FROM credit_accounts
               WHERE workspace_id=? AND period=?""",
            (workspace, period),
        ).fetchone()
        existing = database.execute(
            """SELECT workspace_id,period,reserved_amount,state
               FROM credit_reservations WHERE reservation_id=?""",
            (reservation,),
        ).fetchone()
        if existing is not None:
            stored = int(existing["reserved_amount"])
            if (
                str(existing["workspace_id"]) != workspace
                or str(existing["period"]) != period
                or stored < floor
                or stored > cap
            ):
                raise BillingError("Cet identifiant de réservation est déjà utilisé autrement.")
            if str(existing["state"]) != "reserved":
                raise BillingError("Cette réservation est déjà terminée.")
            database.execute("COMMIT")
            return stored, _safe_status(row)

        available = int(row["allowance"]) - int(row["spent"]) - int(row["reserved"])
        if available < floor:
            raise InsufficientCredits(
                f"Crédits insuffisants : {floor} requis, {available} disponibles."
            )
        requested = min(cap, available)
        database.execute(
            """INSERT INTO credit_reservations
               (reservation_id,workspace_id,period,reserved_amount,charged_amount,state,created_at,updated_at)
               VALUES(?,?,?,?,NULL,'reserved',?,?)""",
            (reservation, workspace, period, requested, timestamp, timestamp),
        )
        database.execute(
            """UPDATE credit_accounts SET reserved=reserved+?,updated_at=?
               WHERE workspace_id=? AND period=?""",
            (requested, timestamp, workspace, period),
        )
        updated = database.execute(
            "SELECT period,allowance,spent,reserved FROM credit_accounts WHERE workspace_id=? AND period=?",
            (workspace, period),
        ).fetchone()
        database.execute("COMMIT")
        return requested, _safe_status(updated)
    except Exception:
        try:
            database.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass
        raise
    finally:
        database.close()


def settle_credits(
    workspace_id: str,
    reservation_id: str,
    used: int,
    env: Mapping[str, str] | None = None,
    *,
    now: int | float | None = None,
) -> dict[str, Any]:
    """Charge actual usage and atomically refund the unused reservation."""
    workspace = _opaque_id(workspace_id, "workspace_id")
    reservation = _opaque_id(reservation_id, "reservation_id")
    charged = _amount(used, "used")
    timestamp = int(time.time() if now is None else now)
    database = _connect(env)
    try:
        database.execute("BEGIN IMMEDIATE")
        row = database.execute(
            """SELECT workspace_id,period,reserved_amount,charged_amount,state
               FROM credit_reservations WHERE reservation_id=?""",
            (reservation,),
        ).fetchone()
        if row is None or str(row["workspace_id"]) != workspace:
            raise BillingError("Réservation de crédits introuvable.")
        reserved = int(row["reserved_amount"])
        state = str(row["state"])
        if charged > reserved:
            raise BillingError("Le débit réel dépasse le budget réservé.")
        if state == "settled":
            if int(row["charged_amount"]) != charged:
                raise BillingError("Cette réservation a déjà été réglée avec un autre montant.")
        elif state == "released":
            raise BillingError("Cette réservation a déjà été libérée.")
        else:
            database.execute(
                """UPDATE credit_accounts
                   SET reserved=reserved-?,spent=spent+?,updated_at=?
                   WHERE workspace_id=? AND period=?""",
                (reserved, charged, timestamp, workspace, str(row["period"])),
            )
            database.execute(
                """UPDATE credit_reservations
                   SET charged_amount=?,state='settled',updated_at=?
                   WHERE reservation_id=?""",
                (charged, timestamp, reservation),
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
    return credit_status(workspace, env, now=now)


def release_credits(
    workspace_id: str,
    reservation_id: str,
    env: Mapping[str, str] | None = None,
    *,
    now: int | float | None = None,
) -> dict[str, Any]:
    """Release a job budget that was reserved but never consumed."""
    workspace = _opaque_id(workspace_id, "workspace_id")
    reservation = _opaque_id(reservation_id, "reservation_id")
    timestamp = int(time.time() if now is None else now)
    database = _connect(env)
    try:
        database.execute("BEGIN IMMEDIATE")
        row = database.execute(
            """SELECT workspace_id,period,reserved_amount,state
               FROM credit_reservations WHERE reservation_id=?""",
            (reservation,),
        ).fetchone()
        if row is None or str(row["workspace_id"]) != workspace:
            raise BillingError("Réservation de crédits introuvable.")
        state = str(row["state"])
        if state == "settled":
            raise BillingError("Cette réservation a déjà été réglée.")
        if state == "reserved":
            database.execute(
                """UPDATE credit_accounts SET reserved=reserved-?,updated_at=?
                   WHERE workspace_id=? AND period=?""",
                (int(row["reserved_amount"]), timestamp, workspace, str(row["period"])),
            )
            database.execute(
                """UPDATE credit_reservations SET charged_amount=0,state='released',updated_at=?
                   WHERE reservation_id=?""",
                (timestamp, reservation),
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
    return credit_status(workspace, env, now=now)
