"""Exact historical response identity and connect-phase classification."""
import httpcore
import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult
from services.notifications.providers.discord import _matching_ack
from services.notifications.providers.email import EmailProvider
from tests.unit.test_discord_provider import acknowledgement
from tests.unit.test_email_provider import config_data, event


@pytest.mark.parametrize("message_id", ["1", "42", "18446744073709551615"])
def test_message_ack_identity_accepts_canonical_positive_uint64(message_id):
    ack = acknowledgement()
    ack["id"] = message_id
    assert _matching_ack(ack, ack["webhook_id"], ack["content"])


@pytest.mark.parametrize("error", [httpcore.ConnectError, httpcore.ConnectTimeout])
def test_owned_backend_failure_before_submission_is_a_known_rejection(tmp_path, error):
    def factory(*_args, **_kwargs):
        raise error("synthetic private connect detail")
    sender = EmailProvider(parse_config(config_data(tmp_path)), smtp_factory=factory,
        environ={"SMTP_SYNTHETIC_PASSWORD": "synthetic-password-42"})
    assert sender.send(event()) == DeliveryResult("REJECTED", "NOTIFICATION_NOT_CONNECTED")
