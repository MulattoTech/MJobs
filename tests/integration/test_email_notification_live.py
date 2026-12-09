"""Recover owned implicit-TLS SMTP wire coverage with current fixed port policy.

The injected factory maps only smtp.example.test:465 to a private local TLS peer.
Certificates are short-lived test artifacts; no external account or mail is used.
"""
import base64
from email import policy
from email.parser import BytesParser
import socket
import ssl
import threading
import time
import pytest
from services.notifications.configuration import parse_config
from services.notifications.providers.email import EmailProvider, _DeadlineSMTP_SSL
from tests.unit.test_ai_tls_handshake import tls_contexts
from tests.unit.test_email_provider import config_data, event

PRIVATE = "SYNTHETIC_SMTP_ACK_PRIVATE"
PASSWORD = "synthetic-password-only"

class SMTPPeer:
    """One serial owned local sink with bounded command/body reads."""

    def __init__(self, *, tls_context=None, auth=None, ack="ok", quit_failure=False):
        self.tls_context = tls_context
        self.auth = auth
        self.ack = ack
        self.quit_failure = quit_failure
        self.commands = []
        self.messages = []
        self.envelopes = []
        self.errors = []
        self.connections = 0
        self.stop = threading.Event()
        self.body_received = threading.Event()
        self.peer_closed = threading.Event()
        self.tls_established = threading.Event()
        self.active = None
        self.lock = threading.Lock()

    def __enter__(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.listener.settimeout(.05)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, name="mjobs-email-synthetic-sink")
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.stop.set()
        self.listener.close()
        with self.lock:
            connection = self.active
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass
        self.thread.join(3)
        assert not self.thread.is_alive(), "Owned SMTP sink did not stop"

    @staticmethod
    def _line(connection):
        value = bytearray()
        while len(value) <= 8192:
            part = connection.recv(1)
            if not part:
                return bytes(value)
            value.extend(part)
            if value.endswith(b"\n"):
                return bytes(value)
        raise ValueError("Synthetic SMTP line exceeded fixture cap")

    def _serve(self):
        while not self.stop.is_set():
            try:
                connection, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            self.connections += 1
            self.peer_closed.clear()
            connection.settimeout(3)
            with self.lock:
                self.active = connection
            try:
                self._session(connection)
            except (OSError, ValueError) as error:
                # Certificate rejection, deadline and peer close are expected
                # in negative cases; retain the class, never raw peer details.
                self.errors.append(type(error).__name__)
            finally:
                with self.lock:
                    current, self.active = self.active, None
                for owned in (current, connection):
                    if owned is not None:
                        try:
                            owned.close()
                        except OSError:
                            pass
                self.peer_closed.set()

    def _session(self, connection):
        if self.tls_context is None:
            raise ValueError("Owned fixture requires implicit TLS")
        connection = self.tls_context.wrap_socket(connection, server_side=True)
        connection.settimeout(3)
        with self.lock:
            self.active = connection
        self.tls_established.set()
        connection.sendall(b"220 synthetic owned SMTP sink\r\n")
        secure = True
        secure_ehlo = False
        authenticated = self.auth is None
        envelope = []
        while not self.stop.is_set():
            line = self._line(connection)
            if not line:
                return
            verb = line.split(b" ", 1)[0].strip().upper()
            self.commands.append((secure, line))
            if verb == b"EHLO":
                if secure:
                    secure_ehlo = True
                features = [b"250-synthetic"]
                if self.tls_context is not None and not secure:
                    features.append(b"250-STARTTLS")
                features.append(b"250 AUTH PLAIN" if self.auth is not None else b"250 HELP")
                connection.sendall(b"\r\n".join(features) + b"\r\n")
            elif verb == b"STARTTLS" and self.tls_context is not None and not secure:
                connection.sendall(b"220 begin verified TLS\r\n")
                connection = self.tls_context.wrap_socket(connection, server_side=True)
                connection.settimeout(3)
                with self.lock:
                    self.active = connection
                secure = True
                self.tls_established.set()
            elif verb == b"AUTH":
                if not secure or not secure_ehlo:
                    connection.sendall(b"530 secure fresh EHLO required\r\n")
                    continue
                parts = line.strip().split()
                credentials = base64.b64decode(parts[2], validate=True) if len(parts) == 3 else b""
                expected = (b"\x00" + self.auth[0].encode("ascii") + b"\x00"
                            + self.auth[1].encode("ascii")) if self.auth is not None else b""
                authenticated = credentials == expected
                connection.sendall(b"235 authenticated\r\n" if authenticated else b"535 rejected\r\n")
            elif verb == b"MAIL":
                if not authenticated:
                    connection.sendall(b"530 authentication required\r\n")
                    continue
                envelope.append(line)
                connection.sendall(b"250 sender accepted\r\n")
            elif verb == b"RCPT":
                envelope.append(line)
                connection.sendall(b"250 recipient accepted\r\n")
            elif verb == b"DATA":
                connection.sendall(b"354 send data\r\n")
                body = bytearray()
                while len(body) <= 65536:
                    part = self._line(connection)
                    if part == b".\r\n":
                        break
                    if not part:
                        return
                    body.extend(part)
                else:
                    raise ValueError("Synthetic SMTP message exceeded fixture cap")
                self.envelopes.append(tuple(envelope))
                self.messages.append(bytes(body))
                self.body_received.set()
                if self.ack == "lost":
                    return
                if self.ack == "slow":
                    for value in b"250 synthetic slow acknowledgement\r\n":
                        if self.stop.wait(.12):
                            return
                        connection.sendall(bytes([value]))
                else:
                    connection.sendall(b"250 accepted " + PRIVATE.encode("ascii") + b"\r\n")
            elif verb == b"QUIT":
                if self.quit_failure == "malformed":
                    connection.sendall(b"221x malformed synthetic QUIT reply\r\n")
                elif self.quit_failure == "negative":
                    connection.sendall(b"500 synthetic negative QUIT reply\r\n")
                elif not self.quit_failure:
                    try:
                        connection.sendall(b"221 closing\r\n")
                    except OSError:
                        pass
                return
            else:
                connection.sendall(b"500 unsupported fixture command\r\n")


