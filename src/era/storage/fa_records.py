"""Persistence for fa; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class FaRecords(Records):
    def active_class(self, class_key: str, env: str) -> list[Row]:
        """Select the active agents for this class and environment."""
        return self._db.execute("SELECT * FROM agents WHERE status='активен' AND class_key=? AND env=?", (class_key, env)).fetchall()

    def active_count(self) -> Row:
        """Count agents eligible for the population limit."""
        return self._aggregate(self._db.execute("SELECT COUNT(*) FROM agents WHERE status='активен'").fetchone())

    def known_class(self, class_key: str) -> Row | None:
        """Test whether any accepted task already uses this class."""
        return self._db.execute("SELECT 1 FROM tasks WHERE class_key=? LIMIT 1", (class_key,)).fetchone()

    def add_task(
        self,
        task: str,
        text: str,
        env: str,
        criteria: str,
        class_key: str,
        is_new: int,
        timestamp: float,
        client: str,
        project: str,
        session: str,
        learning: int,
    ) -> None:
        """Register an admitted task with its caller, class and learning permission."""
        self._db.execute(
            "INSERT INTO tasks (id, text, env, done_criteria, class_key, class_is_new, created_at, "
            "client, project, session, learning_allowed) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (task, text, env, criteria, class_key, is_new, timestamp, client, project, session, learning),
        )

    def route(self, agent: str, task: str) -> None:
        """Record the agent responsible for the routed task."""
        self._db.execute("UPDATE tasks SET agent_id=?, routed=1, status='в работе' WHERE id=?", (agent, task))

    def request_rebuild(self, agent: str) -> None:
        """Mark a weak agent for a new generation."""
        self._db.execute("UPDATE agents SET needs_rebuild=1 WHERE id=?", (agent,))

    def routable(self, class_key: str, env: str) -> list[Row]:
        """Return eligible routing candidates, newest generation first."""
        return self._db.execute(
            "SELECT * FROM agents WHERE status='активен' AND needs_rebuild=0 AND class_key=? AND env=? ORDER BY generation DESC", (class_key, env)
        ).fetchall()

    def rebuilding(self, class_key: str, env: str) -> list[Row]:
        """Return active agents already waiting for rebuilding."""
        return self._db.execute("SELECT * FROM agents WHERE status='активен' AND needs_rebuild=1 AND class_key=? AND env=?", (class_key, env)).fetchall()

    def agent(self, agent_id: str) -> Row | None:
        """Look up one agent and its stored configuration."""
        return self._db.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()

    def eligible_outcomes(self, agent: str) -> list[Row]:
        """Read learning-eligible closed outcomes for this agent's health check."""
        return self._db.execute("SELECT outcome, verified FROM borrows WHERE agent_id=? AND closed_at IS NOT NULL AND learning_allowed=1", (agent,)).fetchall()

    def generation_configuration(self, agent: str) -> Row | None:
        """Read the current agent generation and configuration for its exam context."""
        return self._db.execute("SELECT id,generation,config_json FROM agents WHERE id=?", (agent,)).fetchone()

    def latest_exam(self, agent: str) -> Row | None:
        """Read the last evaluation of the previous agent generation."""
        return self._db.execute("SELECT id FROM generations WHERE prev_agent_id=? ORDER BY at DESC,id DESC LIMIT 1", (agent,)).fetchone()

    def exam_tasks(self) -> list[Row]:
        """Read the ordered exercise inputs used to identify a rebuild context."""
        return self._db.execute("SELECT id,env,class_key,text,criteria,must_contain,source_task_id,active,holdout FROM polygon_tasks ORDER BY id").fetchall()

    def add_agent(
        self,
        agent: str,
        name: str,
        env: str,
        class_key: str,
        mission: str,
        generation: int,
        parent: str | None,
        breeder: str,
        clearances: str,
        configuration: str,
        timestamp: float,
        status: str,
        model: str,
    ) -> None:
        """Insert the new agent and its exact configuration in the birth transaction."""
        self._db.execute(
            "INSERT INTO agents (id, name, env, class_key, mission, generation, parent_id, breeder, "
            "clearances, config_json, born_at, status, model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (agent, name, env, class_key, mission, generation, parent, breeder, clearances, configuration, timestamp, status, model),
        )

    def assignment(self, task: str) -> Row | None:
        """Read the task's current scope, state and assignment immediately before birth."""
        return self._db.execute("SELECT class_key,env,agent_id,status FROM tasks WHERE id=?", (task,)).fetchone()

    def assign_new_agent(self, agent: str, task: str) -> None:
        """Assign a newly created agent to its original task."""
        self._db.execute("UPDATE tasks SET agent_id=?, status='в работе' WHERE id=?", (agent, task))

    def candidate_parent(self, agent: str) -> Row | None:
        """Verify the parent of an interrupted candidate before classifying it."""
        return self._db.execute("SELECT parent_id,status FROM agents WHERE id=?", (agent,)).fetchone()

    def previously_examined(self, agent: str) -> Row | None:
        """Check whether the candidate has a durable generation outcome."""
        return self._db.execute("SELECT 1 FROM generations WHERE agent_id=?", (agent,)).fetchone()

    def source_tasks(self, artifact: str) -> list[Row]:
        """Follow derivative lineage recursively to find the original source exercises."""
        return self._db.execute(
            "WITH RECURSIVE lineage(id) AS (SELECT ? UNION SELECT s.source_id FROM derivation_sources s "
            "JOIN lineage l ON s.derived_id=l.id) SELECT DISTINCT a.source_task_id FROM artifacts a JOIN"
            " lineage l ON a.id=l.id WHERE a.source_task_id IS NOT NULL",
            (artifact,),
        ).fetchall()

    def agent_status(self, agent: str) -> Row | None:
        """Read the current generation state under the publication fence."""
        return self._db.execute("SELECT status FROM agents WHERE id=?", (agent,)).fetchone()

    def cached_exam(self, key: str) -> Row | None:
        """Read the immutable input fingerprint and recorded exam pairs."""
        return self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()

    def save_exam(self, key: str, encoded: str, replacement: str) -> None:
        """Save the validated prior-generation exam pairs for reuse."""
        self._db.execute("INSERT INTO meta (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=?", (key, encoded, replacement))

    def reject_agent(self, agent: str) -> None:
        """Mark an examined candidate as rejected."""
        self._db.execute("UPDATE agents SET status='отклонён' WHERE id=?", (agent,))

    def record_generation(
        self,
        generation_id: str,
        candidate: str,
        previous: str,
        env: str,
        score: float,
        previous_score: float,
        passed: int,
        detail: str,
        at: float,
    ) -> None:
        """Persist the comparative exam verdict and underlying measurements."""
        self._db.execute(
            "INSERT INTO generations (id, agent_id, prev_agent_id, polygon_env, score, prev_score, passed, detail, at) VALUES (?,?,?,?,?,?,?,?,?)",
            (generation_id, candidate, previous, env, score, previous_score, passed, detail, at),
        )

    def activate_agent(self, agent: str) -> None:
        """Activate the passing candidate and clear its rebuild request."""
        self._db.execute("UPDATE agents SET status='активен', needs_rebuild=0 WHERE id=?", (agent,))

    def supersede_parent(self, agent: str) -> None:
        """Mark the old generation superseded after its replacement passes."""
        self._db.execute("UPDATE agents SET status='вытеснен' WHERE id=?", (agent,))

    def touch_session(
        self,
        session: str,
        client: str,
        project: str,
        created: float,
        timestamp: float,
    ) -> None:
        """Update session activity without erasing its last known project."""
        self._db.execute(
            "INSERT INTO client_sessions (id, client, project, started_at, last_seen) VALUES (?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen, project=CASE WHEN "
            "excluded.project!='' THEN excluded.project ELSE client_sessions.project END",
            (session, client, project, created, timestamp),
        )
