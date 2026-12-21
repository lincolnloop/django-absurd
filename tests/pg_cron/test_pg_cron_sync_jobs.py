import pytest
from django.core.management import call_command
from django.db import connection
from pytest_django import Settings

from django_absurd.backends import get_absurd_backends
from django_absurd.connection import open_central_connection
from django_absurd.pg_cron import catalog
from django_absurd.pg_cron.choices import Source
from django_absurd.pg_cron.reconcile import sync_crons
from tests.pg_cron import utils

pytestmark = pytest.mark.django_db(transaction=True)


def test_creates_job_with_schedule_and_constant_command(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    sync_crons(get_absurd_backends()["default"])

    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
    ]


def test_sync_is_idempotent(settings: Settings) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    sync_crons(get_absurd_backends()["default"])
    sync_crons(get_absurd_backends()["default"])

    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
    ]


def test_prune_removes_undeclared_job_but_keeps_foreign(
    settings: Settings,
) -> None:
    with open_central_connection("default") as cur:
        cur.execute(
            "select cron.schedule(%s, %s, %s)", ["keepme", "* * * * *", "select 1"]
        )

    settings.TASKS = utils.build_pg_cron_tasks(
        {
            "a": {"task": "tests.tasks.add", "cron": "0 2 * * *"},
            "b": {"task": "tests.tasks.add", "cron": "0 3 * * *"},
        }
    )
    sync_crons(get_absurd_backends()["default"])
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

    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    sync_crons(get_absurd_backends()["default"])
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
    ]

    with open_central_connection("default") as cur:
        cur.execute(
            "select jobname, schedule, command from cron.job where jobname = 'keepme'"
        )
        assert cur.fetchone() == ("keepme", "* * * * *", "select 1")
        cur.execute("select cron.unschedule('keepme')")  # don't leak the foreign job


def test_prune_tolerates_already_unscheduled_job(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {
            "a": {"task": "tests.tasks.add", "cron": "0 2 * * *"},
            "b": {"task": "tests.tasks.add", "cron": "0 3 * * *"},
        }
    )
    sync_crons(get_absurd_backends()["default"])
    live_db = utils.fetch_live_database()

    # Pre-remove job b's cron.job row out-of-band; prune must swallow the
    # "could not find valid entry" error and still complete.
    with open_central_connection("default") as cur:
        cur.execute(
            "select jobid from cron.job where jobname = %s",
            [catalog.build_jobname(live_db, Source.SETTINGS, "b")],
        )
        row = cur.fetchone()
        assert row is not None
        jobid = row[0]
        cur.execute("select cron.unschedule(%s)", [jobid])

    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    sync_crons(get_absurd_backends()["default"])  # no exception

    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
    ]


def test_rearm_reenables_disabled_job(settings: Settings) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    sync_crons(get_absurd_backends()["default"])
    live_db = utils.fetch_live_database()

    with open_central_connection("default") as cur:
        cur.execute(
            "select jobid from cron.job where jobname = %s",
            [catalog.build_jobname(live_db, Source.SETTINGS, "a")],
        )
        row = cur.fetchone()
        assert row is not None
        jobid = row[0]
        cur.execute("select cron.alter_job(%s, active := false)", [jobid])

    sync_crons(get_absurd_backends()["default"])

    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
    ]


def test_injection_args_are_quoted_and_schema_survives(
    settings: Settings,
) -> None:
    call_command("absurd_sync_queues")
    with connection.cursor() as cur:
        cur.execute("select to_regnamespace('absurd')::text")
        assert cur.fetchone() == ("absurd",)

    settings.TASKS = utils.build_pg_cron_tasks(
        {
            "evil": {
                "task": "tests.tasks.add",
                "cron": "* * * * *",
                "args": ["'; drop schema absurd cascade; --", "$$"],
            }
        }
    )
    sync_crons(get_absurd_backends()["default"])

    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "evil"),
            "* * * * *",
            "select public.django_absurd_run_scheduled('s', 'evil')",
            True,
        ),
    ]

    with connection.cursor() as cur:
        cur.execute("select to_regnamespace('absurd')::text")
        assert cur.fetchone() == ("absurd",)
