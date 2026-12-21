import datetime as dt

import pytest
from pytest_django import Settings

from django_absurd.backends import get_absurd_backends
from django_absurd.pg_cron.models import ScheduledTask
from django_absurd.pg_cron.reconcile import sync_crons
from django_absurd.test import AbsurdTestRuntime
from tests.pg_cron import utils
from tests.utils import make_tasks_settings

pytestmark = pytest.mark.django_db(transaction=True)

# Pins the rows' created_at/updated_at.
FROZEN = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC)


def test_upsert_and_prune_settings_rows(
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(
        schedule={
            "a": {"task": "tests.tasks.add", "cron": "0 2 * * *"},
            "b": {"task": "tests.tasks.add", "cron": "0 3 * * *"},
        }
    )
    be = get_absurd_backends()["default"]
    sync_crons(be)
    assert list(
        ScheduledTask.objects.order_by("name").values_list("source", "name", "cron")
    ) == [("s", "a", "0 2 * * *"), ("s", "b", "0 3 * * *")]
    settings.TASKS = make_tasks_settings(
        schedule={"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    sync_crons(get_absurd_backends()["default"])
    assert list(
        ScheduledTask.objects.order_by("name").values_list("source", "name", "cron")
    ) == [("s", "a", "0 2 * * *")]


def test_admin_rows_untouched(
    settings: Settings,
) -> None:
    ScheduledTask.objects.create(
        name="a",
        source="a",
        task="tests.tasks.add",
        cron="0 2 * * *",
    )
    settings.TASKS = make_tasks_settings(schedule={})
    sync_crons(get_absurd_backends()["default"])
    assert list(
        ScheduledTask.objects.order_by("name").values_list("source", "name", "cron")
    ) == [("a", "a", "0 2 * * *")]


def test_sync_writes_named_option_columns(
    dj_absurd: AbsurdTestRuntime,
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(
        schedule={
            "nightly": {
                "task": "tests.tasks.capped",  # decorated max_attempts=3
                "cron": "0 2 * * *",
                "args": [1, 2],
                "kwargs": {"k": "v"},
            },
        }
    )
    with dj_absurd.freeze_time(FROZEN):
        sync_crons(get_absurd_backends()["default"])
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "nightly",
            "source": "s",
            "task": "tests.tasks.capped",
            "queue": "default",
            "args": [1, 2],
            "kwargs": {"k": "v"},
            "max_attempts": 3,
            "retry_kind": "",
            "retry_base_seconds": None,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": None,
            "cancellation_max_delay": None,
            "idempotency_key": "",
            "cron": "0 2 * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]


def test_reconcile_splits_cancellation_into_columns(
    dj_absurd: AbsurdTestRuntime,
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(
        schedule={"c": {"task": "tests.tasks.cancellable", "cron": "0 2 * * *"}}
    )
    with dj_absurd.freeze_time(FROZEN):
        sync_crons(get_absurd_backends()["default"])
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "c",
            "source": "s",
            "task": "tests.tasks.cancellable",
            "queue": "default",
            "args": [],
            "kwargs": {},
            "max_attempts": 5,
            "retry_kind": "",
            "retry_base_seconds": None,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": 30,
            "cancellation_max_delay": None,
            "idempotency_key": "",
            "cron": "0 2 * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]


def test_reconcile_splits_retry_strategy_into_columns(
    dj_absurd: AbsurdTestRuntime,
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(
        schedule={"r": {"task": "tests.tasks.retrying", "cron": "0 2 * * *"}}
    )
    with dj_absurd.freeze_time(FROZEN):
        sync_crons(get_absurd_backends()["default"])
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "r",
            "source": "s",
            "task": "tests.tasks.retrying",
            "queue": "default",
            "args": [],
            "kwargs": {},
            "max_attempts": 5,
            "retry_kind": "exponential",
            "retry_base_seconds": 2.0,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": None,
            "cancellation_max_delay": None,
            "idempotency_key": "",
            "cron": "0 2 * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]


def test_sync_materializes_decorator_derived_columns(
    dj_absurd: AbsurdTestRuntime,
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(
        schedule={"full": {"task": "tests.tasks.fully_specced", "cron": "0 2 * * *"}}
    )
    with dj_absurd.freeze_time(FROZEN):
        sync_crons(get_absurd_backends()["default"])
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "full",
            "source": "s",
            "task": "tests.tasks.fully_specced",
            "queue": "reports",
            "args": [],
            "kwargs": {},
            "max_attempts": 9,
            "retry_kind": "fixed",
            "retry_base_seconds": 5.0,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": 45,
            "cancellation_max_delay": 3,
            "idempotency_key": "",
            "cron": "0 2 * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]
