import datetime as dt

import pytest

import analysis
from django_absurd.flush import truncate_queue_tables
from tests.benchmarks import utils

# Where the hand-timed rows below are placed. Arbitrary, and fixed: every metric is a
# difference between two of these columns, so only the offsets matter.
EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

# Completion second, queue wait, execution, and the worker that claimed it. The three
# latency families are deliberately three different distributions, and the completion
# seconds are a fourth, so reading a percentile off the wrong column cannot land on
# the right number by accident.
SATURATION_ROWS = (
    (0, 2.0, 0.1, "bench-0"),
    (1, 0.4, 0.2, "bench-0"),
    (2, 1.2, 0.3, "bench-0"),
    (3, 0.6, 0.4, "bench-0"),
    (4, 1.8, 0.5, "bench-0"),
    (5, 0.2, 0.6, "bench-0"),
    (6, 1.4, 0.7, "bench-0"),
    (7, 0.8, 0.8, "bench-1"),
    (8, 1.6, 0.9, "bench-1"),
    (9, 1.0, 1.0, "bench-1"),
    (10, 2.2, 1.1, "bench-1"),
)
# The one task that was redelivered, which puts a second run row in the table without
# putting a second completion in it.
REDELIVERED_COMPLETION_SECOND = 3
# How far ahead of the first completion a drain's run window opens here, so every row
# above is inside it and the percentiles are the whole hand-timed distribution.
COMPLETION_MARK = dt.timedelta(seconds=1)
# The same window opened part-way through instead: late enough to leave the redelivered
# task behind it and to split the two workers' shares unevenly, so a window that failed
# to apply and one applied to the wrong query read differently from a window that held.
MID_DRAIN_MARK = dt.timedelta(seconds=4)

# Arrival second, queue wait, execution, and the worker that claimed it, offered over
# a hundred-second window. The two rows claimed by `bench-2` arrive outside the
# trimmed middle of it, and the three slowest rows complete outside it — so trimming
# on the wrong column keeps a different set of rows, not a different slice of one.
RATE_ROWS = (
    (5, 8.0, 5.0, "bench-2"),
    (15, 3.0, 10.0, "bench-0"),
    (25, 1.0, 12.0, "bench-0"),
    (35, 5.0, 8.0, "bench-0"),
    (45, 2.0, 11.0, "bench-0"),
    (55, 6.0, 7.0, "bench-0"),
    (65, 4.0, 36.0, "bench-1"),
    (75, 9.0, 28.0, "bench-1"),
    (85, 7.0, 30.0, "bench-1"),
    (95, 10.0, 30.0, "bench-2"),
)
RATE_WINDOW_SECONDS = 100.0


def test_saturation_metrics_are_the_columns_the_rows_were_timed_on() -> None:
    """Every number a drain reports, against rows whose every timestamp was chosen.

    Queue wait is `started_at - enqueue_at`, execution is `completed_at - started_at`
    and end-to-end is the pair of them, so a swapped column reads a different
    distribution; throughput is 0.8 tasks over the p10..p90 COMPLETION span, so a
    dropped trim factor or a span taken off the wrong column reads a different rate.
    """
    insert_saturation_rows()

    assert analysis.analyze_saturation("bench", None, EPOCH - COMPLETION_MARK) == {
        "n_tasks": 11,
        "n_runs": 11,
        # The failed first attempt of the redelivered task, which no state filters out.
        "total_runs": 12,
        "total_tasks": 11,
        "max_attempt": 2,
        "extra_runs": 1,
        "degenerate_window": False,
        # 0.8 * 11 completions over the 1 s..9 s trimmed completion span.
        "throughput_per_s": pytest.approx(1.1),
        "fairness": {"bench-0": 7, "bench-1": 4},
        "fairness_ratio": pytest.approx(4 / 7),
        "queue_wait_p50_s": pytest.approx(1.2),
        "queue_wait_p90_s": pytest.approx(2.0),
        "queue_wait_p99_s": pytest.approx(2.18),
        "execution_p50_s": pytest.approx(0.6),
        "execution_p90_s": pytest.approx(1.0),
        "execution_p99_s": pytest.approx(1.09),
        "end_to_end_p50_s": pytest.approx(2.0),
        "end_to_end_p90_s": pytest.approx(2.5),
        "end_to_end_p99_s": pytest.approx(3.22),
        # Eleven completions is a twentieth of one profile slice, so the drain has no
        # shape to report.
        "profile_slices": None,
        "profile_median_per_s": None,
        "profile_cv": None,
    }


