"""Join independent freshness provenance and resume outcome migrations."""

revision = "20261207dr01"
down_revision = ("20261106ro01", "f203a91c57d0")
branch_labels = None
depends_on = None


def upgrade():
    # Parent migrations retain their data checks and own disjoint schema changes.
    pass


def downgrade():
    # Parent downgrades continue to refuse discarding recorded provenance/history.
    pass
