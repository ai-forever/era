"""Read-only readiness check against the `core` schema built by this Era release."""

from __future__ import annotations

from pathlib import Path
import hashlib

import psycopg

from . import pg, memory_policy
from .pg import PgConnection
from .pg_schema import schema_name as _schema_name


def _head_revision() -> str:
    from alembic.script import ScriptDirectory

    script = ScriptDirectory(str(Path(__file__).parent / "migrations"))
    revision = script.get_current_head()
    if not revision:
        raise ValueError("missing_alembic_revision")
    return revision


REQUIRED_TABLES = frozenset(
    [
        "addressed_experience_sections",
        "addressed_experience_sources",
        "addressed_source_staging",
        "agents",
        "alembic_version",
        "application_reports",
        "application_verifications",
        "applications",
        "artifact_relations",
        "artifacts",
        "authors",
        "autonomy_namespace",
        "borrow_deliveries",
        "borrow_contexts",
        "borrows",
        "client_sessions",
        "derivation_reviews",
        "derivation_source_snapshots",
        "derivation_sources",
        "environments",
        "events",
        "experience_documents",
        "experience_parts",
        "experience_uploads",
        "gate_requests",
        "generations",
        "harnesses",
        "judgments",
        "lifecycle_restrictions",
        "lifecycle_reviews",
        "links",
        "llm_attempts",
        "llm_calls",
        "meta",
        "metric_snapshots",
        "mindset",
        "operations",
        "polygon_tasks",
        "predispatch_report_holds",
        "publication_holds",
        "reputation",
        "settings",
        "snapshots",
        "subnets",
        "tasks",
        "trajectory_observations",
        "trajectory_plans",
        "trajectory_records",
        "weights",
    ]
)


def require_ready(conn: PgConnection, *, allow_frozen: bool = False, prior: bool = False) -> None:
    """Reject partial, incompatible or frozen state before opening the owner."""
    rows = conn.execute("SELECT relname FROM pg_class WHERE relnamespace=to_regnamespace(?) AND relkind IN ('r','p')", (conn.schema,))
    missing = REQUIRED_TABLES.difference(r[0] for r in rows) - ({"borrow_contexts"} if prior else set())
    if missing:
        raise ValueError("learning_schema_missing:" + ",".join(sorted(missing)))
    if [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")] != ["0001" if prior else _head_revision()]:
        raise ValueError("incompatible_alembic_revision")
    meta = {r[0]: r[1] for r in conn.execute("SELECT key,value FROM meta WHERE key IN (?,?)", ("schema_version", "snapshot_frozen"))}
    if meta.get("schema_version") != "1":
        raise ValueError("incompatible_schema_version")
    if meta.get("snapshot_frozen") not in (None, "0", "1"):
        raise ValueError("invalid_snapshot_state")
    if not allow_frozen and meta.get("snapshot_frozen") == "1":
        raise ValueError("standalone_learning_root_is_frozen")
    memory_policy.require_current(conn)
    conn.execute("SELECT text,id,env,done_criteria FROM tasks LIMIT 0")
    conn.execute("SELECT id,version,body,beacon_json FROM artifacts LIMIT 0")
    if prior:
        from .panel_integrity import require_consistent_panels

        require_consistent_panels(conn.execute)
    else:
        conn.execute("SELECT total_tokens,usage_invalid FROM llm_attempts LIMIT 0")
        conn.execute("SELECT digest,payload FROM borrow_contexts LIMIT 0")
        indexes = conn.execute(
            "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid "
            "WHERE c.relnamespace=to_regnamespace(?) AND i.indisvalid AND i.indisunique "
            "AND c.relname IN ('era_panel_once','era_judge_once')",
            (conn.schema,),
        ).required_row()
        if indexes[0] != 2:
            raise ValueError("panel_uniqueness_missing")


def _check_owner(conn: PgConnection, root: Path, namespace: str) -> None:
    from . import pg_namespace
    from .session_integrity import require_task_links, verify_chain
    from ..foundation.runtime_io import canonical

    if not conn.execute("SELECT 1 FROM environments e JOIN harnesses h ON h.env=e.name WHERE e.name='standalone-terminal' LIMIT 1").fetchone():
        raise ValueError("standalone_environment_incomplete")
    expected = conn.execute("SELECT namespace FROM autonomy_namespace WHERE id=1").fetchone()
    if expected and expected[0] != namespace:
        raise ValueError("standalone_namespace_mismatch")
    head = conn.execute("SELECT value FROM meta WHERE key='owner_journal_head'").fetchone()
    key = root / "journals" / hashlib.sha256(namespace.encode()).hexdigest()[:24] / "session-journal"
    journal = pg_namespace.schema_name("host_session", str(key.resolve()))
    binding = root / "session-binding.json"
    if not conn.execute("SELECT 1 FROM pg_namespace WHERE nspname=?", (journal,)).fetchone():
        if head or expected or binding.exists() or (root / "result-commitments").exists() or conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
            raise ValueError("owner_session_journal_missing")
        return
    conn.execute(f'SET LOCAL search_path TO "{journal}"')
    present = {row[0] for row in conn.execute("SELECT relname FROM pg_class WHERE relnamespace=to_regnamespace(?) AND relkind='r'", (journal,))}
    required = {"events", "tasks", "standalone_task_limits", "sessions", "journal_meta", "stages"}
    if not required <= present:
        raise ValueError("session_journal_tables_missing:" + ",".join(sorted(required - present)))
    tip = conn.execute("SELECT seq,chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    recorded = conn.execute("SELECT value FROM journal_meta WHERE key='chain_tip'").fetchone()
    if (head[0] if head else None) != (tip[1] if tip else None) or (recorded[0] if recorded else None) != (canonical([tip[0], tip[1]]) if tip else None):
        raise ValueError("session_journal_incomplete")
    verify_chain(conn)
    require_task_links(conn, conn.schema, binding)


def learning_schema_error(database: str | Path, *, namespace: str | None = None) -> str:
    """Return a stable reason, without creating a root or exposing database details."""
    settings = pg.settings_from_env()
    raw = pg.checkout(settings)
    try:
        conn = PgConnection(raw, schema=_schema_name(Path(database).resolve()), settings=settings)
        with conn:
            conn.execute(pg.READ_ONLY_SNAPSHOT_SQL)
            require_ready(conn)
            from .panel_integrity import require_consistent_panels

            require_consistent_panels(conn.execute)
            if namespace is not None:
                _check_owner(conn, Path(database).resolve().parent.parent, namespace)
    except (ValueError, RuntimeError) as exc:
        return str(exc)
    except psycopg.Error as exc:
        return "learning_schema_unavailable:" + (exc.sqlstate or "connection")
    finally:
        pg.release(raw, settings)
    return ""


def learning_schema_ready(database: str | Path) -> bool:
    """Read-only check, independent of global process-root selection."""
    return not learning_schema_error(database)
