"""Statements for polygon operations."""

from .pg import PgCursor, Row
from .records import Records


class ExerciseRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def insert_exercise(
        self,
        exercise_id: str,
        environment: str,
        body: str,
        criteria: str,
        required_terms: str,
        source: str,
        source_task: str | None,
        class_key: str,
        at: float,
        holdout: int,
    ) -> None:
        """Insert exercise within the caller's transaction."""
        self._db.execute(
            "INSERT INTO polygon_tasks (id, env, text, criteria, must_contain, source, "
            "source_task_id, class_key, created_at, holdout) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (exercise_id, environment, body, criteria, required_terms, source, source_task, class_key, at, holdout),
        )

    def source_task(self, task_id: str) -> Row | None:
        """Return the matching row for source task, or None when absent."""
        return self.task(task_id)

    def matching_criteria(self, environment: str, criteria: str) -> PgCursor:
        """Iterate matching rows for matching criteria in database order."""
        return self._db.execute("SELECT text,must_contain FROM polygon_tasks WHERE env=? AND criteria=?", (environment, criteria))

    def count_active_class(self, class_key: str) -> Row | None:
        """Return the matching row for count active class, or None when absent."""
        return self._db.execute(
            "SELECT COUNT(*) FROM polygon_tasks pt JOIN tasks t ON pt.source_task_id = t.id WHERE t.class_key=? AND pt.active=1", (class_key,)
        ).fetchone()

    def active_exercises(self) -> list[Row]:
        """Return matching rows for active exercises from the current transaction."""
        return self._db.execute(
            "SELECT pt.*, COALESCE(NULLIF(pt.class_key,''), t.class_key) AS cls FROM polygon_tasks "
            "pt LEFT JOIN tasks t ON pt.source_task_id = t.id WHERE pt.active=1 ORDER BY "
            "pt.created_at"
        ).fetchall()

    def commit(self) -> None:
        """Commit pending writes when permitted by the caller’s transaction."""
        self._db.commit()
