"""Statements for standalone session operations."""

from .pg import Row
from .records import Records


class SessionRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def insert_environment(self, name: str, title: str, profile: str, axes: str, read_roots: str, at: float) -> None:
        """Insert environment within the caller's transaction."""
        self._db.execute(
            "INSERT INTO environments(name,title,profile,axes,read_roots,created_at) VALUES(?,?,?,?,?,?)", (name, title, profile, axes, read_roots, at)
        )

    def insert_harness(self, harness_id: str, environment: str, tools: str, limits: str, interventions: str, at: float) -> None:
        """Insert harness within the caller's transaction."""
        self._db.execute(
            "INSERT INTO harnesses(id,env,version,tools,limits,interventions,created_at) VALUES(?,?,1,?,?,?,?)",
            (harness_id, environment, tools, limits, interventions, at),
        )

    def completed_model_dispatches(self, begin: str, address: str, publish: str) -> list[Row]:
        """Return matching rows for completed model dispatches from the current transaction."""
        return self._db.execute(
            "SELECT a.id, CASE WHEN COUNT(e.seq)=1 THEN MAX(e.detail) END AS meta FROM "
            "llm_attempts a LEFT JOIN events e ON e.ref=a.id AND e.kind='llm.transport_meta' WHERE "
            "(a.operation_id IN (?,?,?,?,?,?) OR a.operation_id LIKE ? OR a.operation_id LIKE ?) AND a.status='completed' AND a.finished_at IS NOT NULL "
            "GROUP BY a.id ORDER BY a.started_at,a.id",
            (
                begin,
                address,
                publish,
                "autonomy-slice:" + begin.removeprefix("autonomy-begin:"),
                "autonomy-facts:" + begin.removeprefix("autonomy-begin:"),
                "autonomy-facts:" + address.removeprefix("autonomy-address:"),
                "autonomy-reencode:" + begin.removeprefix("autonomy-begin:") + ":%",
                "autonomy-facts:" + begin.removeprefix("autonomy-begin:") + ":%",
            ),
        ).fetchall()

    def count_artifacts(self) -> Row:
        """Return the aggregate row for count artifacts."""
        return self._aggregate(self._db.execute("SELECT COUNT(*) FROM artifacts").fetchone())
