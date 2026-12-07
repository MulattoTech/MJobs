"""Either independently shipped schema upgrades without losing saved user data."""

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import MetaData, Table, create_engine, inspect, select, text

from packages.persistence import models as m
from packages.persistence.store import Store


@pytest.mark.parametrize("previous_head", ["20261106ro01", "f203a91c57d0", "20261206gm01"])
def test_independent_schema_upgrade_preserves_existing_profile_and_outcome(tmp_path, monkeypatch, previous_head):
    url = f"sqlite:///{(tmp_path / 'upgrade.db').as_posix()}"
    monkeypatch.setenv("MJOBS_DATABASE_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    heads = ScriptDirectory.from_config(config).get_heads()
    assert len(heads) == 1
    command.upgrade(config, previous_head)
    # Seed the old schema directly: today's Store correctly requires today's schema.
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(m.profiles.insert().values(
                id="fixture", name="Preserved profile", email="fixture@example.invalid",
                version="a" * 64))
            before = [dict(row) for row in connection.execute(select(m.profiles)).mappings()]
            if previous_head == "20261106ro01":
                legacy = MetaData()
                bindings = Table("resume_outcome_bindings", legacy, autoload_with=connection)
                events = Table("resume_outcome_events", legacy, autoload_with=connection)
                connection.execute(bindings.insert().values(
                    id="preserved-binding", profile_id="fixture", application_id="historical-app",
                    document_id="historical-document", document_version=1,
                    document_sha256={"pdf": "a" * 64}, variant_id="historical-variant",
                    reported_at="2026-11-01T12:00:00+00:00", request_id="historical-report",
                    created_at="2026-11-01T12:00:00+00:00"))
                connection.execute(events.insert().values(
                    id="preserved-event", binding_id="preserved-binding", kind="INTERVIEW",
                    observed_at="2026-11-02T12:00:00+00:00", request_id="historical-event",
                    created_at="2026-11-02T12:00:00+00:00"))
            if previous_head == "20261206gm01":
                credentials = Table("profile_gmail_credentials", MetaData(), autoload_with=connection)
                connection.execute(credentials.insert().values(
                    id="preserved-mailbox", profile_id="fixture",
                    encrypted_refresh_token=b"historical-encrypted-canary",
                    created_at="2026-11-01T12:00:00+00:00", updated_at="2026-11-01T12:00:00+00:00"))
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    reopened = Store(url)
    try:
        with reopened.engine.connect() as connection:
            assert [dict(row) for row in connection.execute(select(m.profiles)).mappings()] == before
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == heads
            if previous_head == "20261106ro01":
                current = MetaData()
                bindings = Table("resume_outcome_bindings", current, autoload_with=connection)
                events = Table("resume_outcome_events", current, autoload_with=connection)
                assert connection.execute(select(events.c.kind).where(
                    events.c.id == "preserved-event")).scalar_one() == "INTERVIEW"
                assert connection.execute(select(bindings.c.document_sha256).where(
                    bindings.c.id == "preserved-binding")).scalar_one() == {"pdf": "a" * 64}
            if previous_head == "20261206gm01":
                credentials = Table("profile_gmail_credentials", MetaData(), autoload_with=connection)
                assert connection.execute(select(credentials.c.encrypted_refresh_token).where(
                    credentials.c.id == "preserved-mailbox")).scalar_one() == b"historical-encrypted-canary"
        inspector = inspect(reopened.engine)
        assert {"resume_outcome_bindings", "resume_outcome_events", "profile_gmail_credentials"} <= set(inspector.get_table_names())
        assert "first_party_observed" in {column["name"] for column in inspector.get_columns("posting_value_candidates")}
        assert "ix_job_postings_job_id" in {index["name"] for index in inspector.get_indexes("job_postings")}
    finally:
        reopened.engine.dispose()
