"""Bounded Slack incoming-webhook delivery of generic activity summaries."""
from __future__ import annotations

import re
import time

import httpx

from services.discovery.sources.http_transport import SourceTransport
from services.notifications.configuration import read_token
from services.notifications.contract import DeliveryResult, NotificationError, ProviderCapabilities
from services.notifications.providers.private_http import private_webhook_http


class _DeadlineExpired(RuntimeError):
    pass


class _Deadline:
    def __init__(self, seconds):
        self.ends = time.monotonic() + seconds

    def __call__(self):
        if time.monotonic() >= self.ends:
            raise _DeadlineExpired()


class SlackProvider:
    def __init__(self, config, *, transport=None, environ=None):
        if not config.enabled or config.provider != "slack":
            raise NotificationError("NOTIFICATION_PROVIDER_DISABLED")
        self.config = config
        self.transport = transport
        self.environ = environ

    @staticmethod
    def capabilities():
        return ProviderCapabilities(
            provider="slack", execution_surface="server",
            events=("operation_completed", "operation_failed", "operation_cancelled",
                    "operation_review_required"),
            authentication=("operator_managed_incoming_webhook_token_env_or_file",),
            guarantees=("generic_text_only", "bounded_request", "no_redirects",
                        "server_acknowledgement_validation", "mentions_disabled"),
            unsupported=("device_delivery_receipt", "exactly_once_delivery", "attachments",
                         "blocks", "thread_routing", "channel_override", "message_readback",
                         "message_edit_or_delete", "email", "direct_application_submission",
                         "historical_event_stream"),
        )

    def send(self, event):
        from services.notifications.events import message_for

        message = message_for(event.operation_kind, event.state)
        if message is None or message != event.message or len(message) > 1900:
            return DeliveryResult("FAILED", "NOTIFICATION_EVENT_INVALID")
        deadline = _Deadline(self.config.request_timeout)
        try:
            secret = read_token(self.config, environ=self.environ)
        except NotificationError:
            return DeliveryResult("REJECTED", "NOTIFICATION_CREDENTIAL_UNAVAILABLE")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,4096}", secret):
            return DeliveryResult("REJECTED", "NOTIFICATION_CREDENTIAL_UNAVAILABLE")

        # Credential lookup consumes the request budget before any client exists.
        # Expiry here proves that no request has been sent.
        try:
            deadline()
        except _DeadlineExpired:
            return DeliveryResult("REJECTED", "NOTIFICATION_NOT_CONNECTED")

        # Incoming webhook secrets are URL path credentials. Construct only the
        # standard Slack host/path; never accept a caller-controlled destination.
        url = (f"https://hooks.slack.com/services/{self.config.slack_team_id}/"
               f"{self.config.slack_service_id}/{secret}")
        headers = {
            "Accept": "text/plain",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            "User-Agent": "MJobs-Notifications/1.0",
        }
        with private_webhook_http():
            response_started = False
            confirmed_rejection = None
            try:
                transport = self.transport if self.transport is not None else SourceTransport(deadline)
                with httpx.Client(
                    transport=transport, timeout=self.config.request_timeout,
                    follow_redirects=False, trust_env=False, headers=headers,
                ) as client:
                    deadline()
                    with client.stream("POST", url, json={"text": message, "mrkdwn": False}) as response:
                        response_started = True
                        if response.status_code == 429:
                            values = response.headers.get_list("retry-after")
                            if (len(values) != 1 or not re.fullmatch(r"[0-9]{1,128}", values[0])
                                    or int(values[0]) > 31_536_000):
                                confirmed_rejection = DeliveryResult("REJECTED", "NOTIFICATION_RATE_LIMIT_UNSUPPORTED")
                            else:
                                confirmed_rejection = DeliveryResult("REJECTED", "NOTIFICATION_RATE_LIMITED",
                                                             retry_after=max(1, int(values[0])))
                            return confirmed_rejection
                        if response.status_code == 401:
                            confirmed_rejection = DeliveryResult("REJECTED", "NOTIFICATION_AUTH_REJECTED")
                            return confirmed_rejection
                        if response.status_code in (400, 403, 404):
                            confirmed_rejection = DeliveryResult("REJECTED", "NOTIFICATION_DESTINATION_REJECTED")
                            return confirmed_rejection
                        if response.status_code != 200:
                            return DeliveryResult("UNKNOWN", "NOTIFICATION_ACK_UNCONFIRMED")
                        if response.headers.get("content-encoding", "").strip().lower() not in ("", "identity"):
                            return DeliveryResult("UNKNOWN", "NOTIFICATION_ACK_ENCODING_UNSUPPORTED")
                        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        if content_type != "text/plain":
                            return DeliveryResult("UNKNOWN", "NOTIFICATION_ACK_INVALID")
                        body = bytearray()
                        for chunk in response.iter_bytes(chunk_size=4096):
                            deadline()
                            body.extend(chunk)
                            if len(body) > 4096:
                                return DeliveryResult("UNKNOWN", "NOTIFICATION_ACK_TOO_LARGE")
                        deadline()
                        acknowledgement = bytes(body)
                        if acknowledgement == b"ok":
                            return DeliveryResult("DELIVERED", "NOTIFICATION_SERVER_ACKNOWLEDGED")
                        return DeliveryResult("UNKNOWN", "NOTIFICATION_ACK_INVALID")
            except Exception as exc:
                if confirmed_rejection is not None:
                    # Cleanup cannot erase an observed rejection and release
                    # the destination pause or cooldown for a later event.
                    return confirmed_rejection
                # Only the owned default transport's connect-phase exception
                # establishes that request bytes were not sent. Response body
                # failures and arbitrary injected transports cannot prove this.
                if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                    if self.transport is None and not response_started:
                        return DeliveryResult("REJECTED", "NOTIFICATION_NOT_CONNECTED")
                elif isinstance(exc, (_DeadlineExpired, httpx.TimeoutException)):
                    return DeliveryResult("UNKNOWN", "NOTIFICATION_DELIVERY_TIMEOUT")
                return DeliveryResult("UNKNOWN", "NOTIFICATION_TRANSPORT_UNCERTAIN")
