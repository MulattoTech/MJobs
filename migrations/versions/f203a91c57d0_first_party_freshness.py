"""Capture first-party provenance for freshness observations."""
from alembic import op
import sqlalchemy as sa


revision = "f203a91c57d0"
down_revision = "20261104rv01"
branch_labels = None
depends_on = None


def upgrade():
    # Existing candidates predate capture-time authority and stay unknown.
    op.add_column(
        "posting_value_candidates",
        sa.Column("first_party_observed", sa.Boolean(), nullable=True),
    )
    # Freshness is recomputed per canonical job after every source resolution.
    op.create_index("ix_job_postings_job_id", "job_postings", ["job_id"])


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text(
            "SELECT 1 FROM posting_value_candidates "
            "WHERE first_party_observed IS NOT NULL LIMIT 1")).first():
        raise RuntimeError(
            "Refusing to discard captured first-party observation provenance; "
            "restore a verified backup for intentional rollback"
        )
    op.drop_index("ix_job_postings_job_id", table_name="job_postings")
    with op.batch_alter_table("posting_value_candidates") as batch:
        batch.drop_column("first_party_observed")
