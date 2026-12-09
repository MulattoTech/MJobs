"""Explicit accumulated Slack response cap and conservative acknowledgement policy."""
import pytest

from tests.unit.test_slack_notification_provider import (
    RecordingTransport, ReplyStream, assert_private, sender,
)
from tests.unit.test_slack_provider import event


@pytest.mark.parametrize(("chunks", "expected_status", "expected_code"), [
    ([b"ok"], "DELIVERED", "NOTIFICATION_SERVER_ACKNOWLEDGED"),
    ([b"o", b"k"], "DELIVERED", "NOTIFICATION_SERVER_ACKNOWLEDGED"),
    ([b"x" * 4096], "UNKNOWN", "NOTIFICATION_ACK_INVALID"),
    ([b"x" * 2048, b"x" * 2048], "UNKNOWN", "NOTIFICATION_ACK_INVALID"),
    ([b"x" * 4097], "UNKNOWN", "NOTIFICATION_ACK_TOO_LARGE"),
    ([b"x" * 4096, b"x"], "UNKNOWN", "NOTIFICATION_ACK_TOO_LARGE"),
    ([b"x" * 1024, b"x" * 3073], "UNKNOWN", "NOTIFICATION_ACK_TOO_LARGE"),
    ([b"x" * 8192, b"x"], "UNKNOWN", "NOTIFICATION_ACK_TOO_LARGE"),
], ids=["ack", "split-ack", "limit", "split-limit", "over-limit",
        "split-over-limit", "uneven-over-limit", "previous-oversized-control"])
def test_accumulated_response_cap_preserves_exact_ack_and_cleanup(
        tmp_path, caplog, chunks, expected_status, expected_code):
    class ChunkedReply(ReplyStream):
        def __iter__(self):
            yield from chunks

    stream = ChunkedReply()
    transport = RecordingTransport(stream)
    result = sender(tmp_path, transport).send(event())
    assert (result.status, result.code) == (expected_status, expected_code)
    assert len(transport.requests) == 1
    assert stream.closed == transport.closed == 1
    assert_private(result, caplog)
    assert "x" * 32 not in repr(result) + caplog.text
