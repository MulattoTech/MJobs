"""Keep webhook credential-bearing HTTP logs out of synchronous delivery.

The HTTPX/HTTPCore loggers below are the named loggers used by the supported
transport. Filter before records reach direct, ancestor or queue handlers.
Do not retain secret values, format records, change global levels, or suppress
unrelated threads. Custom transports must not emit secrets outside this scope.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import threading


_HTTP_LOGGERS = (
    "httpx", "httpcore", "httpcore.connection", "httpcore.http11",
    "httpcore.http2", "httpcore.proxy", "httpcore.socks",
)
_PRIVATE_WEBHOOK_HTTP = ContextVar("mjobs_private_webhook_http", default=False)
_INSTALL_LOCK = threading.Lock()


class _PrivateWebhookFilter(logging.Filter):
    def filter(self, record):
        return not _PRIVATE_WEBHOOK_HTTP.get()


_FILTER = _PrivateWebhookFilter()


@contextmanager
def private_webhook_http():
    # One stateless filter per logger, not a per-token filter. The current
    # delivery alone changes context; overlapping deliveries cannot remove
    # each other's protection. Reinstall if an external logger configuration
    # was changed between calls.
    with _INSTALL_LOCK:
        for name in _HTTP_LOGGERS:
            logger = logging.getLogger(name)
            if _FILTER not in logger.filters:
                logger.addFilter(_FILTER)
    token = _PRIVATE_WEBHOOK_HTTP.set(True)
    try:
        yield
    finally:
        _PRIVATE_WEBHOOK_HTTP.reset(token)
