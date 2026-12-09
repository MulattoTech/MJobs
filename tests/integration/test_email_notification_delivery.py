"""Real owned TLS sink and isolated durable email journal restart semantics."""
import json
import pytest
from sqlalchemy import update
from packages.persistence import models as m
from packages.persistence.store import Store
from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError
from services.notifications.journal import DeliveryJournal
from services.notifications.providers.email import EmailProvider
from services.notifications.runner import run_once
from tests.integration.test_notification_delivery import Clock, add_operation, make_store, stamp
from tests.integration.test_email_notification_live import SMTPPeer, factory_for, PASSWORD
from tests.unit.test_ai_tls_handshake import tls_contexts
from tests.unit.test_email_provider import config_data


@pytest.mark.parametrize("ack", ["ok", "lost"])
def test_actual_tls_delivery_restart_preserves_ack_state_without_replay(tmp_path, ack):
    clock = Clock(); store = make_store(tmp_path)
    try:
        config = parse_config(config_data(tmp_path, request_timeout=2))
        journal = DeliveryJournal(config, clock=clock)
        add_operation(store, clock, "owned", params={"private": "PRIVATE_METADATA"})
        add_operation(store, clock, "foreign", entity="other")
        with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server,
                auth=("mjobs-app", PASSWORD), ack=ack) as sink:
            provider = EmailProvider(config, smtp_factory=factory_for(sink, trusted),
                                     environ={"SMTP_SYNTHETIC_PASSWORD": PASSWORD})
            assert run_once(store, config, journal, provider)["attempted"] == 1
            row = journal.status()["deliveries"][0]
            assert row["status"] == ("DELIVERED" if ack == "ok" else "UNKNOWN")
            assert len(sink.messages) == 1
            clock.advance(120)
            with store.engine.begin() as db:
                db.execute(update(m.operations).where(m.operations.c.id == "owned").values(
                    updated_at=stamp(clock), error="PRIVATE_CHANGED"))
            url = store.url; store.engine.dispose(); store = Store(url)
            reopened = DeliveryJournal(config, clock=clock)
            assert run_once(store, config, reopened, provider)["attempted"] == 0
            with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
                reopened.retry(row["event_key"])
            assert len(sink.messages) == 1 and sink.connections == 1
            assert "PRIVATE" not in json.dumps(reopened.status()) + sink.messages[0].decode("ascii")
    finally:
        store.engine.dispose()


def test_distinct_recipient_binding_refuses_existing_email_journal(tmp_path):
    config = parse_config(config_data(tmp_path)); DeliveryJournal(config)
    changed = parse_config(config_data(tmp_path, smtp_recipient="other@example.test"))
    assert changed.binding != config.binding
    with pytest.raises(NotificationError, match="NOTIFICATION_STATE_BINDING_MISMATCH"):
        DeliveryJournal(changed)


def test_credential_rejection_needs_explicit_retry_before_owned_tls_delivery(tmp_path):
    clock = Clock(); store = make_store(tmp_path)
    try:
        config = parse_config(config_data(tmp_path, request_timeout=2))
        journal = DeliveryJournal(config, clock=clock); add_operation(store, clock)
        with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server,
                auth=("mjobs-app", PASSWORD)) as sink:
            provider = EmailProvider(config, smtp_factory=factory_for(sink, trusted), environ={})
            assert run_once(store, config, journal, provider)["outcome"] == "NOTIFICATION_CREDENTIAL_UNAVAILABLE"
            row = journal.status()["deliveries"][0]
            assert row["status"] == "REJECTED" and sink.connections == 0
            provider.environ = {"SMTP_SYNTHETIC_PASSWORD": PASSWORD}
            clock.advance()
            assert run_once(store, config, journal, provider)["attempted"] == 0
            journal.retry(row["event_key"])
            assert run_once(store, config, journal, provider)["outcome"] == "NOTIFICATION_SMTP_ACCEPTED"
            assert len(sink.messages) == sink.connections == 1
    finally:
        store.engine.dispose()