def factory_for(sink, trusted=None, hostname="127.0.0.1"):
    def factory(host, port, *, timeout, context, deadline):
        assert (host, port) == ("smtp.example.test", 465)
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        class OwnedSMTP(_DeadlineSMTP_SSL):
            def _connect_tcp_socket(self, target, owned_port):
                assert target == hostname and owned_port == sink.port
                return super()._connect_tcp_socket("127.0.0.1", owned_port)
        return OwnedSMTP(hostname, sink.port, timeout=timeout,
                         context=trusted or context, deadline=deadline)
    return factory


def provider(tmp_path, sink, trusted=None, hostname="127.0.0.1"):
    return EmailProvider(parse_config(config_data(tmp_path, request_timeout=2)),
        smtp_factory=factory_for(sink, trusted, hostname),
        environ={"SMTP_SYNTHETIC_PASSWORD": PASSWORD})


def test_actual_verified_implicit_tls_fresh_ehlo_auth_and_generic_single_recipient(tmp_path, caplog):
    with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server, auth=("mjobs-app", PASSWORD)) as sink:
        result = provider(tmp_path, sink, trusted).send(event())
        assert (result.status, result.code) == ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
        assert sink.tls_established.is_set() and len(sink.messages) == 1
        assert sink.peer_closed.wait(1)
        verbs = [line.split(b" ", 1)[0].strip().upper() for _, line in sink.commands]
        assert verbs == [b"EHLO", b"AUTH", b"MAIL", b"RCPT", b"DATA", b"QUIT"]
        assert all(secure for secure, _ in sink.commands)
        message = BytesParser(policy=policy.default).parsebytes(sink.messages[0])
        assert message["Subject"] == "MJobs activity"
        assert message.get_content().strip() == event().message
        assert len([line for line in sink.envelopes[0] if line.lower().startswith(b"rcpt to:")]) == 1
        assert "PRIVATE" not in sink.messages[0].decode("ascii")
        assert PASSWORD not in caplog.text and PRIVATE not in caplog.text and sink.errors == []


@pytest.mark.parametrize("mismatch", [False, True], ids=["untrusted-ca", "wrong-hostname"])
def test_actual_tls_verification_rejects_before_credentials_or_data(tmp_path, mismatch):
    with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server, auth=("mjobs-app", PASSWORD)) as sink:
        result = provider(tmp_path, sink, trusted if mismatch else None,
                          "localhost" if mismatch else "127.0.0.1").send(event())
        assert (result.status, result.code) == ("REJECTED", "NOTIFICATION_NOT_CONNECTED")
        assert sink.messages == [] and sink.commands == []
        assert sink.peer_closed.wait(1)


@pytest.mark.parametrize("quit_failure,status,code", [
    (True, "DELIVERED", "NOTIFICATION_SMTP_ACCEPTED"),
    ("negative", "DELIVERED", "NOTIFICATION_SMTP_ACCEPTED"),
    ("malformed", "DELIVERED", "NOTIFICATION_SMTP_ACCEPTED"),
], ids=["disconnect-after-ack", "negative-quit-reply", "malformed-quit-reply"])
def test_final_ack_survives_disconnect_negative_or_malformed_quit(
        tmp_path, quit_failure, status, code):
    # Validated DATA acceptance remains authoritative across later QUIT cleanup.
    with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server,
            auth=("mjobs-app", PASSWORD), quit_failure=quit_failure) as sink:
        result = provider(tmp_path, sink, trusted).send(event())
        assert (result.status, result.code) == (status, code)
        assert len(sink.messages) == 1 and sink.peer_closed.wait(1)


def test_slow_drip_final_reply_cannot_reset_absolute_network_deadline(tmp_path):
    with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server,
            auth=("mjobs-app", PASSWORD), ack="slow") as sink:
        started = time.monotonic()
        result = provider(tmp_path, sink, trusted).send(event())
        assert (result.status, result.code) == ("UNKNOWN", "NOTIFICATION_DELIVERY_TIMEOUT")
        assert len(sink.messages) == 1 and time.monotonic() - started < 3.5
        assert sink.peer_closed.wait(1)
