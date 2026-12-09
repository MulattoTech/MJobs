"""Bounded generic email notifications over authenticated implicit TLS only."""
from __future__ import annotations

from email import policy
from email.message import EmailMessage
import errno
import select
import socket
import smtplib
import ssl
import time

from services.notifications.configuration import read_smtp_password
from services.notifications.contract import DeliveryResult, NotificationError, ProviderCapabilities


SMTP_SSL_PORT = 465
_MAX_REPLY_LINE = 512
_MAX_REPLY_LINES = 64
_MAX_REPLY_BYTES = 32768


class _DeadlineExpired(RuntimeError):
    pass


class _Cancelled(RuntimeError):
    pass


class _Deadline:
    def __init__(self, seconds, cancellation_event=None):
        self.ends = time.monotonic() + seconds
        self.cancellation_event = cancellation_event

    def remaining_seconds(self):
        if self.cancellation_event is not None and self.cancellation_event.is_set():
            raise _Cancelled()
        remaining = self.ends - time.monotonic()
        if remaining <= 0:
            raise _DeadlineExpired()
        return remaining


class _DeadlineSMTP_SSL(smtplib.SMTP_SSL):
    """Apply one operation deadline across connect, TLS, and SMTP reply parsing."""

    _CANCELLATION_POLL_SECONDS = .1

    def __init__(self, host, port, *, timeout, context, deadline):
        self._deadline = deadline
        super().__init__(host, port, timeout=timeout, context=context)

    def _connect_tcp_socket(self, host, port):
        """Try resolved addresses under one deadline, with cancellable waits."""
        addresses = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        in_progress = {
            errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY,
            getattr(errno, "EINTR", errno.EINPROGRESS),
            getattr(errno, "WSAEWOULDBLOCK", errno.EWOULDBLOCK),
            getattr(errno, "WSAEINPROGRESS", errno.EINPROGRESS),
            getattr(errno, "WSAEALREADY", errno.EALREADY),
        }
        connected = {0, errno.EISCONN}
        first_error = None

        for family, socktype, proto, _canonname, address in addresses:
            self._deadline.remaining_seconds()
            raw_socket = None
            try:
                raw_socket = socket.socket(family, socktype, proto)
                raw_socket.settimeout(self._deadline.remaining_seconds())
                raw_socket.setblocking(False)
                if self.source_address:
                    raw_socket.bind(self.source_address)

                result = raw_socket.connect_ex(address)
                if result not in connected:
                    if result not in in_progress:
                        raise OSError(result, "SMTP connection attempt failed")
                    self._wait_for_connection(raw_socket)
                self._deadline.remaining_seconds()
                return raw_socket
            except (_Cancelled, _DeadlineExpired):
                if raw_socket is not None:
                    raw_socket.close()
                raise
            except OSError as exc:
                if raw_socket is not None:
                    raw_socket.close()
                if first_error is None:
                    first_error = exc

        if first_error is not None:
            raise first_error
        raise OSError("SMTP hostname resolved to no stream addresses")

    def _wait_for_connection(self, sock):
        while True:
            remaining = self._deadline.remaining_seconds()
            timeout = remaining
            if self._deadline.cancellation_event is not None:
                timeout = min(remaining, self._CANCELLATION_POLL_SECONDS)
            _readable, writable, exceptional = select.select([], [sock], [sock], timeout)
            self._deadline.remaining_seconds()
            if not writable and not exceptional:
                continue
            error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if error:
                raise OSError(error, "SMTP connection attempt failed")
            return

    def _get_socket(self, host, port, timeout):
        raw_socket = self._connect_tcp_socket(host, port)
        tls_socket = None
        try:
            raw_socket.settimeout(self._deadline.remaining_seconds())
            tls_socket = self.context.wrap_socket(
                raw_socket, server_hostname=self._host, do_handshake_on_connect=False,
            )
            self._perform_tls_handshake(tls_socket)
            return tls_socket
        except BaseException:
            (tls_socket or raw_socket).close()
            raise

    def _wait_for_socket(self, sock, *, want_read, want_write):
        remaining = self._deadline.remaining_seconds()
        timeout = min(remaining, self._CANCELLATION_POLL_SECONDS)
        readable, writable, _ = select.select(
            [sock] if want_read else [], [sock] if want_write else [], [], timeout,
        )
        self._deadline.remaining_seconds()
        return bool(readable or writable)

    def _perform_tls_handshake(self, sock):
        sock.setblocking(False)
        while True:
            self._deadline.remaining_seconds()
            try:
                sock.do_handshake()
                sock.settimeout(self._deadline.remaining_seconds())
                return
            except ssl.SSLWantReadError:
                self._wait_for_socket(sock, want_read=True, want_write=False)
            except ssl.SSLWantWriteError:
                self._wait_for_socket(sock, want_read=False, want_write=True)

    def _receive_byte(self):
        while True:
            remaining = self._deadline.remaining_seconds()
            timeout = remaining
            if self._deadline.cancellation_event is not None:
                timeout = min(remaining, self._CANCELLATION_POLL_SECONDS)
            self.sock.settimeout(timeout)
            try:
                return self.sock.recv(1)
            except TimeoutError:
                self._deadline.remaining_seconds()
            except ssl.SSLWantReadError:
                self._wait_for_socket(self.sock, want_read=True, want_write=False)
            except ssl.SSLWantWriteError:
                self._wait_for_socket(self.sock, want_read=False, want_write=True)

    def _read_reply_line(self):
        line = bytearray()
        try:
            while len(line) < _MAX_REPLY_LINE:
                byte = self._receive_byte()
                if not byte:
                    self.close()
                    raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
                line.extend(byte)
                if byte == b"\n":
                    return bytes(line)
        except (_Cancelled, _DeadlineExpired):
            self.close()
            raise
        except OSError as exc:
            self.close()
            raise smtplib.SMTPServerDisconnected(
                "Connection unexpectedly closed: " + str(exc),
            ) from None
        self.close()
        raise smtplib.SMTPResponseException(500, "Line too long.")

    def _invalid_reply(self):
        self.close()
        raise smtplib.SMTPResponseException(500, "Invalid SMTP reply.")

    def send(self, data):
        if self.sock is not None:
            try:
                self.sock.settimeout(self._deadline.remaining_seconds())
            except (_Cancelled, _DeadlineExpired):
                self.close()
                raise
        return super().send(data)

    def getreply(self):
        if self.sock is None:
            raise smtplib.SMTPServerDisconnected("please run connect() first")
        response = []
        expected_code = None
        total = 0
        for _ in range(_MAX_REPLY_LINES):
            line = self._read_reply_line()
            total += len(line)
            if total > _MAX_REPLY_BYTES or not line.endswith(b"\r\n"):
                self._invalid_reply()
            value = line[:-2]
            if (any(char != 9 and not 32 <= char <= 126 for char in value)
                    or len(value) < 3 or not value[:3].isdigit()
                    or not 100 <= int(value[:3]) <= 599):
                self._invalid_reply()
            error_code = int(value[:3])
            separator = value[3:4] if len(value) > 3 else b" "
            if (separator not in (b" ", b"-")
                    or expected_code is not None and expected_code != error_code):
                self._invalid_reply()
            expected_code = error_code
            if self.debuglevel > 0:
                self._print_debug("reply:", repr(line))
            response.append(value[4:])
            if separator == b" ":
                return error_code, b"\n".join(response)
        self._invalid_reply()


