import collections.abc
import logging
from io import StringIO

import pytest
from django.apps import apps
from django.core.management import call_command
from django.db import connection
from pytest_django import Settings

from django_absurd.pg_cron import catalog
from django_absurd.pg_cron.apps import reconcile_crons_after_migrate
from django_absurd.pg_cron.choices import Source
from django_absurd.pg_cron.models import ScheduledTask
from django_absurd.queues import get_absurd_client
from tests.pg_cron import utils

pytestmark = pytest.mark.django_db(transaction=True)


def run_scheduled(source: str, name: str) -> None:
    with connection.cursor() as cur:
        cur.execute(
            "select public.django_absurd_run_scheduled(%s, %s)",
            [source, name],
        )


@pytest.fixture(params=["absurd_sync_crons", "migrate"])
def run_cron_sync(
    request: pytest.FixtureRequest,
) -> collections.abc.Callable[[], None]:
    """Run reconcile through each real entrypoint — absurd_sync_crons command
    and full migrate (which fires post_migrate). Behavioral tests assert the
    same outcome for both, so pg_cron jobs stay correct however reconcile is
    triggered."""

    def run() -> None:
        if request.param == "migrate":
            call_command("migrate", verbosity=0)
        else:
            call_command("absurd_sync_crons")

    return run


def test_reconcile_creates_owned_cron_jobs_under_pg_cron(
    run_cron_sync: collections.abc.Callable[[], None],
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {
            "a": {"task": "tests.tasks.add", "cron": "0 2 * * *"},
            "b": {"task": "tests.tasks.add", "cron": "0 3 * * *"},
        }
    )
    run_cron_sync()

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
    ) == [("s", "a"), ("s", "b")]


def test_reconcile_emits_jobs_for_admin_rows_created_without_signal(
    run_cron_sync: collections.abc.Callable[[], None],
    settings: Settings,
) -> None:
    """A source="a" row created without firing post_save (a data migration's
    historical model, or bulk_create) has no pg_cron job; the reconcile re-emits it so
    pg_cron matches the rows."""
    settings.TASKS = utils.build_pg_cron_tasks({})
    ScheduledTask.objects.bulk_create(
        [
            ScheduledTask(
                source="a",
                name="seeded",
                task="tests.tasks.add",
                cron="0 3 * * *",
                enabled=True,
            )
        ]
    )
    assert (
        utils.fetch_cron_job(
            catalog.build_jobname(utils.fetch_live_database(), Source.ADMIN, "seeded")
        )
        is None
    )

    run_cron_sync()

    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.ADMIN, "seeded"),
            "0 3 * * *",
            "select public.django_absurd_run_scheduled('a', 'seeded')",
            True,
        ),
    ]


def test_reconcile_admin_rows_is_idempotent(
    run_cron_sync: collections.abc.Callable[[], None],
    settings: Settings,
) -> None:
    """Re-running the reconcile re-emits admin jobs harmlessly (cron.schedule is an
    upsert) — one row still maps to exactly one job, unchanged."""
    settings.TASKS = utils.build_pg_cron_tasks({})
    ScheduledTask.objects.bulk_create(
        [
            ScheduledTask(
                source="a",
                name="seeded",
                task="tests.tasks.add",
                cron="0 3 * * *",
                enabled=True,
            )
        ]
    )
    run_cron_sync()
    run_cron_sync()

    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.ADMIN, "seeded"),
            "0 3 * * *",
            "select public.django_absurd_run_scheduled('a', 'seeded')",
            True,
        ),
    ]


