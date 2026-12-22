"""PostgreSQL pool, positional SQL parameters and named or indexed row access."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg
import psycopg.rows
from psycopg_pool import ConnectionPool

__all__ = [
    "Row",
    "PgConnection",
    "PgCursor",
    "READ_ONLY_SNAPSHOT_SQL",
    "settings_from_env",
    "connection_string",
    "get_pool",
    "checkout",
    "advisory_lock",
    "close_all_pools",
]

# Shared by every call site that opens a read-only consistent snapshot
# (database.py, full_snapshot.py, owner_upgrade.py, schema_readiness.py and
# the *_records.py read paths), so the isolation level stays in one place.
READ_ONLY_SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


# ---------------------------------------------------------------------------
# Connection settings
# ---------------------------------------------------------------------------


def settings_from_env(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Read discrete Postgres connection settings from the environment.

    Separate host/port/user/password/dbname variables were chosen over a
    single DSN so each can be managed as an independent secret/config value.
    """
    env = os.environ if env is None else env
    missing = [name for name in ("ERA_PG_HOST", "ERA_PG_USER", "ERA_PG_PASSWORD", "ERA_PG_DBNAME") if not env.get(name)]
    if missing:
        raise RuntimeError("era_postgres_configuration_missing:" + ",".join(missing))
    return dict(
        host=env["ERA_PG_HOST"],
        port=int(env.get("ERA_PG_PORT") or 5432),
        user=env["ERA_PG_USER"],
        password=env["ERA_PG_PASSWORD"],
        dbname=env["ERA_PG_DBNAME"],
        # The server is assumed remote/shared; require an encrypted channel
        # unless an operator explicitly opts out for a trusted private link.
        sslmode=env.get("ERA_PG_SSLMODE") or "require",
        connect_timeout=int(env.get("ERA_PG_CONNECT_TIMEOUT_S") or 10),
    )


def _escape(value: Any) -> str:
    text = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{text}'"


def connection_string(settings: Mapping[str, Any]) -> str:
    """Build a libpq keyword/value connection string from discrete settings."""
    return " ".join(f"{key}={_escape(value)}" for key, value in settings.items())


_pools_lock = threading.Lock()
_pools: dict[tuple[Any, ...], ConnectionPool] = {}


def get_pool(settings: Mapping[str, Any] | None = None, *, receipts: bool = False) -> ConnectionPool:
    """Return the process-wide pool for these settings, opening it on first use."""
    resolved = dict(settings) if settings is not None else settings_from_env()
    key = (receipts, *sorted(resolved.items()))
    with _pools_lock:
        pool = _pools.get(key)
        if pool is None:
            pool = ConnectionPool(
                conninfo=connection_string(resolved),
                min_size=0,
                check=ConnectionPool.check_connection,
                max_size=2 if receipts else int(os.environ.get("ERA_PG_POOL_MAX") or 8),
                kwargs={"autocommit": True, "row_factory": psycopg.rows.tuple_row},
                open=True,
            )
            _pools[key] = pool
        return pool


def close_all_pools() -> None:
    """Close every pool opened by this process (used by tests and `after_fork`)."""
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close()