def _failure_result(error, *, submitting):
    if isinstance(error, _Cancelled):
        if submitting:
            return DeliveryResult("UNKNOWN", "NOTIFICATION_CANCELLED_UNCERTAIN")
        return DeliveryResult("REJECTED", "NOTIFICATION_CANCELLED")
    if isinstance(error, _DeadlineExpired):
        if submitting:
            return DeliveryResult("UNKNOWN", "NOTIFICATION_DELIVERY_TIMEOUT")
        return DeliveryResult("REJECTED", "NOTIFICATION_NOT_CONNECTED")
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return DeliveryResult("REJECTED", "NOTIFICATION_AUTH_REJECTED")
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return DeliveryResult("REJECTED", "NOTIFICATION_AUTH_UNSUPPORTED")
    if isinstance(error, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused,
                          smtplib.SMTPDataError)):
        return DeliveryResult("REJECTED", "NOTIFICATION_SMTP_REJECTED")
    if (not submitting and isinstance(error, (TimeoutError, smtplib.SMTPServerDisconnected,
                                              ssl.SSLError, OSError, smtplib.SMTPException))):
        return DeliveryResult("REJECTED", "NOTIFICATION_NOT_CONNECTED")
    return DeliveryResult("UNKNOWN", "NOTIFICATION_SMTP_UNCERTAIN")


