"""Portable checks of test-only root retention; no actual process signals."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from redis.exceptions import ConnectionError
from tests.integration.rq_retained_worker_root import run_retained


class RetainedWorkerRootTests(TestCase):
    def test_original_root_waits_after_production_return_or_fault(self):
        for failure, outcome in ((None, "RETURNED"),
                                 (ConnectionError("synthetic outage"), "REDIS_ERROR"),
                                 (ValueError("unexpected"), "UNEXPECTED_EXIT")):
            with self.subTest(outcome=outcome), TemporaryDirectory() as directory:
                receipt = Path(directory) / "retained-root-exit.txt"
                worker = Mock(side_effect=failure)
                def wait(seconds):
                    self.assertEqual(seconds, 900)
                    self.assertEqual(receipt.read_text(encoding="utf-8"), outcome)
                    self.assertFalse(receipt.with_suffix(".tmp").exists())
                if failure is None:
                    run_retained(worker, receipt, wait=wait)
                else:
                    with self.assertRaises(type(failure)):
                        run_retained(worker, receipt, wait=wait)
                worker.assert_called_once_with()
