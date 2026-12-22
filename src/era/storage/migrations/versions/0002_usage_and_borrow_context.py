"""Persist provider-reported totals and content-addressed selection context."""

from alembic import op

from era.storage.panel_integrity import require_consistent_panels

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep unknown historical totals null."""
    schema = op.get_context().version_table_schema or "core"
    op.execute(f'SET LOCAL search_path TO "{schema}"')
    op.execute("LOCK TABLE artifacts, judgments, events, reputation, artifact_relations IN SHARE ROW EXCLUSIVE MODE")
    if not op.get_context().as_sql:
        require_consistent_panels(op.get_bind().exec_driver_sql)
    op.execute("CREATE UNIQUE INDEX era_panel_once ON events(ref) WHERE kind='панель.вердикт'")
    op.execute("CREATE UNIQUE INDEX era_judge_once ON judgments(artifact_id,judge)")
    op.execute("ALTER TABLE llm_attempts ADD COLUMN total_tokens INTEGER NULL, ADD COLUMN usage_invalid INTEGER NOT NULL DEFAULT 0")
    op.execute("CREATE TABLE borrow_contexts (digest TEXT PRIMARY KEY, payload TEXT NOT NULL)")


def downgrade() -> None:
    """Prevent destructive downgrade when total or snapshot data is populated."""
    schema = op.get_context().version_table_schema or "core"
    op.execute(f'SET LOCAL search_path TO "{schema}"')
    if (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS(SELECT 1 FROM borrow_contexts) OR EXISTS(SELECT 1 FROM llm_attempts WHERE total_tokens IS NOT NULL OR usage_invalid <> 0)"
        )
        .scalar()
    ):
        raise RuntimeError("downgrade_would_discard_usage_or_borrow_context")
    op.execute("DROP TABLE borrow_contexts")
    op.execute("DROP INDEX era_panel_once")
    op.execute("DROP INDEX era_judge_once")
    op.execute("ALTER TABLE llm_attempts DROP COLUMN usage_invalid, DROP COLUMN total_tokens")
