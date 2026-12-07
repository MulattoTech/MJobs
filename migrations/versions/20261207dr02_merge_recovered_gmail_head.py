"""Join recovered Gmail credentials with the accepted feature migrations."""

revision = "20261207dr02"
down_revision = ("20261207dr01", "20261206gm01")
branch_labels = None
depends_on = None


def upgrade():
    # Each parent owns its schema changes; existing rows remain untouched.
    pass


def downgrade():
    # Original parent downgrades retain their data-loss refusal checks.
    pass
