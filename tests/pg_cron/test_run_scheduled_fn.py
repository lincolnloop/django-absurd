import datetime as dt

import pytest
from django.db import connection

from django_absurd.pg_cron.models import ScheduledTask
from django_absurd.test import AbsurdTestRuntime
from tests import tasks
from tests.models import Payload

pytestmark = pytest.mark.django_db(transaction=True)

# Pins the spawned task's enqueue_at.
FROZEN = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC)


def test_capped_task_returns_sum() -> None:
    assert tasks.capped.func(3, 4) == 7


def test_on_reports_task_returns_string() -> None:
    assert tasks.on_reports.func() == "on_reports"


def fire_wrapper(source: str, name: str) -> None:
    with connection.cursor() as cur:
        cur.execute(
            "select public.django_absurd_run_scheduled(%s, %s)",
            [source, name],
        )


def test_fires_task_from_row(dj_absurd: AbsurdTestRuntime) -> None:
    ScheduledTask.objects.create(
        source="s",
        name="p",
        task="tests.tasks.create_payload",
        queue="default",
        args=["tick"],
        kwargs={},
        cron="* * * * *",
    )
    fire_wrapper("s", "p")
    dj_absurd.drain()
    assert list(Payload.objects.values_list("data", flat=True)) == ["tick"]


def test_missing_row_is_noop() -> None:
    fire_wrapper("s", "nope")  # no exception


def test_disabled_row_is_noop(dj_absurd: AbsurdTestRuntime) -> None:
    ScheduledTask.objects.create(
        source="s",
        name="off",
        task="tests.tasks.create_payload",
        queue="default",
        args=["x"],
        kwargs={},
        cron="* * * * *",
        enabled=False,
    )
    fire_wrapper("s", "off")
    dj_absurd.drain()
    assert list(Payload.objects.values_list("data", flat=True)) == []


def test_wrapper_rebuilds_retry_strategy_from_columns(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    ScheduledTask.objects.create(
        source="s",
        name="retry_opts",
        task="tests.tasks.capped",
        queue="default",
        args=[1, 2],
        kwargs={},
        retry_kind="fixed",
        retry_base_seconds=1.5,
        cron="* * * * *",
    )
    with dj_absurd.freeze_time(FROZEN):
        fire_wrapper("s", "retry_opts")
    with connection.cursor() as cur:
        cur.execute(
            "select task_name, params, headers, retry_strategy, max_attempts,"
            " cancellation, enqueue_at, state, attempts, idempotency_key"
            " from absurd.tasks_view where queue = %s",
            ["default"],
        )
        assert cur.fetchall() == [
            (
                "tests.tasks.capped",
                '{"args": [1, 2], "kwargs": {}}',
                None,
                '{"kind": "fixed", "base_seconds": 1.5}',
                5,
                None,
                FROZEN,
                "pending",
                1,
                None,
            )
        ]


def test_wrapper_rebuilds_cancellation_from_columns(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    ScheduledTask.objects.create(
        source="s",
        name="cancel_opts",
        task="tests.tasks.capped",
        queue="default",
        args=[1, 2],
        kwargs={},
        cancellation_max_duration=30,
        cron="* * * * *",
    )
    with dj_absurd.freeze_time(FROZEN):
        fire_wrapper("s", "cancel_opts")
    with connection.cursor() as cur:
        cur.execute(
            "select task_name, params, headers, retry_strategy, max_attempts,"
            " cancellation, enqueue_at, state, attempts, idempotency_key"
            " from absurd.tasks_view where queue = %s",
            ["default"],
        )
        assert cur.fetchall() == [
            (
                "tests.tasks.capped",
                '{"args": [1, 2], "kwargs": {}}',
                None,
                None,
                5,
                '{"max_duration": 30}',
                FROZEN,
                "pending",
                1,
                None,
            )
        ]


def test_wrapper_reassembles_options_from_columns(dj_absurd: AbsurdTestRuntime) -> None:
    """Wrapper fn builds params/options jsonb from named columns server-side.

    max_attempts isn't observable via worker side effects so we inspect the
    spawned task row directly via the absurd.tasks_view (params is a jsonb blob).
    """
    ScheduledTask.objects.create(
        source="s",
        name="opts",
        task="tests.tasks.capped",
        queue="default",
        args=[1, 2],
        kwargs={},
        max_attempts=5,
        cron="* * * * *",
    )
    with dj_absurd.freeze_time(FROZEN):
        fire_wrapper("s", "opts")
    with connection.cursor() as cur:
        cur.execute(
            "select task_name, params, headers, retry_strategy, max_attempts,"
            " cancellation, enqueue_at, state, attempts, idempotency_key"
            " from absurd.tasks_view where queue = %s",
            ["default"],
        )
        assert cur.fetchall() == [
            (
                "tests.tasks.capped",
                '{"args": [1, 2], "kwargs": {}}',
                None,
                None,
                5,
                None,
                FROZEN,
                "pending",
                1,
                None,
            )
        ]