def _after_fork() -> None:
    # Pooled sockets belong to the parent process; a forked child must never
    # reuse them. Drop references without touching the inherited descriptors.
    # The inherited lock may have belonged to a thread that no longer exists.
    global _pools_lock, _pools
    _pools_lock = threading.Lock()
    _pools = {}


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def checkout(settings: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> psycopg.Connection:
    """Check a raw connection out of the pool for the caller to hold indefinitely.

    Mirrors sqlite3's one-connection-per-thread model: the caller keeps this
    connection until it calls :func:`release`, rather than returning it to the
    pool between statements.
    """
    from ..foundation import operation_metrics

    pool = get_pool(settings)
    if not operation_metrics.active():
        return pool.getconn(timeout=timeout)
    stats = pool.get_stats()
    with operation_metrics.stage("pool_pressure", busy=stats["pool_size"] - stats["pool_available"], waiting=stats["requests_waiting"]):
        return pool.getconn(timeout=timeout)


def release(conn: psycopg.Connection, settings: Mapping[str, Any] | None = None) -> None:
    """Return a connection checked out with :func:`checkout` back to its pool."""
    try:
        if conn.pgconn.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
    except psycopg.Error:
        pass
    get_pool(settings).putconn(conn)


def check_connection() -> None:
    """Check configuration and server reachability before allocating an owner directory."""
    settings = settings_from_env()
    connection = checkout(settings)
    try:
        connection.execute("SELECT 1")
    finally:
        release(connection, settings)


def advisory_lock(conn: psycopg.Connection, key: str) -> None:
    """Hold a session-level Postgres advisory lock for ``key`` until the connection closes.

    Used narrowly to serialize one-time setup (migrations, per-namespace DDL)
    across concurrent processes/threads; it is not a general writer lock.
    """
    lock_id = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF
    conn.execute("SELECT pg_advisory_lock(%s)", (lock_id,))


# ---------------------------------------------------------------------------
# sqlite3.Row-compatible row object
# ---------------------------------------------------------------------------


class Row:
    """A tuple-like object addressable by column name, mirroring ``sqlite3.Row``.

    Supports ``row["col"]``, ``row[0]``, ``dict(row)`` (via ``keys()``), and
    iteration over *values* (not keys), exactly like ``sqlite3.Row``. Wraps a
    plain tuple rather than subclassing it: CPython does not allow adding
    per-instance slots to a ``tuple`` subclass.
    """

    __slots__ = ("_columns", "_values")

    def __init__(self, columns: Sequence[str], values: Sequence[Any]) -> None:
        self._columns = tuple(columns)
        self._values = tuple(values)

    def keys(self) -> list[str]:
        """Return the row's column names in select order."""
        return list(self._columns)

    def __getitem__(self, key: str | int | slice) -> Any:
        if isinstance(key, str):
            try:
                index = self._columns.index(key)
            except ValueError:
                raise IndexError(f"No item with that key: {key}") from None
            return self._values[index]
        return self._values[key]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Row):
            return self._values == other._values
        if isinstance(other, tuple):
            return self._values == other
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._values)

    def __repr__(self) -> str:
        return "Row" + repr(dict(zip(self._columns, self._values)))


# ---------------------------------------------------------------------------
# Placeholder / PRAGMA translation
# ---------------------------------------------------------------------------

