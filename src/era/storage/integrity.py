"""Orphaned-reference checks between core tables."""

from .pg import PgConnection


def orphaned_references(c: PgConnection) -> dict[str, int]:
    """Count dangling references per relation, omitting relations without any."""
    checks = {
        "borrows→agents": "SELECT COUNT(*) FROM borrows b LEFT JOIN agents a ON b.agent_id=a.id WHERE a.id IS NULL",
        "borrows→tasks": "SELECT COUNT(*) FROM borrows b LEFT JOIN tasks t ON b.task_id=t.id WHERE b.task_id IS NOT NULL AND t.id IS NULL",
        "applications→artifacts": "SELECT COUNT(*) FROM applications p LEFT JOIN artifacts a ON p.artifact_id=a.id WHERE a.id IS NULL",
        "applications→borrows": "SELECT COUNT(*) FROM applications p LEFT JOIN borrows b ON p.borrow_id=b.id WHERE b.id IS NULL",
        "links→artifacts": "SELECT COUNT(*) FROM links l LEFT JOIN artifacts "
        "s ON l.src=s.id LEFT JOIN artifacts d ON "
        "l.dst=d.id WHERE s.id IS NULL OR d.id IS NULL",
        "tasks→agents": "SELECT COUNT(*) FROM tasks t LEFT JOIN agents a ON t.agent_id=a.id WHERE t.agent_id IS NOT NULL AND a.id IS NULL",
        "artifacts→subnets": "SELECT COUNT(*) FROM artifacts x LEFT JOIN subnets s ON x.subnet_id=s.id WHERE x.subnet_id IS NOT NULL AND s.id IS NULL",
        "versions→artifacts": "SELECT COUNT(*) FROM artifacts x LEFT JOIN artifacts p ON x.supersedes=p.id WHERE x.supersedes IS NOT NULL AND p.id IS NULL",
    }
    out: dict[str, int] = {}
    for name, q in checks.items():
        n = c.execute(q).required_row()[0]
        if n:
            out[name] = n
    return out
