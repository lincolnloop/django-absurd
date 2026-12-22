import datetime as dt
import logging
import re

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from pytest_django import Settings

from django_absurd.pg_cron.choices import Source
from django_absurd.pg_cron.models import ScheduledTask
from django_absurd.test import AbsurdTestRuntime
from tests.pg_cron import utils

# Pins the rows' created_at/updated_at.
FROZEN = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC)


@pytest.mark.django_db(transaction=True)
def test_long_schedule_name_passes_full_clean(settings: Settings) -> None:
    settings.TASKS = utils.build_pg_cron_tasks({}, pg_cron_on_test_db=True)
    task = ScheduledTask(
        name="n" * 300,
        source=Source.ADMIN,
        task="tests.pg_cron.tasks.add",
        queue="default",
        cron="5 seconds",
    )
    task.full_clean()  # no ValidationError — length is unbounded


def test_scheduledtask_has_explicit_option_columns(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    with dj_absurd.freeze_time(FROZEN):
        task = ScheduledTask.objects.create(
            name="nightly",
            task="demo.tasks.ping",
            cron="0 2 * * *",
            queue="default",
            args=[1, 2],
            kwargs={"k": "v"},
            max_attempts=3,
            retry_kind="fixed",
            headers={"x": "y"},
            cancellation_max_duration=30,
            cancellation_max_delay=5,
            idempotency_key="abc",
        )
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "nightly",
            "source": "s",
            "task": "demo.tasks.ping",
            "queue": "default",
            "args": [1, 2],
            "kwargs": {"k": "v"},
            "max_attempts": 3,
            "retry_kind": "fixed",
            "retry_base_seconds": None,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": {"x": "y"},
            "cancellation_max_duration": 30,
            "cancellation_max_delay": 5,
            "idempotency_key": "abc",
            "cron": "0 2 * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]
    assert str(task) == "s:nightly"


def test_scheduledtask_option_columns_default_empty(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    with dj_absurd.freeze_time(FROZEN):
        ScheduledTask.objects.create(name="x", task="demo.tasks.ping", cron="* * * * *")
    # max_attempts unset → Absurd's default retry ceiling, 5
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "x",
            "source": "s",
            "task": "demo.tasks.ping",
            "queue": "",
            "args": [],
            "kwargs": {},
            "max_attempts": 5,
            "retry_kind": "",
            "retry_base_seconds": None,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": None,
            "cancellation_max_delay": None,
            "idempotency_key": "",
            "cron": "* * * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]


def test_scheduledtask_max_attempts_default_bubbles_from_backend(
    dj_absurd: AbsurdTestRuntime,
    settings: Settings,
) -> None:
    # the field default is the backend's DEFAULT_MAX_ATTEMPTS, not a hardcoded 5
    settings.TASKS = {
        "default": {
            "BACKEND": "django_absurd.backends.AbsurdBackend",
            "OPTIONS": {
                "QUEUES": {"default": {}},
                "DEFAULT_MAX_ATTEMPTS": 3,
            },
        }
    }
    with dj_absurd.freeze_time(FROZEN):
        ScheduledTask.objects.create(
            source="a",
            name="bubble",
            task="demo.tasks.ping",
            cron="* * * * *",
        )
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "bubble",
            "source": "a",
            "task": "demo.tasks.ping",
            "queue": "",
            "args": [],
            "kwargs": {},
            "max_attempts": 3,
            "retry_kind": "",
            "retry_base_seconds": None,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": None,
            "cancellation_max_delay": None,
            "idempotency_key": "",
            "cron": "* * * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]


def test_scheduledtask_max_attempts_none_means_infinite(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    # explicit None is allowed and kept — Absurd treats NULL max_attempts as unbounded
    # retries (a deliberate opt-in, distinct from "unset", which defaults to 5).
    with dj_absurd.freeze_time(FROZEN):
        ScheduledTask.objects.create(
            name="forever",
            task="demo.tasks.ping",
            cron="* * * * *",
            max_attempts=None,
        )
    assert utils.fetch_scheduled_tasks() == [
        {
            "name": "forever",
            "source": "s",
            "task": "demo.tasks.ping",
            "queue": "",
            "args": [],
            "kwargs": {},
            "max_attempts": None,
            "retry_kind": "",
            "retry_base_seconds": None,
            "retry_factor": None,
            "retry_max_seconds": None,
            "headers": None,
            "cancellation_max_duration": None,
            "cancellation_max_delay": None,
            "idempotency_key": "",
            "cron": "* * * * *",
            "enabled": True,
            "created_at": FROZEN,
            "updated_at": FROZEN,
        }
    ]


@pytest.mark.django_db(transaction=True)
def test_scheduledtask_max_attempts_below_one_violates_db_constraint(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    # The DB CheckConstraint guards writes that skip full_clean (bulk_create, raw SQL):
    # Absurd's spawn_task rejects max_attempts < 1, so 0 must never reach the table.
    with (
        dj_absurd.freeze_time(FROZEN),
        transaction.atomic(),
        pytest.raises(IntegrityError) as excinfo,
    ):
        ScheduledTask.objects.bulk_create(
            [
                ScheduledTask(
                    name="zero",
                    task="demo.tasks.ping",
                    cron="* * * * *",
                    max_attempts=0,
                )
            ]
        )
    # The failing row leads with its sequence-assigned pk.
    assert re.sub(r"contains \(\d+,", "contains (<pk>,", str(excinfo.value)) == (
        'new row for relation "django_absurd_scheduledtask" violates check '
        'constraint "pg_cron_scheduledtask_max_attempts_positive"\n'
        "DETAIL:  Failing row contains (<pk>, zero, s, demo.tasks.ping, , [], {}, 0, , "
        "null, null, null, null, null, null, , * * * * *, t, 2026-01-01 12:00:00+00, "
        "2026-01-01 12:00:00+00)."
    )


@pytest.mark.django_db(transaction=True)
def test_scheduledtask_unique_per_source_name() -> None:
    ScheduledTask.objects.create(
        name="dup",
        source="s",
        task="demo.tasks.ping",
        cron="* * * * *",
    )
    with transaction.atomic(), pytest.raises(IntegrityError) as excinfo:
        ScheduledTask.objects.create(
            name="dup",
            source="s",
            task="demo.tasks.ping",
            cron="* * * * *",
        )
    assert str(excinfo.value) == (
        "duplicate key value violates unique constraint "
        '"django_absurd_scheduledtask_source_name_69f526f5_uniq"\n'
        "DETAIL:  Key (source, name)=(s, dup) already exists."
    )
    # but a different source with the same name is allowed — settings and admin
    # schedules are distinct, source-namespaced jobs
    ScheduledTask.objects.create(
        name="dup",
        source="a",
        task="demo.tasks.ping",
        cron="* * * * *",
    )
    assert list(
        ScheduledTask.objects.order_by("source").values_list("source", "name")
    ) == [
        ("a", "dup"),
        ("s", "dup"),
    ]


@pytest.mark.django_db(transaction=True)
def test_cron_is_validated_even_with_no_backend_configured(
    settings: Settings,
) -> None:
    # The queue rule needs a backend to know what is declared; the grammar rule needs
    # nothing, so a misconfigured TASKS must not buy a row a free pass on its cron.
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"}
    }
    row = ScheduledTask(
        source=Source.ADMIN,
        name="s",
        task="tests.pg_cron.tasks.add",
        cron="*/30 * * * * *",
        queue="default",
    )
    with pytest.raises(ValidationError) as exc:
        row.full_clean()
    assert exc.value.message_dict == {
        "queue": ["Value 'default' is not a valid choice."],
        "cron": ["Expected a 5-field cron expression; got 6 fields."],
    }


@pytest.mark.django_db(transaction=True)
def test_saving_with_no_backend_says_why_no_job_was_scheduled(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    # The emission path is best-effort by design, so it returns early rather than
    # raising — but a row that saves and never gets a job must not be silent.
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"}
    }
    row = ScheduledTask(
        source=Source.ADMIN,
        name="orphan",
        task="tests.pg_cron.tasks.add",
        queue="default",
        cron="0 2 * * *",
    )
    with caplog.at_level(logging.WARNING, logger="django_absurd.pg_cron.models"):
        row.save()
    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.models",
            logging.WARNING,
            "pg_cron job not scheduled for 'a:orphan': no AbsurdBackend is configured",
        )
    ]


@pytest.mark.django_db(transaction=True)
def test_deleting_with_no_backend_says_the_job_keeps_firing(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    # The worse half of the silence: the row goes, its job does not, and it fires on
    # against a row that no longer exists.
    settings.TASKS = utils.build_pg_cron_tasks({}, pg_cron_on_test_db=True)
    row = ScheduledTask.objects.create(
        source=Source.ADMIN,
        name="doomed",
        task="tests.pg_cron.tasks.add",
        queue="default",
        cron="0 2 * * *",
    )
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"}
    }
    with caplog.at_level(logging.WARNING, logger="django_absurd.pg_cron.models"):
        row.delete()
    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.models",
            logging.WARNING,
            (
                "pg_cron job not unscheduled for 'a:doomed': no AbsurdBackend is"
                " configured; it keeps firing until the next reconcile"
            ),
        )
    ]
