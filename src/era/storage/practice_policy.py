"""Verification semantics shared by practice queries and historical consumers."""

VERSION = "era-practice-verified-both-v2"


def scored_sql(alias: str = "p") -> str:
    """Old independently verified positives survive; old negative claims do not.

    A negative needs a new-policy independent verification receipt, so changing
    a status string alone cannot retrospectively manufacture a penalty.
    """
    if alias not in ("p", "application_reports"):
        raise ValueError("unsupported_policy_sql_alias")
    return (
        f"{alias}.verification='verified' AND ({alias}.result='success' OR "
        f"({alias}.result='failure' AND EXISTS (SELECT 1 FROM application_verifications v "
        f"WHERE v.report_id={alias}.id AND v.policy_version='{VERSION}' AND v.verdict='verified')))"
    )