def test_a_drain_reads_its_rates_and_its_totals_over_different_windows() -> None:
    """A fleet is already claiming when a rep's window opens, so runs finish outside it.

    The rates and the percentiles are read over the interval the rep counted commits
    in, or a per-task cost divides one window by another. The totals are read over the
    whole drain, because a redelivery and a task nobody completed are properties of the
    sample the spec asked for: the redelivered task here completes at 3 s, outside the
    window, and its failed run carries no completion time at all — so a totals query
    windowed on completion would report this drain as clean.

    The rows above at their own timestamps; only the mark moves, so the window is the
    one thing separating the two sets of counts.
    """
    insert_saturation_rows()

    assert analysis.analyze_saturation("bench", None, EPOCH + MID_DRAIN_MARK) == {
        # Every row, the failed first attempt of the 3 s task included.
        "n_tasks": 11,
        # The six rows completing after 4 s, claimed two by `bench-0` and four by
        # `bench-1`.
        "n_runs": 6,
        "total_runs": 12,
        "total_tasks": 11,
        "max_attempt": 2,
        "extra_runs": 1,
        "degenerate_window": False,
        # 0.8 * 6 completions over the 5.5 s..9.5 s trimmed completion span.
        "throughput_per_s": pytest.approx(1.2),
        "fairness": {"bench-0": 2, "bench-1": 4},
        "fairness_ratio": pytest.approx(0.5),
        "queue_wait_p50_s": pytest.approx(1.2),
        "queue_wait_p90_s": pytest.approx(1.9),
        "queue_wait_p99_s": pytest.approx(2.17),
        "execution_p50_s": pytest.approx(0.85),
        "execution_p90_s": pytest.approx(1.05),
        "execution_p99_s": pytest.approx(1.095),
        "end_to_end_p50_s": pytest.approx(2.05),
        "end_to_end_p90_s": pytest.approx(2.9),
        "end_to_end_p99_s": pytest.approx(3.26),
        "profile_slices": None,
        "profile_median_per_s": None,
        "profile_cv": None,
    }


def test_idle_slots_count_only_while_work_was_still_waiting() -> None:
    """The batch barrier's signature: a slot free while the backlog still held work.

    Three runs on two slots. A long one spans the window; a short one frees its slot
    after a second; the third is not claimed until second five. So seconds 1-5 have a
    slot standing idle with a task waiting for it — that is the finding — while seconds
    6-10 have the same idle slot and NOTHING left to claim, which is not.
    """
    truncate_queue_tables("bench")
    for started, completed in ((0.0, 10.0), (0.0, 1.0), (5.0, 6.0)):
        utils.insert_hand_timed_task(
            "bench",
            EPOCH,
            EPOCH + dt.timedelta(seconds=started),
            EPOCH + dt.timedelta(seconds=completed),
            "bench-0",
        )

    assert analysis.read_idle_slot_seconds("bench", None, 2) == pytest.approx(4.0)


def test_no_idle_slots_are_charged_when_nothing_ran() -> None:
    """An arm whose queue holds no completed run has no interval to integrate, and
    zero is the honest answer rather than a division by an empty window."""
    truncate_queue_tables("bench")

    assert analysis.read_idle_slot_seconds("bench", None, 4) == pytest.approx(0.0)


