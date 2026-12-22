import pytest
from pytest_django import Settings

from django_absurd.backends import get_absurd_backends
from django_absurd.pg_cron import catalog
from django_absurd.pg_cron.choices import Source
from django_absurd.pg_cron.models import ScheduledTask
from django_absurd.pg_cron.reconcile import sync_crons, teardown_crons
from tests.pg_cron import utils

pytestmark = pytest.mark.django_db(transaction=True)


def test_teardown_removes_all_owned_cron_jobs_and_settings_rows(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {
            "a": {"task": "tests.tasks.add", "cron": "0 2 * * *"},
            "b": {"task": "tests.tasks.add", "cron": "0 3 * * *"},
        }
    )
    be = get_absurd_backends()["default"]
    sync_crons(be)

    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "b"),
            "0 3 * * *",
            "select public.django_absurd_run_scheduled('s', 'b')",
            True,
        ),
    ]
    assert list(
        ScheduledTask.objects.order_by("name").values_list("source", "name")
    ) == [
        ("s", "a"),
        ("s", "b"),
    ]

    teardown_crons()

    assert utils.fetch_managed_jobs(live_db) == []
    assert list(ScheduledTask.objects.values_list("source", "name")) == []


def test_teardown_leaves_admin_rows_intact(
    settings: Settings,
) -> None:
    ScheduledTask.objects.create(
        name="admin-job",
        source="a",
        task="tests.tasks.add",
        cron="0 4 * * *",
    )
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    be = get_absurd_backends()["default"]
    sync_crons(be)
    teardown_crons()

    assert list(ScheduledTask.objects.values_list("source", "name")) == [
        ("a", "admin-job")
    ]
    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.ADMIN, "admin-job"),
            "0 4 * * *",
            "select public.django_absurd_run_scheduled('a', 'admin-job')",
            True,
        )
    ]


def test_teardown_is_idempotent(settings: Settings) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    be = get_absurd_backends()["default"]
    sync_crons(be)
    teardown_crons()
    teardown_crons()  # must not raise

    assert utils.fetch_managed_jobs(utils.fetch_live_database()) == []
    assert list(ScheduledTask.objects.values_list("source", "name")) == []
