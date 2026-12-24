"""Database reads used by memory selection, typing and host-session admission."""

from __future__ import annotations

from .pg import PgCursor, Row
from typing import Iterable, Sequence
from .records import Records


class MemoryRows(Records):
    def address_head(self, *, lock: bool = False) -> str:
        """Read the owner's optional active address revision; serialize administrative writers."""
        if lock:
            from .records import is_frozen

            self._db.execute("SELECT value FROM meta WHERE key='schema_version' FOR UPDATE").required_row()
            if is_frozen(self._db):
                raise ValueError("frozen_address_store")
        row = self._db.execute("SELECT value FROM meta WHERE key='address_head_v1'").fetchone()
        return row[0] if row else ""

    def address_record(self, revision: str) -> str | None:
        """Read an immutable revision of the channel index, including its parent."""
        row = self._db.execute("SELECT value FROM meta WHERE key=?", ("address_record_v1:" + revision,)).fetchone()
        return row[0] if row else None

    def move_address_head(self, revision: str, encoded: str | None = None) -> None:
        """Append a reviewed snapshot, or restore its predecessor inside the caller's transaction."""
        if encoded is not None:
            self._db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING", ("address_record_v1:" + revision, encoded))
            if self.address_record(revision) != encoded:
                raise ValueError("address_record_conflict")
        self._db.execute("INSERT INTO meta(key,value) VALUES('address_head_v1',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (revision,))

    def live_experience(self, class_key: str, env: str) -> Iterable[Row]:
        """Stream unretired artifact IDs, bodies and beacon metadata for the exact class and environment."""
        return self._db.execute(
            "SELECT id,version,status,valid_from,valid_until,body,beacon_json FROM artifacts WHERE class_key=? AND env=? AND retired=0 ORDER BY id",
            (class_key, env),
        )

    def classes(self) -> list[str]:
        """Return sorted class names with at least one active artifact."""
        return sorted({r[0] for r in self._db.execute("SELECT DISTINCT class_key FROM artifacts WHERE retired=0")})

    def lineage_ids(self) -> set[str]:
        """Return all artifacts whose source, derivation review or lifecycle restrictions must be checked."""
        return {
            r[0]
            for r in self._db.execute(
                "SELECT derived_id FROM derivation_sources UNION SELECT derived_id FROM derivation_reviews UNION SELECT artifact_id FROM lifecycle_restrictions"
            )
        }

    def _candidates(self, kinds: Sequence[str], statuses: Sequence[str], class_key: str | None, *, count: bool) -> PgCursor:
        columns = "COUNT(*)" if count else "*"
        clause = "" if class_key is None else "AND class_key=? "
        args = () if class_key is None else (class_key,)
        kind_marks = ",".join("?" * len(kinds))
        status_marks = ",".join("?" * len(statuses))
        return self._db.execute(
            f"SELECT {columns} FROM artifacts WHERE retired=0 {clause}AND kind IN ({kind_marks}) AND status IN ({status_marks})", (*args, *kinds, *statuses)
        )

    def candidate_count(self, kinds: Sequence[str], statuses: Sequence[str], class_key: str | None = None) -> int:
        """Count nonretired candidates in the requested kinds, statuses and optional class."""
        return self._candidates(kinds, statuses, class_key, count=True).required_row()[0]

    def candidates(self, kinds: Sequence[str], statuses: Sequence[str], class_key: str | None = None) -> list[dict]:
        """Read candidate rows with the same filters as candidate_count, preserving database order."""
        return [dict(row) for row in self._candidates(kinds, statuses, class_key, count=False)]

    def neighbors(self, frontier: Sequence[str], statuses: Sequence[str]) -> list[Row]:
        """Read active permitted artifacts adjacent to either end of the given frontier."""
        marks = ",".join("?" * len(frontier))
        allowed = ",".join("?" * len(statuses))
        return self._db.execute(
            f"SELECT DISTINCT a.* FROM links l JOIN artifacts a ON (a.id=l.dst OR a.id=l.src) "
            f"WHERE (l.src IN ({marks}) OR l.dst IN ({marks})) AND a.retired=0 AND a.status IN ({allowed})",
            (*frontier, *frontier, *statuses),
        ).fetchall()

    def graph_artifacts(self) -> dict[str, dict]:
        """Load the artifact rows used for one beacon projection in stable identifier order."""
        return {r["id"]: dict(r) for r in self._db.execute("SELECT * FROM artifacts ORDER BY id")}

    def section_ids(self) -> set[str]:
        """Identify artifacts that refer to admitted document sections."""
        return {r[0] for r in self._db.execute("SELECT artifact_id FROM addressed_experience_sections")}

    def graph_links(self) -> list[dict]:
        """Read directed links in deterministic source, destination and relation order."""
        return [dict(r) for r in self._db.execute("SELECT src,dst,rel FROM links ORDER BY src,dst,rel")]

    def verified_history(self, agent_id: str) -> set[str]:
        """Find this agent's successful verified artifact applications with learning permission."""
        return {
            r[0]
            for r in self._db.execute(
                "SELECT DISTINCT artifact_id FROM application_reports WHERE agent_id=? AND result='success' AND verification='verified' AND learning_allowed=1",
                (agent_id,),
            )
        }

    def borrower_votes(self) -> list[Row]:
        """Return one vote per artifact and borrower. A verified failure takes precedence."""
        from .practice_policy import scored_sql

        return self._db.execute(
            "SELECT artifact_id, agent_id, MAX(CASE WHEN result='failure' THEN 1 ELSE 0 END) failed "
            "FROM application_reports p WHERE learning_allowed=1 AND " + scored_sql() + " GROUP BY artifact_id, agent_id"
        ).fetchall()

    def subnet_label(self, subnet_id: str) -> str:
        """Return the recorded subnet label, or an empty string when the subnet is absent."""
        row = self._db.execute("SELECT label FROM subnets WHERE id=?", (subnet_id,)).fetchone()
        return row[0] if row else ""

    def has_document(self, artifact_id: str) -> bool:
        """Check whether a complete experience document is associated with this artifact ID."""
        return self._db.execute("SELECT 1 FROM experience_documents WHERE artifact_id=?", (artifact_id,)).fetchone() is not None

    def class_hub(self, class_key: str, exclude: str, canon_status: str) -> str | None:
        """Prefer a canonical artifact when picking a class hub; exclude the requested ID."""
        row = self._db.execute(
            "SELECT id FROM artifacts WHERE class_key=? AND retired=0 AND status NOT IN ('fa_unreviewed','fa_selected') AND id!=? ORDER BY (status=?) DESC, created_at DESC LIMIT 1",
            (class_key, exclude, canon_status),
        ).fetchone()
        return row[0] if row else None

    def active_harness_tools(self) -> Iterable[Row]:
        """Read the tool declarations of active harnesses."""
        return self._db.execute("SELECT tools FROM harnesses WHERE status='активен'")

    def subnet_labels(self, class_key: str) -> list[str]:
        """Return the recorded labels belonging to the requested class."""
        return [r[0] for r in self._db.execute("SELECT label FROM subnets WHERE class_key=?", (class_key,))]

    def active_artifacts(self) -> Iterable[Row]:
        """Stream unretired artifacts in stable ID order."""
        return self._db.execute("SELECT * FROM artifacts WHERE retired=0 ORDER BY id")

    def other_active_artifacts(self, exclude: str) -> Iterable[Row]:
        """Stream neighboring review candidates in ID order, omitting the specified artifact."""
        return self._db.execute("SELECT *,xmin::text AS panel_epoch FROM artifacts WHERE id!=? AND retired=0 ORDER BY id", (exclude,))

    def active_addresses(self, now: float) -> Iterable[Row]:
        """Read metadata for nonretired artifacts whose validity interval contains the given time."""
        return self._db.execute(
            "SELECT id,version,status,title,beacon_json FROM artifacts WHERE retired=0 "
            "AND (valid_from IS NULL OR valid_from<=?) AND (valid_until IS NULL OR valid_until>?) ORDER BY id",
            (now, now),
        )

    def outside_transaction(self) -> bool:
        """Return whether the connection is outside both the database's and Era-managed transactions."""
        return not self._db.in_transaction and not getattr(self._db, "atomic_depth", 0)

    def attempt(self, attempt_id: str) -> Row | None:
        """Read a model attempt by ID without starting or changing its execution."""
        return self._db.execute("SELECT * FROM llm_attempts WHERE id=?", (attempt_id,)).fetchone()

    def any_artifacts(self) -> bool:
        """Check whether the core contains any artifact, including retired records."""
        return self._db.execute("SELECT 1 FROM artifacts LIMIT 1").fetchone() is not None

    def task_owner(self, task_id: str) -> Row | None:
        """Read the agent and project binding used to authorize an existing task."""
        return self._db.execute("SELECT agent_id,project FROM tasks WHERE id=?", (task_id,)).fetchone()

    def operation_receipt(self, operation_id: str) -> Row | None:
        """Read the operation state and stored result, or None for an unknown operation."""
        return self._db.execute("SELECT state,result FROM operations WHERE id=?", (operation_id,)).fetchone()

    def bind_namespace(self, namespace: str) -> None:
        """Bind the database to an owner namespace. A conflicting existing binding raises PermissionError."""
        self._db.execute("CREATE TABLE IF NOT EXISTS autonomy_namespace (id INTEGER PRIMARY KEY CHECK(id=1), namespace TEXT NOT NULL)")
        row = self._db.execute("SELECT namespace FROM autonomy_namespace WHERE id=1").fetchone()
        if row and row[0] != namespace:
            raise PermissionError("namespace_mismatch_use_separate_dataroot")
        self._db.execute("INSERT OR IGNORE INTO autonomy_namespace VALUES (1,?)", (namespace,))