class EmailProvider:
    def __init__(self, config, *, smtp_factory=None, environ=None, cancellation_event=None):
        if not config.enabled or config.provider != "email":
            raise NotificationError("NOTIFICATION_PROVIDER_DISABLED")
        self.config = config
        self.smtp_factory = _DeadlineSMTP_SSL if smtp_factory is None else smtp_factory
        self.environ = environ
        self.cancellation_event = cancellation_event

    @staticmethod
    def capabilities():
        return ProviderCapabilities(
            provider="email", execution_surface="server",
            events=("operation_completed", "operation_failed", "operation_cancelled",
                    "operation_review_required"),
            authentication=("smtp_ssl_implicit_tls_port_465", "smtp_auth_username_password"),
            guarantees=("verified_tls_hostname", "generic_plain_text", "single_configured_recipient",
                        "bounded_protocol_io", "smtp_server_acceptance_only"),
            unsupported=("plaintext_smtp", "starttls_downgrade", "multiple_recipients", "attachments",
                         "html", "inbox_delivery_receipt", "message_readback", "exactly_once_delivery",
                         "direct_application_submission", "historical_event_stream"),
        )

    def send(self, event):
        from services.notifications.events import message_for

        message = message_for(event.operation_kind, event.state)
        if message is None or message != event.message or len(message.encode("utf-8")) > 512:
            return DeliveryResult("FAILED", "NOTIFICATION_EVENT_INVALID")
        try:
            password = read_smtp_password(self.config, environ=self.environ)
        except NotificationError:
            return DeliveryResult("REJECTED", "NOTIFICATION_CREDENTIAL_UNAVAILABLE")

        outgoing = EmailMessage(policy=policy.SMTP)
        outgoing["From"] = self.config.smtp_sender
        outgoing["To"] = self.config.smtp_recipient
        outgoing["Subject"] = "MJobs activity"
        outgoing.set_content(message)

        deadline = _Deadline(self.config.request_timeout, self.cancellation_event)
        submitting = False
        result = None
        try:
            deadline.remaining_seconds()
            context = ssl.create_default_context()
            with self.smtp_factory(
                self.config.smtp_host, SMTP_SSL_PORT,
                timeout=deadline.remaining_seconds(), context=context, deadline=deadline,
            ) as smtp:
                try:
                    deadline.remaining_seconds()
                    smtp.login(self.config.smtp_username, password)
                    deadline.remaining_seconds()
                    submitting = True
                    refused = smtp.send_message(
                        outgoing, from_addr=self.config.smtp_sender,
                        to_addrs=[self.config.smtp_recipient],
                    )
                    # Cancellation/deadline during submission still makes the
                    # result uncertain, before acceptance is validated here.
                    deadline.remaining_seconds()
                    if not isinstance(refused, dict):
                        result = DeliveryResult("UNKNOWN", "NOTIFICATION_SMTP_ACK_UNCONFIRMED")
                    elif refused:
                        result = DeliveryResult("REJECTED", "NOTIFICATION_RECIPIENT_REJECTED")
                    else:
                        result = DeliveryResult("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
                except Exception as error:
                    # Capture the protocol outcome before __exit__ can replace
                    # or suppress it. Unknown delivery must not become retryable.
                    result = _failure_result(error, submitting=submitting)
        except Exception as error:
            if result is None:
                result = _failure_result(error, submitting=submitting)
            # A validated protocol result survives later connection cleanup.
            # Cleanup neither establishes acceptance nor changes its meaning.
        return (result if result is not None else
                DeliveryResult("UNKNOWN", "NOTIFICATION_SMTP_ACK_UNCONFIRMED"))
