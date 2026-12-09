"""Current Discord and Slack wire contract with scoped log privacy."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
from logging.handlers import QueueHandler
from queue import Queue
import threading

import httpx
import pytest

from services.notifications.providers import private_http
from tests.unit import test_discord_provider as discord
from tests.unit import test_slack_provider as slack


PRIVATE = "SYNTHETIC_WEBHOOK_LOG_MUST_NOT_ESCAPE"


class Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


@contextmanager
def capture():
    root = logging.getLogger()
    ancestor = Collect()
    direct = Collect()
    queued = Queue()
    queue_handler = QueueHandler(queued)
    loggers = [logging.getLogger(n) for n in private_http._HTTP_LOGGERS]
    before = [(lg, lg.level, lg.disabled, lg.propagate) for lg in loggers]
    root.addHandler(ancestor)
    root.addHandler(queue_handler)
    try:
        for lg in loggers:
            lg.setLevel(logging.DEBUG)
            lg.disabled = False
            lg.propagate = True
            lg.addHandler(direct)
        yield direct, ancestor, queued
    finally:
        for lg, level, disabled, propagate in before:
            lg.removeHandler(direct)
            lg.setLevel(level)
            lg.disabled = disabled
            lg.propagate = propagate
        root.removeHandler(ancestor)
        root.removeHandler(queue_handler)


def payload(records):
    return "\n".join(repr(r.__dict__) for r in records)


def drain(queue):
    records = []
    while not queue.empty():
        records.append(queue.get_nowait())
    return records


def raw_log():
    for name in private_http._HTTP_LOGGERS:
        logging.getLogger(name).debug("private trace %s", PRIVATE,
                                     extra={"private_header": PRIVATE})


@pytest.mark.parametrize("module,ack", [(discord, lambda: httpx.Response(200, json=discord.acknowledgement())),
                                      (slack, lambda: httpx.Response(200, text="ok"))])
@pytest.mark.parametrize("fault", [False, True])
def test_private_scope_drops_raw_records_before_all_handlers(tmp_path, module, ack, fault):
    with capture() as (direct, ancestor, queued):
        # Negative control: the capture sees unprotected raw record extras.
        raw_log()
        for records in (direct.records, ancestor.records, drain(queued)):
            assert PRIVATE in payload(records)
        direct.records.clear()
        ancestor.records.clear()
        def handler(request):
            raw_log()
            if fault:
                raise httpx.ReadTimeout(PRIVATE, request=request)
            return ack()
        result = module.provider(tmp_path, handler).send(module.event())
        assert result.status == ("UNKNOWN" if fault else "DELIVERED")
        assert not private_http._PRIVATE_WEBHOOK_HTTP.get()
        logging.getLogger("httpcore.connection").debug("ordinary-after-delivery")
        for records in (direct.records, ancestor.records, drain(queued)):
            content = payload(records)
            assert PRIVATE not in content
            assert "ordinary-after-delivery" in content


def test_overlapping_webhook_deliveries_leave_other_thread_logs_intact(tmp_path):
    barrier = threading.Barrier(3, timeout=5)
    def send(module, ack):
        def handler(request):
            barrier.wait()
            raw_log()
            barrier.wait()
            return ack()
        return module.provider(tmp_path, handler).send(module.event())
    def unrelated():
        barrier.wait()
        logging.getLogger("httpcore.connection").debug("ordinary-unrelated-request")
        barrier.wait()
    with capture() as (direct, ancestor, queued):
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(send, discord, lambda: httpx.Response(200, json=discord.acknowledgement())),
                       pool.submit(send, slack, lambda: httpx.Response(200, text="ok")),
                       pool.submit(unrelated)]
            results = [f.result(timeout=10) for f in futures]
        assert [r.status for r in results[:2]] == ["DELIVERED", "DELIVERED"]
        for records in (direct.records, ancestor.records, drain(queued)):
            content = payload(records)
            assert PRIVATE not in content
            assert "ordinary-unrelated-request" in content
        for name in private_http._HTTP_LOGGERS:
            assert logging.getLogger(name).filters.count(private_http._FILTER) == 1
