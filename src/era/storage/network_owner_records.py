"""Statements for network owner operations."""

from .pg import Row
from .records import Records


class NetworkAdmissionRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def publication_untouched(self, operation_id: str, task_id: str, borrow_id: str) -> bool:
        """Check all relevant artifacts, report attempts and practice records in one snapshot."""
        row = self._db.execute(
            """SELECT EXISTS(SELECT 1 FROM operations WHERE id=? OR logical_key=?)
            OR EXISTS(SELECT 1 FROM llm_attempts WHERE operation_id=?)
            OR EXISTS(SELECT 1 FROM application_reports WHERE borrow_id=?)
            OR EXISTS(SELECT 1 FROM artifacts WHERE source_task_id=?)
            OR EXISTS(SELECT 1 FROM applications WHERE borrow_id=?)
            OR EXISTS(SELECT 1 FROM predispatch_report_holds WHERE operation_id=? OR logical_key=?)""",
            (operation_id, "report:" + task_id, operation_id, borrow_id, task_id, borrow_id, operation_id, "report:" + task_id),
        ).fetchone()
        return bool(row and not row[0])

    def active_lease(self, borrow_id: str) -> Row | None:
        """Return the matching row for active lease, or None when absent."""
        return self._db.execute(
            "SELECT b.expires_at,b.closed_at,b.agent_id,a.env FROM borrows b JOIN agents a ON "
            "a.id=b.agent_id JOIN tasks t ON t.id=b.task_id AND t.agent_id=a.id WHERE b.id=? AND "
            "t.status!='закрыта' AND a.status IN ('активен','служебный','вытеснен')",
            (borrow_id,),
        ).fetchone()