_TABLE_INFO = re.compile(r"^\s*PRAGMA\s+(?:main\.)?table_info\(\s*\"?(\w+)\"?\s*\)\s*;?\s*$", re.IGNORECASE)
_PRAGMA = re.compile(r"^\s*PRAGMA\b", re.IGNORECASE)
_BEGIN = re.compile(r"^\s*BEGIN\b", re.IGNORECASE)
_INSERT_TABLE = re.compile(r"^\s*INSERT\s+INTO\s+(?:\w+\.)?\"?(\w+)\"?", re.IGNORECASE)
_INSERT_OR_IGNORE = re.compile(r"^(\s*)INSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_INSERT_OR_ABORT = re.compile(r"^(\s*)INSERT\s+OR\s+ABORT\s+INTO\b", re.IGNORECASE)


def _translate_insert_or(sql: str) -> str:
    """SQLite's ``INSERT OR IGNORE``/``INSERT OR ABORT`` have no Postgres syntax equivalent.

    ``OR ABORT`` is SQLite's default conflict behaviour for a plain INSERT
    (fail with an error), so it is simply dropped. ``OR IGNORE`` becomes
    ``ON CONFLICT DO NOTHING``, appended to the statement; Postgres accepts an
    unqualified ``ON CONFLICT DO NOTHING`` that applies to any unique/exclusion
    violation, matching SQLite's "ignore any conflict" semantics without
    needing to know which column(s) actually conflicted.
    """
    match = _INSERT_OR_IGNORE.match(sql)
    if match:
        rest = sql[match.end() :]
        body = sql[: match.start(1)] + "INSERT INTO" + rest
        return body.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    match = _INSERT_OR_ABORT.match(sql)
    if match:
        rest = sql[match.end() :]
        return sql[: match.start(1)] + "INSERT INTO" + rest
    return sql


# INSERT targets whose row identity is a database-assigned identity column,
# mirroring sqlite's AUTOINCREMENT + cursor.lastrowid.
_IDENTITY_COLUMNS = {"events": "seq"}


def _translate_placeholders(sql: str) -> str:
    """Rewrite ``?`` positional placeholders to psycopg's ``%s``, outside string literals."""
    escaped = sql.replace("%", "%%")
    out: list[str] = []
    in_string = False
    for ch in escaped:
        if ch == "'":
            in_string = not in_string
            out.append(ch)
        elif ch == "?" and not in_string:
            out.append("%s")
        else:
            out.append(ch)
    return "".join(out)


def _with_returning(sql: str) -> tuple[str, str | None]:
    if "RETURNING" in sql.upper():
        return sql, None
    match = _INSERT_TABLE.match(sql)
    column = _IDENTITY_COLUMNS.get(match.group(1)) if match else None
    if column is None:
        return sql, None
    return sql.rstrip().rstrip(";") + f" RETURNING {column}", column


# ---------------------------------------------------------------------------
# Cursor / Connection compatibility wrappers
# ---------------------------------------------------------------------------


class PgCursor:
    """Adapts a psycopg cursor to the sqlite3.Cursor surface used throughout storage."""

    def __init__(self, connection: "PgConnection", cursor: psycopg.Cursor) -> None:
        self._connection = connection
        self._cursor = cursor
        self.lastrowid: int | None = None
        self._override: list[Row] | None = None
        self._override_index = 0

    def execute(self, sql: str, parameters: Sequence[Any] | Mapping[str, Any] = ()) -> "PgCursor":
        """Run one statement (``?``-placeholders) on this cursor and return it, sqlite3-style."""
        self._connection._run(self, sql, parameters)
        return self

    def executemany(self, sql: str, seq_of_parameters: Iterable[Sequence[Any]]) -> "PgCursor":
        """Run one statement once per parameter set."""
        self._cursor.executemany(_translate_placeholders(sql), list(seq_of_parameters))
        return self

    def _wrap(self, raw: Any) -> Row:
        columns = [d.name for d in self._cursor.description or ()]
        return Row(columns, raw)

    def fetchone(self) -> Row | None:
        """Return the next row, or ``None`` when there are no more."""
        if self._override is not None:
            if self._override_index >= len(self._override):
                return None
            row = self._override[self._override_index]
            self._override_index += 1
            return row
        raw = self._cursor.fetchone()
        return None if raw is None else self._wrap(raw)

    def required_row(self) -> Row:
        """Read a guaranteed row, e.g. from a scalar aggregate."""
        row = self.fetchone()
        if row is None:
            raise RuntimeError("postgres_required_row_missing")
        return row

    def fetchall(self) -> list[Row]:
        """Return every remaining row."""
        if self._override is not None:
            rows, self._override_index = self._override[self._override_index :], len(self._override)
            return rows
        return [self._wrap(r) for r in self._cursor.fetchall()]

    def fetchmany(self, size: int | None = None) -> list[Row]:
        """Return up to ``size`` remaining rows (the cursor's own batch size when omitted)."""
        if self._override is not None:
            end = len(self._override) if size is None else self._override_index + size
            rows = self._override[self._override_index : end]
            self._override_index = end
            return rows
        batch = self._cursor.fetchmany(size) if size is not None else self._cursor.fetchmany()
        return [self._wrap(r) for r in batch]

    def __iter__(self) -> Iterator[Row]:
        if self._override is not None:
            yield from self._override[self._override_index :]
            self._override_index = len(self._override)
            return
        for raw in self._cursor:
            yield self._wrap(raw)

    @property
    def rowcount(self) -> int:
        """Number of rows affected or returned by the last statement."""
        if self._override is not None:
            return len(self._override)
        return self._cursor.rowcount

    @property
    def description(self) -> Any:
        """The underlying psycopg cursor's column description, sqlite3.Cursor-style."""
        return self._cursor.description

    def close(self) -> None:
        """Close the underlying psycopg cursor."""
        self._cursor.close()


class PgConnection:
    """Adapts a pooled psycopg connection to the sqlite3.Connection surface.

    Transactions are driven with explicit ``BEGIN``/``COMMIT``/``ROLLBACK``/
    ``SAVEPOINT`` text (the underlying psycopg connection is in autocommit
    mode, so those statements reach Postgres verbatim), matching how the
    storage layer already manages its own transaction/savepoint nesting.
    """

    row_factory = Row  # kept for call sites that merely check truthiness
    atomic_depth = 0  # nested-savepoint depth; see era.storage.database.atomic()

    def __init__(self, raw: psycopg.Connection, *, schema: str, settings: Mapping[str, Any] | None = None) -> None:
        self._raw = raw
        self._settings = settings
        self.schema = schema
        self._closed = False
        self._detached = False
        self._operation_owner: str | None = None
        self._contexts: list[bool] = []
        self._in_transaction = False
        raw.execute(f'SET search_path TO "{schema}"')

    @property
    def closed(self) -> bool:
        """A socket discarded by the server must never be treated as an idle one."""
        return self._closed or self._raw.closed

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("postgres_connection_released")
        if not self._raw.closed:
            return
        if self.in_transaction or self.atomic_depth or self._contexts:
            raise RuntimeError("postgres_connection_lost_reconcile_before_retry")
        # A previous operation failed. Never replay it here. Rebind the next
        # independent operation only to an existing schema.
        if not self._detached:
            release(self._raw, self._settings)
            self._detached = True
        raw = checkout(self._settings)
        try:
            raw.execute(f'SET search_path TO "{self.schema}"')
            if raw.execute("SELECT current_schema()").fetchone() != (self.schema,):
                raise RuntimeError("postgres_reconnected_schema_missing")
        except BaseException:
            release(raw, self._settings)
            raise
        self._raw, self._detached = raw, False
        self._operation_owner = None

    def operation_owner(self) -> str:
        """Keep one liveness marker per writer session, independent of transaction boundaries."""
        self._ensure_open()
        if self._operation_owner is None:
            token = uuid.uuid4().hex
            self._raw.execute("SELECT pg_advisory_lock(hashtextextended(%s, 2))", (token,))
            self._operation_owner = token
        return self._operation_owner

    @contextmanager
    def receipt_snapshot(self) -> Iterator["PgConnection"]:
        """Bound committed receipt reads independently of work waiting for the main pool."""
        pool = get_pool(self._settings, receipts=True)
        with pool.connection(timeout=1.5) as raw:
            snapshot = PgConnection(raw, schema=self.schema, settings=self._settings)
            try:
                with snapshot:
                    snapshot.execute(READ_ONLY_SNAPSHOT_SQL)
                    snapshot.execute("SET LOCAL statement_timeout = '1500ms'")
                    snapshot.execute("SET LOCAL lock_timeout = '500ms'")
                    yield snapshot
            finally:
                # The outer pool context owns this socket, including rollback on errors.
                snapshot._closed = True

    def probe_idle(self) -> bool:
        """Check only the idle socket. No data or mutation statement is replayed."""
        if self.in_transaction or self._contexts or self.atomic_depth:
            return False
        if self._closed:
            raise RuntimeError("postgres_connection_released")
        if not self._raw.closed:
            try:
                ConnectionPool.check_connection(self._raw)
                return False
            except (psycopg.OperationalError, psycopg.InterfaceError):
                # A severed or already-closed socket can surface as either error;
                # both mean the idle connection is unusable and must be replaced.
                self._raw.close()
        self._ensure_open()
        return True

    def cursor(self) -> PgCursor:
        """Open a new cursor on this connection, sqlite3.Connection-style."""
        self._ensure_open()
        return PgCursor(self, self._raw.cursor())

    def execute(self, sql: str, parameters: Sequence[Any] | Mapping[str, Any] = ()) -> PgCursor:
        """Run one statement (``?``-placeholders) and return a fresh cursor positioned on its results."""
        cursor = self.cursor()
        self._run(cursor, sql, parameters)
        return cursor

    def executemany(self, sql: str, seq_of_parameters: Iterable[Sequence[Any]]) -> None:
        """Run one statement once per parameter set."""
        self._ensure_open()
        self._raw.cursor().executemany(_translate_placeholders(sql), list(seq_of_parameters))

    def commit(self) -> None:
        """Commit pending writes, unless an enclosing atomic() stage defers it."""
        if self.atomic_depth:
            return
        if self._in_transaction:
            try:
                # A caught statement error leaves PostgreSQL in INERROR. COMMIT
                # then succeeds at the protocol level but reports ROLLBACK.
                if self._raw.execute("COMMIT").statusmessage == "ROLLBACK":
                    raise RuntimeError("postgres_transaction_rolled_back")
            finally:
                self._in_transaction = False

    def rollback(self) -> None:
        """Roll back the current transaction, if one is open."""
        if self._in_transaction:
            try:
                if not self._raw.closed:
                    self._raw.execute("ROLLBACK")
            finally:
                self._in_transaction = False

    def close(self) -> None:
        """Roll back any open transaction and return the pooled connection."""
        if self._closed:
            return
        self._closed = True
        if self._detached:
            return
        try:
            self.rollback()
            if self._operation_owner is not None and not self._raw.closed:
                self._raw.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 2))", (self._operation_owner,))
        except psycopg.Error:
            # Never pool a socket with an unresolved transaction or session lock.
            self._raw.close()
        finally:
            release(self._raw, self._settings)

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction is currently open on this connection."""
        return self._in_transaction

    def __enter__(self) -> "PgConnection":
        outer = not self.in_transaction
        self.execute("BEGIN" if outer else f"SAVEPOINT era_context_{len(self._contexts)}")
        self._contexts.append(outer)
        self.atomic_depth += 1
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.atomic_depth -= 1
        if self._contexts.pop():
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        else:
            name = f"era_context_{len(self._contexts)}"
            if exc_type is not None:
                self.execute("ROLLBACK TO SAVEPOINT " + name)
            self.execute("RELEASE SAVEPOINT " + name)

    # -- internals -----------------------------------------------------------

    def _run(self, wrapper: PgCursor, sql: str, parameters: Sequence[Any] | Mapping[str, Any]) -> None:
        stripped = sql.strip()
        upper = stripped.upper().rstrip(";")
        if _BEGIN.match(stripped):
            wrapper._cursor.execute("BEGIN" if upper == "BEGIN IMMEDIATE" else stripped)
            self._in_transaction = True
            return
        if upper == "COMMIT":
            self.commit()
            return
        if upper == "ROLLBACK":
            self.rollback()
            return
        if match := _TABLE_INFO.match(stripped):
            wrapper._override, wrapper._override_index = self._table_info(match.group(1)), 0
            return
        if _PRAGMA.match(stripped):
            wrapper._override, wrapper._override_index = [], 0
            return
        translated, identity_column = _with_returning(_translate_placeholders(_translate_insert_or(stripped)))
        bound = tuple(parameters.values()) if isinstance(parameters, Mapping) else tuple(parameters)
        wrapper._cursor.execute(translated, bound)
        if identity_column is not None:
            value = wrapper._cursor.fetchone()
            wrapper.lastrowid = value[0] if value else None

    def _table_info(self, table: str) -> list[Row]:
        cursor = self._raw.cursor()
        cursor.execute(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s "
            "ORDER BY ordinal_position",
            (table,),
        )
        columns = ("cid", "name", "type", "notnull", "dflt_value", "pk")
        return [
            Row(columns, (i, name, dtype, 0 if nullable == "YES" else 1, default, 0)) for i, (name, dtype, nullable, default) in enumerate(cursor.fetchall())
        ]
