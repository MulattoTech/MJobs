"""Cancellation may interrupt only transport resources owned by its request."""
import socket
import time
import unittest
from contextlib import ExitStack

import httpx
from httpcore._backends.sync import SyncStream

from services.ai.providers.transport import (
    _RequestGuard,
    _RequestScopedBackend,
    _RequestScopedStream,
    _shutdown_response_socket,
)


class AITransportOwnershipTests(unittest.TestCase):
    def test_borrowed_response_metadata_remains_usable_after_cancellation(self):
        for traced in (False, True):
            for foreign_scope in (False, True):
                with self.subTest(traced=traced, foreign_scope=foreign_scope):
                    borrowed, peer = socket.socketpair()
                    with borrowed, peer, httpx.Client(trust_env=False) as client:
                        peer.settimeout(1)
                        guard = _RequestGuard(client, time.monotonic() + 3, None)
                        foreign = _RequestGuard(client, time.monotonic() + 3, None)
                        stream = (_RequestScopedStream(borrowed, foreign)
                                  if foreign_scope else SyncStream(borrowed))
                        try:
                            if traced:
                                guard.trace("connection.connect_tcp.complete", {"return_value": stream})
                            guard.bind_response(httpx.Response(200, extensions={"network_stream": stream}))
                            guard.interrupt("AI_PROVIDER_CANCELLED", close_resources=False)
                            guard.interrupt("AI_PROVIDER_TIMEOUT", close_resources=False)
                            self.assertEqual(guard.interruption_code, "AI_PROVIDER_CANCELLED")
                            borrowed.sendall(b"usable")
                            self.assertEqual(peer.recv(6), b"usable")
                        finally:
                            guard.close()
                            foreign.close()

    def test_response_shutdown_helper_does_not_interrupt_borrowed_metadata(self):
        borrowed, peer = socket.socketpair()
        with borrowed, peer, httpx.Client(trust_env=False) as client:
            peer.settimeout(1)
            guard = _RequestGuard(client, time.monotonic() + 3, None)
            response = httpx.Response(200, extensions={"network_stream": SyncStream(borrowed)})
            guard.bind_response(response)
            _shutdown_response_socket(response)
            _shutdown_response_socket(response, guard=guard)
            borrowed.sendall(b"usable")
            self.assertEqual(peer.recv(6), b"usable")

    def test_response_shutdown_helper_interrupts_its_exact_owned_stream(self):
        with ExitStack() as cleanup:
            listener = cleanup.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            listener.settimeout(1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            client = cleanup.enter_context(httpx.Client(trust_env=False))
            guard = _RequestGuard(client, time.monotonic() + 3, None)
            cleanup.callback(guard.close)
            stream = _RequestScopedBackend(guard).connect_tcp("127.0.0.1", listener.getsockname()[1])
            cleanup.callback(stream.close)
            peer = cleanup.enter_context(listener.accept()[0])
            peer.settimeout(1)
            guard.trace("connection.connect_tcp.complete", {"return_value": stream})
            response = httpx.Response(200, extensions={"network_stream": stream})
            guard.bind_response(response)
            _shutdown_response_socket(response, guard=guard)
            self.assertEqual(peer.recv(1), b"")
            self.assertNotEqual(stream.get_extra_info("socket").fileno(), -1)

    def test_foreign_response_and_trace_preserve_owned_connection_interruption(self):
        for foreign_trace in (False, True):
            with self.subTest(foreign_trace=foreign_trace), ExitStack() as cleanup:
                listener = cleanup.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
                listener.settimeout(1)
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                client = cleanup.enter_context(httpx.Client(trust_env=False))
                guard = _RequestGuard(client, time.monotonic() + 3, None)
                cleanup.callback(guard.close)
                stream = _RequestScopedBackend(guard).connect_tcp("127.0.0.1", listener.getsockname()[1])
                cleanup.callback(stream.close)
                owned_peer = cleanup.enter_context(listener.accept()[0])
                owned_peer.settimeout(1)
                guard.trace("connection.connect_tcp.complete", {"return_value": stream})
                borrowed, peer = socket.socketpair()
                cleanup.enter_context(borrowed)
                cleanup.enter_context(peer)
                peer.settimeout(1)
                foreign_stream = SyncStream(borrowed)
                if foreign_trace:
                    guard.trace("connection.connect_tcp.complete", {"return_value": foreign_stream})
                guard.bind_response(httpx.Response(200, extensions={"network_stream": foreign_stream}))
                guard.interrupt("AI_PROVIDER_CANCELLED", close_resources=False)
                borrowed.sendall(b"usable")
                self.assertEqual(peer.recv(6), b"usable")
                self.assertEqual(owned_peer.recv(1), b"", "Owned connection was not interrupted")
                self.assertNotEqual(stream.get_extra_info("socket").fileno(), -1)
