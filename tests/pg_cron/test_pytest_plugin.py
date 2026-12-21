import pytest
from django.core.management import call_command
from pytest_django import Settings

from django_absurd.connection import open_central_connection
from django_absurd.flush import flush_absurd_state
from django_absurd.pg_cron import catalog
from django_absurd.pg_cron.choices import Source
from django_absurd.pg_cron.models import ScheduledTask
from tests.pg_cron import utils

pytestmark = pytest.mark.django_db(transaction=True)


def test_flush_absurd_state_drop_schema_true_scopes_to_this_database(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks({})
    ScheduledTask.objects.create(
        source="a", name="direct", task="tests.tasks.add", cron="0 2 * * *"
    )
    assert utils.fetch_cron_job(
        catalog.build_jobname(utils.fetch_live_database(), Source.ADMIN, "direct")
    ) == (utils.fetch_live_database(), True)
    with open_central_connection("default") as cur:
        cur.execute(
            "select cron.schedule(%s, %s, %s)",
            ["unrelated_job", "0 3 * * *", "select 1"],
        )

    try:
        flush_absurd_state(drop_schema=True)

        assert list(ScheduledTask.objects.values_list("source", "name")) == []
        assert (
            utils.fetch_cron_job(
                catalog.build_jobname(
                    utils.fetch_live_database(), Source.ADMIN, "direct"
                )
            )
            is None
        )
        with open_central_connection("default") as cur:
            cur.execute(
                "select jobname, schedule, command from cron.job where jobname = %s",
                ["unrelated_job"],
            )
            # scoped: the unrelated job survives
            assert cur.fetchone() == ("unrelated_job", "0 3 * * *", "select 1")
    finally:
        with open_central_connection("default") as cur:
            cur.execute("select cron.unschedule('unrelated_job')")  # don't leak it


def test_flush_absurd_state_drop_schema_false_scopes_to_owned_jobs_only(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks({})
    ScheduledTask.objects.create(
        source="a", name="direct", task="tests.tasks.add", cron="0 2 * * *"
    )
    with open_central_connection("default") as cur:
        cur.execute(
            "select cron.schedule(%s, %s, %s)",
            ["unrelated_job", "0 3 * * *", "select 1"],
        )
    assert utils.fetch_cron_job(
        catalog.build_jobname(utils.fetch_live_database(), Source.ADMIN, "direct")
    ) == (utils.fetch_live_database(), True)

    flush_absurd_state()

    assert list(ScheduledTask.objects.values_list("source", "name")) == []
    assert (
        utils.fetch_cron_job(
            catalog.build_jobname(utils.fetch_live_database(), Source.ADMIN, "direct")
        )
        is None
    )
    with open_central_connection("default") as cur:
        cur.execute(
            "select jobname, schedule, command from cron.job where jobname = %s",
            ["unrelated_job"],
        )
        # scoped: the unrelated job survives
        assert cur.fetchone() == ("unrelated_job", "0 3 * * *", "select 1")
        cur.execute("select cron.unschedule('unrelated_job')")  # don't leak it


def test_flush_absurd_state_drop_schema_false_never_touches_job_run_details() -> None:
    # job_run_details is cluster-wide and shared with parallel workers, so the inserted
    # row is read back by its default-assigned runid rather than counted.
    with open_central_connection("default") as cur:
        cur.execute(
            "insert into cron.job_run_details (jobid, job_pid, database,"
            " username, command, status, return_message, start_time, end_time)"
            " values (0, 0, current_database(), current_user, 'select 1',"
            " 'succeeded', '', now(), now()) returning runid"
        )
        runid_row = cur.fetchone()
        assert runid_row is not None
        runid = runid_row[0]

    try:
        flush_absurd_state()

        with open_central_connection("default") as cur:
            cur.execute(
                "select jobid, database, command, status from cron.job_run_details "
                "where runid = %s",
                [runid],
            )
            assert cur.fetchone() == (0, "postgres", "select 1", "succeeded")
    finally:
        with open_central_connection("default") as cur:
            cur.execute("delete from cron.job_run_details where runid = %s", [runid])


def test_flush_absurd_state_pg_cron_schema_absent_is_silent() -> None:
    # Mirrors tests/core/test_checks.py::test_schema_absent_check_is_silent: an
    # unmigrated django_absurd_pg_cron schema must be a no-op, not a raise, for both
    # modes' pg_cron branch.
    call_command("migrate", "django_absurd_pg_cron", "zero", verbosity=0)
    try:
        flush_absurd_state()  # must not raise
        flush_absurd_state(drop_schema=True)  # must not raise
    finally:
        call_command("migrate", verbosity=0)  # restore django_absurd_scheduledtask
