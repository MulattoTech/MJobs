"""Socket failures cross the public boundary without making TLS retryable."""
import http.client
import socket
import ssl
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import httpx

from services.company_discovery.public_client import (
    PublicCompanyClient,
    PublicFetchError,
)


def public_transport_failure(error, fetch=None, *, load_robots=False):
    """Exercise the real public GET with a synthetic transport failure, without I/O."""
    client = PublicCompanyClient("https://example.test")
    raw = Mock()
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                client, "_resolve", return_value=[(socket.AF_INET, ("8.8.8.8", 443))]))
            stack.enter_context(patch.object(client, "_wait"))
            if not load_robots:
                stack.enter_context(patch.object(client, "_load_robots"))
            stack.enter_context(patch(
                "services.company_discovery.public_client.socket.socket", return_value=raw))
            context = stack.enter_context(patch(
                "services.company_discovery.public_client.ssl.create_default_context"))
            context.return_value.wrap_socket.side_effect = error
            try:
                if fetch is None:
                    client.get("https://example.test/jobs")
                else:
                    fetch(client)
            except PublicFetchError as failure:
                raw.close.assert_called()
                assert not client._sockets
                if load_robots:
                    assert client._robots_loaded and not client._robots_allowed
                    attempts = raw.connect.call_count
                    try:
                        client.get("https://example.test/another-page")
                    except PublicFetchError as blocked:
                        assert blocked.code == failure.code
                    else:
                        raise AssertionError("Unavailable robots must continue blocking page reads")
                    assert raw.connect.call_count == attempts == 1
                return failure
            raise AssertionError("Expected public transport failure")
    finally:
        client.close()


class PublicCompanyRetryClassificationTests(unittest.TestCase):
    def test_known_transient_socket_errors_are_distinct(self):
        for error in (TimeoutError(), ConnectionResetError(), ConnectionRefusedError(),
                      ConnectionAbortedError(), BrokenPipeError()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(public_transport_failure(error).code, "TRANSPORT_TRANSIENT")

    def test_tls_protocol_and_unknown_errors_remain_conservative(self):
        certificate = ssl.SSLCertVerificationError(1, "private certificate diagnostic")
        self.assertIsInstance(certificate, OSError)
        for error in (certificate, ssl.SSLError(1, "private TLS diagnostic"),
                      ssl.SSLEOFError(), OSError("unknown"), PermissionError(),
                      http.client.BadStatusLine("private protocol diagnostic"),
                      http.client.RemoteDisconnected()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(str(public_transport_failure(error)), "NETWORK_FAILED")

    def test_initial_robots_transient_errors_preserve_retry_code_without_page_egress(self):
        for error in (TimeoutError(), ConnectionResetError(), ConnectionRefusedError(),
                      ConnectionAbortedError(), BrokenPipeError()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(public_transport_failure(error, load_robots=True).code,
                                 "TRANSPORT_TRANSIENT")

    def test_initial_robots_security_protocol_and_unknown_errors_stay_terminal(self):
        for error in (ssl.SSLCertVerificationError(1, "timeout reset"),
                      ssl.SSLError(1, "connection reset"), ssl.SSLEOFError(),
                      OSError("connection reset"), PermissionError("timeout"),
                      http.client.BadStatusLine("connection reset"),
                      http.client.RemoteDisconnected()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(public_transport_failure(error, load_robots=True).code,
                                 "ROBOTS_UNAVAILABLE")

    def test_failed_robots_policy_requires_a_new_client_and_fresh_allowed_rules(self):
        self.assertEqual(public_transport_failure(ConnectionResetError(), load_robots=True).code,
                         "TRANSPORT_TRANSIENT")
        client = PublicCompanyClient("https://example.test")
        paths = []
        def request(url, _deadline):
            paths.append(url)
            body = "User-agent: *\nAllow: /jobs\nDisallow: /" if url.endswith("/robots.txt") else "synthetic page"
            return httpx.Response(200, text=body, request=httpx.Request("GET", url))
        try:
            self.assertFalse(client._robots_loaded)
            with patch.object(client, "_request_once", side_effect=request):
                self.assertEqual(client.get("https://example.test/jobs").text, "synthetic page")
                with self.assertRaisesRegex(PublicFetchError, "ROBOTS_DENIED"):
                    client.get("https://example.test/private")
            self.assertEqual(paths, ["https://example.test/robots.txt", "https://example.test/jobs"])
        finally:
            client.close()

    def test_robots_denials_and_nontransient_fetch_failures_never_admit_a_page(self):
        for failure in (PublicFetchError("DNS_PRIVATE"), PublicFetchError("RESPONSE_LENGTH_INVALID"),
                        PublicFetchError("CONTENT_ENCODING_UNSUPPORTED"), PublicFetchError("NETWORK_FAILED")):
            with self.subTest(code=failure.code):
                client = PublicCompanyClient("https://example.test")
                try:
                    with patch.object(client, "_request_once", side_effect=failure) as request:
                        for _ in range(2):
                            with self.assertRaisesRegex(PublicFetchError, "ROBOTS_UNAVAILABLE"):
                                client.get("https://example.test/jobs")
                        self.assertEqual(request.call_count, 1)
                        self.assertEqual(request.call_args.args[0], "https://example.test/robots.txt")
                finally:
                    client.close()
        for status in (401, 403, 429, 500):
            with self.subTest(status=status):
                client = PublicCompanyClient("https://example.test")
                try:
                    denied = httpx.Response(status, request=httpx.Request("GET", "https://example.test/robots.txt"))
                    with patch.object(client, "_request_once", return_value=denied) as request:
                        for _ in range(2):
                            with self.assertRaisesRegex(PublicFetchError, "ROBOTS_DENIED"):
                                client.get("https://example.test/jobs")
                        self.assertEqual(request.call_count, 1)
                finally:
                    client.close()
