import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lag_monitor import compute_lag


def test_lag_is_high_watermark_minus_committed():
    assert compute_lag({0: 90, 1: 100}, {0: 100, 1: 100}) == {0: 10, 1: 0}


def test_no_commit_yet_counts_from_zero():
    # -1001 is Kafka's "no offset" marker.
    assert compute_lag({0: -1001}, {0: 25}) == {0: 25}
    assert compute_lag({}, {0: 7}) == {0: 7}


def test_lag_never_negative():
    assert compute_lag({0: 105}, {0: 100}) == {0: 0}


def test_reset_every_n_consecutive_failures():
    from lag_monitor import RESET_AFTER_FAILURES, should_reset

    n = RESET_AFTER_FAILURES
    assert not should_reset(0)
    assert not should_reset(n - 1)
    assert should_reset(n)
    assert not should_reset(n + 1)
    assert should_reset(2 * n)  # keeps retrying with fresh clients if Kafka stays down
