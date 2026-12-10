"""Persist isolated, immutable captured match batches for saved searches.

Revision ID: 20261210ss01
Revises: 20261117lv01
c4f08e16a2d9 is an ancestor of the current 20261117lv01 head.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261210ss01"
down_revision = "20261117lv01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "selected_search_match_snapshots",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("profile_id", sa.String(128), sa.ForeignKey("career_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("search_profile_id", sa.String(128), nullable=False),
        sa.Column("profile_version", sa.String(64), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False),
        sa.Column("context_sha256", sa.String(64), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("evaluated_at", sa.String(64), nullable=False),
        sa.Column("batch_sha256", sa.String(64), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(64), nullable=False),
        sa.UniqueConstraint("profile_id", "request_id", name="uq_search_match_request"),
        sa.UniqueConstraint("profile_id", "search_profile_id", "sequence", name="uq_search_match_sequence"),
        sa.CheckConstraint("sequence >= 1", name="ck_search_match_sequence"),
        sa.CheckConstraint("result_count >= 0 AND result_count <= 10000", name="ck_search_match_result_count"),
    )
    op.create_table(
        "selected_search_match_results",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), sa.ForeignKey("selected_search_match_snapshots.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", sa.String(128), nullable=False),
        sa.Column("job_input_sha256", sa.String(64), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("missing", sa.JSON(), nullable=False),
        sa.Column("components", sa.JSON(), nullable=False),
        sa.UniqueConstraint("snapshot_id", "job_id", name="uq_search_match_job"),
        sa.CheckConstraint("score >= 0 AND score <= 100", name="ck_search_match_score"),
    )
    op.create_index("ix_search_match_snapshot_score", "selected_search_match_results",
                    ["snapshot_id", "score", "job_id"])


def downgrade():
    connection = op.get_bind()
    for table in ("selected_search_match_results", "selected_search_match_snapshots"):
        if connection.execute(sa.text("SELECT 1 FROM " + table + " LIMIT 1")).first():
            raise RuntimeError("Refusing to discard saved-search match history")
    op.drop_index("ix_search_match_snapshot_score", table_name="selected_search_match_results")
    op.drop_table("selected_search_match_results")
    op.drop_table("selected_search_match_snapshots")
