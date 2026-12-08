"""Add isolated non-executable Lever pending-intent ledger.

Revision ID: 20261117lv01
Revises: 20261207dr02
"""
from alembic import op
import sqlalchemy as sa

revision = "20261117lv01"
down_revision = "20261207dr02"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "lever_bootstrap_pending_intents",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("request_id", sa.String(128),
                  sa.ForeignKey("company_discovery_requests.id"), nullable=False),
        sa.Column("request_revision", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.String(128),
                  sa.ForeignKey("worker_operations.id"), nullable=False),
        sa.Column("operation_attempt", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.String(128),
                  sa.ForeignKey("career_profiles.id"), nullable=False),
        sa.Column("profile_version", sa.String(64), nullable=False),
        sa.Column("source_id", sa.String(128), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("binding_sha256", sa.String(64), nullable=False),
        sa.Column("intent", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("created_at", sa.String(64), nullable=False),
        sa.UniqueConstraint("request_id", "request_revision",
                            name="uq_lever_pending_request_revision"),
        sa.UniqueConstraint("operation_id", "operation_attempt",
                            name="uq_lever_pending_operation_attempt"),
        sa.CheckConstraint("request_revision >= 1 AND operation_attempt >= 1",
                           name="ck_lever_pending_positive_revision"),
        sa.CheckConstraint("state IN ('PENDING', 'REVOKED')",
                           name="ck_lever_pending_state"),
    )
    op.create_index("ix_lever_pending_request", "lever_bootstrap_pending_intents",
                    ["request_id"])


def downgrade():
    # Never discard durable intent records without an explicit operator review.
    connection = op.get_bind()
    if connection.execute(sa.text(
            "SELECT 1 FROM lever_bootstrap_pending_intents LIMIT 1")).first():
        raise RuntimeError("Refusing to discard Lever pending intent history")
    op.drop_index("ix_lever_pending_request", table_name="lever_bootstrap_pending_intents")
    op.drop_table("lever_bootstrap_pending_intents")
