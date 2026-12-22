"""Read owner settings, pending requests and learning-root metadata."""

from __future__ import annotations

from pathlib import Path
import json

import psycopg

from . import pg
from .pg_schema import schema_name as _schema_name
from .records import Records, is_frozen


def stored_root_is_frozen(path: Path) -> bool:
    """Inspect an existing root's schema read-only, before triggering any migration."""
    settings = pg.settings_from_env()
    raw = pg.checkout(settings)
    try:
        schema = _schema_name(Path(path).resolve())
        conn = pg.PgConnection(raw, schema=schema, settings=settings)
        # Transaction-scoped (not session-scoped): it resets itself on
        # COMMIT/ROLLBACK, so this never leaks read-only mode onto the pooled
        # connection's next, unrelated checkout.
        conn.execute("BEGIN")
        raw.execute("SET TRANSACTION READ ONLY")
        try:
            return is_frozen(conn)
        except psycopg.errors.UndefinedTable:
            return False  # The root has no `meta` table yet, so it has never been frozen.
        finally:
            conn.rollback()
    finally:
        pg.release(raw, settings)


class OwnerProfile(Records):
    def artifact_count(self) -> int:
        """Count all artifacts recorded when the learning root is declared."""
        return self._db.execute("SELECT COUNT(*) FROM artifacts").required_row()[0]

    def requires_review(self) -> bool:
        """Return whether a pending or ambiguous core mutation blocks another stage."""
        # A legacy queue read failed before its snapshot and dispatch intent. Keep
        # the historical unknown receipt, but do not block unrelated maintenance
        # when both the exact local failure and absence of effects are provable.
        rows = self._db.execute(
            "SELECT o.error, (o.kind='lifecycle_stage' AND o.state='unknown' AND o.stage='accepted' "
            "AND o.id=o.logical_key AND left(o.logical_key,16)='lifecycle_stage:' AND o.data='{}' AND o.result='{}' "
            "AND NOT EXISTS (SELECT 1 FROM llm_attempts a WHERE a.operation_id=o.id OR a.execution_id=o.id) "
            "AND NOT EXISTS (SELECT 1 FROM lifecycle_reviews r WHERE r.operation_id=o.id)) "
            "FROM operations o WHERE o.state IN ('pending','unknown')"
        )
        for error, unclaimed in rows:
            if not unclaimed:
                return True
            try:
                failure = json.loads(error)
            except (TypeError, ValueError):
                return True
            if (
                not isinstance(failure, dict)
                or failure.get("error_type") != "NoActiveSqlTransaction"
                or failure.get("detail") != "sqlstate_25P01:NoActiveSqlTransaction"
            ):
                return True
        return False

    def memory_policy(self) -> str | None:
        """Return the stored policy JSON, or None for a profile without an override."""
        row = self._db.execute("SELECT value FROM meta WHERE key='memory_policy'").fetchone()
        return row[0] if row is not None else None

    def setting(self, key: str) -> float | str | None:
        """Read a raw numeric setting, including values encoded by older clients."""
        row = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row is not None else None

    def settings(self) -> dict[str, float | str | None]:
        """Read all setting overrides without normalizing or rewriting their stored values."""
        return {r[0]: r[1] for r in self._db.execute("SELECT key,value FROM settings")}