def test_reconcile_prunes_owned_settings_job_whose_row_vanished(
    run_cron_sync: collections.abc.Callable[[], None],
    settings: Settings,
) -> None:
    """A settings job with no backing row — its row was removed out-of-band (a
    signal-less delete), so no post_delete unscheduled it — is orphaned; reconcile
    prunes it so cron.job reconverges to declared state. Set up by scheduling from
    an unsaved instance: a job with no row behind it."""
    settings.TASKS = utils.build_pg_cron_tasks({})  # nothing declared
    ScheduledTask(
        source="s",
        name="orphan",
        task="tests.tasks.add",
        cron="0 2 * * *",
    ).schedule_pg_cron_job()
    assert utils.fetch_cron_job(
        catalog.build_jobname(utils.fetch_live_database(), Source.SETTINGS, "orphan")
    ) == (utils.fetch_live_database(), True)

    run_cron_sync()

    assert (
        utils.fetch_cron_job(
            catalog.build_jobname(
                utils.fetch_live_database(), Source.SETTINGS, "orphan"
            )
        )
        is None
    )


def test_reconcile_prunes_admin_job_whose_row_vanished(
    run_cron_sync: collections.abc.Callable[[], None],
    settings: Settings,
) -> None:
    """An admin job with no backing row is orphaned; the reconcile prunes it (symmetric
    with the settings lane). Set up by scheduling from an unsaved instance."""
    settings.TASKS = utils.build_pg_cron_tasks({})
    ScheduledTask(
        source="a",
        name="orphan",
        task="tests.tasks.add",
        cron="0 3 * * *",
    ).schedule_pg_cron_job()
    assert utils.fetch_cron_job(
        catalog.build_jobname(utils.fetch_live_database(), Source.ADMIN, "orphan")
    ) == (utils.fetch_live_database(), True)

    run_cron_sync()

    assert (
        utils.fetch_cron_job(
            catalog.build_jobname(utils.fetch_live_database(), Source.ADMIN, "orphan")
        )
        is None
    )


def test_reconcile_is_noop_without_absurd_backend(
    settings: Settings,
) -> None:
    """The pg_cron app is installed but no Absurd backend is configured: reconcile
    returns early, touching no pg_cron jobs — migrate must not break just because the
    app is present without an Absurd backend."""
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"}
    }

    # must NOT raise
    reconcile_crons_after_migrate(sender=apps.get_app_config("django_absurd_pg_cron"))

    assert utils.fetch_managed_jobs(utils.fetch_live_database()) == []


def test_reconcile_missing_row_fires_clean_noop(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    reconcile_crons_after_migrate(sender=apps.get_app_config("django_absurd_pg_cron"))

    # Drop the backing row out-of-band; the committed cron.job wrapper must fire
    # as a clean no-op (the reconcile does not leave a firing job that errors).
    ScheduledTask.objects.filter(source="s", name="a").delete()

    run_scheduled("s", "a")  # no exception


def test_reconcile_survives_missing_scheduledtask_table(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    # Simulate a faked/adopted migration or a multi-DB deploy where post_migrate
    # fires before this app's tables exist on the Absurd DB: the reconcile must
    # never break migrate — it skips the backend and logs instead of raising.
    with connection.schema_editor() as editor:
        editor.delete_model(ScheduledTask)
    try:
        with caplog.at_level(logging.WARNING, logger="django_absurd"):
            reconcile_crons_after_migrate(
                sender=apps.get_app_config("django_absurd_pg_cron")
            )
    finally:
        with connection.schema_editor() as editor:
            editor.create_model(ScheduledTask)

    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.apps",
            logging.WARNING,
            "skipped cron reconcile for backend 'default'",
        )
    ]


def test_reconcile_skips_on_malformed_schedule_spec(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks({"broken": {}})  # no task/cron keys

    with caplog.at_level(logging.WARNING, logger="django_absurd"):
        reconcile_crons_after_migrate(
            sender=apps.get_app_config("django_absurd_pg_cron")
        )  # must NOT raise

    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.apps",
            logging.WARNING,
            "skipped cron reconcile for backend 'default'",
        )
    ]


def test_reconcile_skips_on_bad_dotted_path(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.does_not_exist", "cron": "0 2 * * *"}}
    )

    with caplog.at_level(logging.WARNING, logger="django_absurd"):
        reconcile_crons_after_migrate(
            sender=apps.get_app_config("django_absurd_pg_cron")
        )  # must NOT raise

    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.apps",
            logging.WARNING,
            "skipped cron reconcile for backend 'default'",
        )
    ]


