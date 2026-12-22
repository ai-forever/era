"""Persistence for long_experience; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class LongExperienceRecords(Records):
    def owner_status(self, agent: str) -> Row | None:
        """Read the agent state before authorizing a document operation."""
        return self._db.execute("SELECT status FROM agents WHERE id=?", (agent,)).fetchone()

    def parts(self, upload: str) -> list[Row]:
        """Return the original input parts in manifest order."""
        return self._db.execute("SELECT * FROM experience_parts WHERE upload_id=? ORDER BY part_index", (upload,)).fetchall()

    def upload_by_document(self, agent: str, task: str, document: str) -> Row | None:
        """Retrieve the exact upload belonging to this agent and task."""
        return self._db.execute("SELECT * FROM experience_uploads WHERE agent_id=? AND task_id=? AND document_id=?", (agent, task, document)).fetchone()

    def part(self, upload: str, index: int) -> Row | None:
        """Return the fragment already recorded at the given position."""
        return self._db.execute("SELECT * FROM experience_parts WHERE upload_id=? AND part_index=?", (upload, index)).fetchone()

    def upload_usage(self, agent: str, task: str) -> Row | None:
        """Count active uploads and charged raw characters for a task."""
        return self._db.execute(
            "SELECT COUNT(CASE WHEN complete>=0 THEN 1 END),COALESCE(SUM(raw_chars),0) FROM experience_uploads WHERE agent_id=? AND task_id=?", (agent, task)
        ).fetchone()

    def create_upload(self, upload: str, agent: str, task: str, document: str, timestamp: float) -> None:
        """Begin an upload with its document identifier and original owner."""
        self._db.execute(
            "INSERT INTO experience_uploads(id,agent_id,task_id,document_id,created_at) VALUES(?,?,?,?,?)", (upload, agent, task, document, timestamp)
        )

    def upload(self, upload_id: str) -> Row | None:
        """Read the current completion state and document manifest."""
        return self._db.execute("SELECT * FROM experience_uploads WHERE id=?", (upload_id,)).fetchone()

    def part_count(self, upload: str) -> Row | None:
        """Count the original fragments before appending a new one."""
        return self._db.execute("SELECT COUNT(*) FROM experience_parts WHERE upload_id=?", (upload,)).fetchone()

    def append_part(self, upload: str, index: int, chars: int, digest: str, text: str, final: int) -> None:
        """Record a fragment with its raw digest and final flag."""
        self._db.execute(
            "INSERT INTO experience_parts(upload_id,part_index,raw_chars,raw_sha256,text,final) VALUES(?,?,?,?,?,?)",
            (upload, index, chars, digest, text, final),
        )

    def add_chars(self, chars: int, upload: str) -> None:
        """Account for the accepted raw characters on the upload."""
        self._db.execute("UPDATE experience_uploads SET raw_chars=raw_chars+? WHERE id=?", (chars, upload))

    def clear_part_text(self, upload: str) -> None:
        """Release raw part text after completion or cancellation while retaining hashes."""
        self._db.execute("UPDATE experience_parts SET text='' WHERE upload_id=?", (upload,))

    def complete(self, body: str, digest: str, manifest: str, count: int, upload: str) -> None:
        """Publish the final document and original fragment manifest together."""
        self._db.execute(
            "UPDATE experience_uploads SET complete=1,body=?,sha256=?,raw_manifest_sha256=?,part_count=? WHERE id=?", (body, digest, manifest, count, upload)
        )

    def cancel_state(self, agent: str, task: str, document: str) -> Row | None:
        """Find the owned upload and its current state before cancellation."""
        return self._db.execute(
            "SELECT id,complete FROM experience_uploads WHERE agent_id=? AND task_id=? AND document_id=?", (agent, task, document)
        ).fetchone()

    def cancel(self, upload: str) -> None:
        """Mark a cancellable upload as abandoned."""
        self._db.execute("UPDATE experience_uploads SET complete=-1 WHERE id=?", (upload,))

    def task_uploads(self, agent: str, task: str) -> list[Row]:
        """List the task's document uploads in creation order."""
        return self._db.execute("SELECT * FROM experience_uploads WHERE agent_id=? AND task_id=? ORDER BY created_at,id", (agent, task)).fetchall()

    def last_part(self, upload: str) -> Row | None:
        """Read the final recorded fragment for completion receipts."""
        return self._db.execute("SELECT * FROM experience_parts WHERE upload_id=? ORDER BY part_index DESC LIMIT 1", (upload,)).fetchone()

    def artifact_body(self, artifact: str) -> Row | None:
        """Read the material version and its content before indexing it."""
        return self._db.execute("SELECT body,version FROM artifacts WHERE id=?", (artifact,)).fetchone()

    def register(
        self,
        artifact: str,
        version: int,
        chars: int,
        digest: str,
        sections: str,
        admission: str,
    ) -> None:
        """Register the section index and admission record for an exact artifact version."""
        self._db.execute(
            "INSERT INTO experience_documents(artifact_id,version,chars,sha256,sections_json,admission_json) VALUES(?,?,?,?,?,?)",
            (artifact, version, chars, digest, sections, admission),
        )

    def body_range(self, artifact: str, start: int, end: int) -> str:
        """Read a character range of an artifact's body directly.

        Postgres `substring` indexes by Unicode character, not by byte, so
        the section boundaries recorded in `sections_json` (already character
        offsets) can be read straight off the database with no byte-offset
        bookkeeping or incremental decoding, unlike the SQLite BLOB build.
        """
        row = self._db.execute("SELECT substring(body FROM ? FOR ?) FROM artifacts WHERE id=?", (start + 1, end - start, artifact)).fetchone()
        return row[0] if row else ""

    def document(self, artifact: str) -> Row | None:
        """Read the indexed document metadata bound to this artifact."""
        return self._db.execute("SELECT * FROM experience_documents WHERE artifact_id=?", (artifact,)).fetchone()

    def admission(self, artifact: str) -> Row | None:
        """Read the independent admission evidence associated with the document."""
        return self._db.execute("SELECT admission_json FROM experience_documents WHERE artifact_id=?", (artifact,)).fetchone()

    def registered_page(self, artifact: str, version: int) -> Row | None:
        """Join the registered document at the exact version."""
        return self._db.execute(
            "SELECT d.chars,d.sha256,d.sections_json,encode(sha256(convert_to(a.body,'UTF8')), 'hex') AS live_sha256 FROM "
            "experience_documents d JOIN artifacts a ON a.id=d.artifact_id "
            "WHERE a.id=? AND d.version=? AND a.version=d.version",
            (artifact, version),
        ).fetchone()

    def permissions(self, artifact: str) -> Row | None:
        """Read the current material scope and validity without fetching its full content."""
        return self._db.execute("SELECT version,retired,status,valid_from,valid_until,pre_json,preconditions FROM artifacts WHERE id=?", (artifact,)).fetchone()

    def agent_environment(self, agent: str) -> Row | None:
        """Read the environment of the borrowing agent."""
        return self._db.execute("SELECT env FROM agents WHERE id=?", (agent,)).fetchone()

    def local_examples(self, class_key: str) -> list[Row]:
        """Read bounded descriptions of live class neighbors during document admission."""
        return self._db.execute("SELECT title,kind,status FROM artifacts WHERE class_key=? AND retired=0 LIMIT 8", (class_key,)).fetchall()

    def stage_source(self, binding: str, digest: str, body: str, operation: str, timestamp: float) -> None:
        """Preserve the original source for this identified admission operation."""
        self._db.execute(
            "INSERT OR IGNORE INTO addressed_source_staging(binding,source_sha256,body,operation_id,created_at) VALUES(?,?,?,?,?)",
            (binding, digest, body, operation, timestamp),
        )

    def save_source(
        self,
        source: str,
        body: str,
        digest: str,
        class_key: str,
        environment: str,
        author: str,
        task: str,
        admission: str,
        timestamp: float,
    ) -> None:
        """Publish the complete admitted source with its provenance and manifest."""
        self._db.execute(
            "INSERT INTO addressed_experience_sources(id,body,sha256,class_key,env,author_id,task_id,admission_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (source, body, digest, class_key, environment, author, task, admission, timestamp),
        )

    def save_section(
        self,
        artifact: str,
        source: str,
        index: int,
        start: int,
        end: int,
        digest: str,
        metadata: str,
        dependencies: str,
    ) -> None:
        """Bind a material to the exact source range and its required sections."""
        self._db.execute(
            "INSERT INTO "
            "addressed_experience_sections(artifact_id,source_id,part_index,start_offset,end_offset,sha256,metadata_json,dependencies_json)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (artifact, source, index, start, end, digest, metadata, dependencies),
        )

    def set_status(self, status: str, artifact: str) -> None:
        """Set a material's admission state inside its publication transaction."""
        self._db.execute("UPDATE artifacts SET status=? WHERE id=?", (status, artifact))

    def addressed_source(self, source: str) -> Row | None:
        """Read the immutable source needed for full admitted range verification."""
        return self._db.execute("SELECT body,sha256,admission_json,class_key,env,author_id FROM addressed_experience_sources WHERE id=?", (source,)).fetchone()

    def addressed_section(self, artifact: str) -> Row | None:
        """Read the exact source binding for this experience card."""
        return self._db.execute("SELECT * FROM addressed_experience_sections WHERE artifact_id=?", (artifact,)).fetchone()

    def section_artifact(self, artifact: str) -> Row | None:
        """Read the section content, scope, provenance and version for validation."""
        return self._db.execute(
            "SELECT body,beacon_json,pre_json,preconditions,version,author_id,class_key,env FROM artifacts WHERE id=?", (artifact,)
        ).fetchone()

    def section_ids(self, source: str) -> list[Row]:
        """Return the mapping from the complete source's part indexes to artifact IDs."""
        return self._db.execute("SELECT part_index,artifact_id FROM addressed_experience_sections WHERE source_id=?", (source,)).fetchall()
