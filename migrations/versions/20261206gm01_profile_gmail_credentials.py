"""Store profile-scoped encrypted Gmail readonly refresh credentials."""
from alembic import op
import sqlalchemy as sa


revision = "20261206gm01"
down_revision = "20261104rv01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "profile_gmail_credentials",
        sa.Column("id", sa.String(length=128), primary_key=True),
        sa.Column("profile_id", sa.String(length=128),
                  sa.ForeignKey("career_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("encrypted_refresh_token", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.String(length=64), nullable=False),
        sa.UniqueConstraint("profile_id", name="uq_profile_gmail_credentials_profile"),
    )
    op.create_index(
        "ix_profile_gmail_credentials_profile", "profile_gmail_credentials", ["profile_id"],
    )


def downgrade():
    if op.get_bind().execute(
        sa.text("SELECT COUNT(*) FROM profile_gmail_credentials")
    ).scalar_one():
        raise RuntimeError("Refusing to discard Gmail mailbox credentials; disconnect them first")
    op.drop_index("ix_profile_gmail_credentials_profile", table_name="profile_gmail_credentials")
    op.drop_table("profile_gmail_credentials")