def test_pg_cron_app_registered_after_core() -> None:
    # post_migrate receivers fire in INSTALLED_APPS order; reconcile must run
    # after core queue provisioning, so the app must be listed after the core app.
    assert [config.label for config in apps.get_app_configs()] == [
        "admin",
        "contenttypes",
        "auth",
        "sessions",
        "messages",
        "django_absurd",
        "tests",
        "django_absurd_pg_cron",
    ]


def test_migrate_provisions_queues_and_reconciles_crons(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )

    call_command("migrate", verbosity=0)

    assert sorted(get_absurd_client().list_queues()) == ["default", "other", "reports"]
    live_db = utils.fetch_live_database()
    assert utils.fetch_managed_jobs(live_db) == [
        (
            catalog.build_jobname(live_db, Source.SETTINGS, "a"),
            "0 2 * * *",
            "select public.django_absurd_run_scheduled('s', 'a')",
            True,
        ),
    ]
    assert list(ScheduledTask.objects.values_list("source", "name")) == [("s", "a")]


def test_reconcile_emits_migrate_stdout_on_sync(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    buf = StringIO()
    call_command("migrate", "django_absurd_pg_cron", verbosity=1, stdout=buf)
    assert buf.getvalue() == (
        "Operations to perform:\n"
        "  Apply all migrations: django_absurd_pg_cron\n"
        "Running migrations:\n"
        "  No migrations to apply.\n"
        "Reconciling pg_cron schedules (default):\n"
        "  Scheduled 1\n"
    )


def test_reconcile_is_quiet_on_noop_migrate(
    settings: Settings,
) -> None:
    """A second migrate with an unchanged SCHEDULE creates and prunes nothing,
    so it must emit no reconcile output (parity with queue provisioning)."""
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    reconcile_crons_after_migrate(
        sender=apps.get_app_config("django_absurd_pg_cron")
    )  # first run creates the row + job
    buf = StringIO()
    call_command("migrate", "django_absurd_pg_cron", verbosity=1, stdout=buf)
    assert buf.getvalue() == (
        "Operations to perform:\n"
        "  Apply all migrations: django_absurd_pg_cron\n"
        "Running migrations:\n"
        "  No migrations to apply.\n"
    )


def test_reconcile_emits_prune_line_on_sync(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"a": {"task": "tests.tasks.add", "cron": "0 2 * * *"}}
    )
    reconcile_crons_after_migrate(sender=apps.get_app_config("django_absurd_pg_cron"))
    settings.TASKS = utils.build_pg_cron_tasks({})
    buf = StringIO()
    call_command("migrate", "django_absurd_pg_cron", verbosity=1, stdout=buf)
    assert buf.getvalue() == (
        "Operations to perform:\n"
        "  Apply all migrations: django_absurd_pg_cron\n"
        "Running migrations:\n"
        "  No migrations to apply.\n"
        "Reconciling pg_cron schedules (default):\n"
        "  Pruned 1\n"
    )


def test_reconcile_warns_on_none_task_path(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"x": {"task": None, "cron": "0 2 * * *"}}
    )
    with caplog.at_level(logging.WARNING, logger="django_absurd"):
        reconcile_crons_after_migrate(
            sender=apps.get_app_config("django_absurd_pg_cron")
        )
    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.apps",
            logging.WARNING,
            "skipped cron reconcile for backend 'default'",
        )
    ]


def test_reconcile_warns_on_string_kwargs(
    caplog: pytest.LogCaptureFixture,
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks(
        {"x": {"task": "tests.tasks.add", "cron": "0 2 * * *", "kwargs": "abc"}}
    )
    with caplog.at_level(logging.WARNING, logger="django_absurd"):
        reconcile_crons_after_migrate(
            sender=apps.get_app_config("django_absurd_pg_cron")
        )
    assert caplog.record_tuples == [
        (
            "django_absurd.pg_cron.apps",
            logging.WARNING,
            "skipped cron reconcile for backend 'default'",
        )
    ]
