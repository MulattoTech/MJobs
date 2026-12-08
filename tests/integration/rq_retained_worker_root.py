"""Test-only root retention for a worker that may exit during a Redis fault.

Run the real production entry point in the original owned PID. If main exits,
keep that PID alive without running a replacement worker, so the existing
freeze_tree ancestry inventory can still establish a complete owned tree.
Never infer cleanup from the exit of an unsealed root.
"""
from pathlib import Path
import os
import sys
import time

from redis.exceptions import RedisError


def run_retained(main, receipt, *, wait=time.sleep):
    outcome = "UNEXPECTED_EXIT"
    try:
        main()
        outcome = "RETURNED"
    except RedisError:
        # An admitted Redis outage may end RQ's production loop. Retain
        # the actual root; the test must still prove retry and stale fencing.
        outcome = "REDIS_ERROR"
        raise
    finally:
        temporary = receipt.with_suffix(".tmp")
        temporary.write_text(outcome, encoding="utf-8")
        temporary.replace(receipt)
        # No new worker, heartbeat, process creation or registry repair.
        # The test owns this PID and uses the existing verified tree cleanup.
        wait(900)


def main():
    root = Path(os.environ["MJOBS_OUTPUT_DIR"]).resolve(strict=True)
    receipt = Path(sys.argv[1]).resolve()
    if receipt.parent != root or receipt.name != "retained-root-exit.txt" or receipt.exists():
        raise RuntimeError("Retained worker receipt is outside the fresh owned fixture")
    from workers.main import main as worker_main
    run_retained(worker_main, receipt)


if __name__ == "__main__":
    main()