def test_idle_slots_are_capped_by_the_work_actually_waiting() -> None:
    """Three free slots with one task waiting is one wanted slot-second a second.

    The two other slots had nothing to take either, so charging them would report
    capacity the backlog never asked for — and would make this figure incomparable
    with the occupancy the retired harness measured, which capped the same way.
    """
    truncate_queue_tables("bench")
    for started, completed in ((0.0, 10.0), (2.0, 3.0)):
        utils.insert_hand_timed_task(
            "bench",
            EPOCH,
            EPOCH + dt.timedelta(seconds=started),
            EPOCH + dt.timedelta(seconds=completed),
            "bench-0",
        )

    assert analysis.read_idle_slot_seconds("bench", None, 3) == pytest.approx(2.0)


def test_no_slot_is_idle_while_every_slot_is_working() -> None:
    """The control the metric would be worthless without: a saturated fleet leaves no
    idle slot-seconds, however long the drain took."""
    truncate_queue_tables("bench")
    for _ in range(2):
        utils.insert_hand_timed_task(
            "bench", EPOCH, EPOCH, EPOCH + dt.timedelta(seconds=2), "bench-0"
        )

    assert analysis.read_idle_slot_seconds("bench", None, 2) == pytest.approx(0.0)


def insert_saturation_rows() -> None:
    """Leave the queue holding `SATURATION_ROWS` at exactly the timestamps it names."""
    truncate_queue_tables("bench")
    for completed_second, queue_wait, execution, claimed_by in SATURATION_ROWS:
        completed_at = EPOCH + dt.timedelta(seconds=completed_second)
        started_at = completed_at - dt.timedelta(seconds=execution)
        utils.insert_hand_timed_task(
            "bench",
            started_at - dt.timedelta(seconds=queue_wait),
            started_at,
            completed_at,
            claimed_by,
            redelivered=completed_second == REDELIVERED_COMPLETION_SECOND,
        )


def test_rate_metrics_trim_the_offer_window_on_when_a_task_arrived() -> None:
    """A rate experiment is defined by arrival, so its middle 80% is 80% of the offer.

    Trimmed on `enqueue_at`, the rows measured are the eight that ARRIVED between 10 s
    and 90 s; trimmed on completion instead it would be the six that FINISHED in that
    span, which is a different sample with different percentiles and a different
    count. The backlog either side of the midpoint is counted over the whole window,
    untrimmed, because it is a level rather than a rate.
    """
    truncate_queue_tables("bench")
    for enqueue_second, queue_wait, execution, claimed_by in RATE_ROWS:
        enqueue_at = EPOCH + dt.timedelta(seconds=enqueue_second)
        started_at = enqueue_at + dt.timedelta(seconds=queue_wait)
        utils.insert_hand_timed_task(
            "bench",
            enqueue_at,
            started_at,
            started_at + dt.timedelta(seconds=execution),
            claimed_by,
        )

    assert analysis.analyze_rate(
        "bench", EPOCH, EPOCH + dt.timedelta(seconds=RATE_WINDOW_SECONDS)
    ) == {
        "n_tasks": 8,
        "n_runs": 8,
        "total_runs": 8,
        "total_tasks": 8,
        "max_attempt": 1,
        "extra_runs": 0,
        "degenerate_window": False,
        # 0.8 * 8 completions over the 35 s..115 s trimmed completion span.
        "throughput_per_s": pytest.approx(0.08),
        "fairness": {"bench-0": 5, "bench-1": 3},
        "fairness_ratio": pytest.approx(3 / 5),
        "queue_wait_p50_s": pytest.approx(4.5),
        "queue_wait_p90_s": pytest.approx(7.6),
        "queue_wait_p99_s": pytest.approx(8.86),
        "execution_p50_s": pytest.approx(11.5),
        "execution_p90_s": pytest.approx(31.8),
        "execution_p99_s": pytest.approx(35.58),
        "end_to_end_p50_s": pytest.approx(13.0),
        "end_to_end_p90_s": pytest.approx(37.9),
        "end_to_end_p99_s": pytest.approx(39.79),
        # Five arrivals against four completions at the midpoint, ten against six at
        # the end.
        "backlog_mid": 1,
        "backlog_end": 4,
        "offered_after_midpoint": 5,
        "backlog_grew": False,
    }
