import pytest
from absurd_sdk import CreateQueueOptions
from django.core.management import call_command
from django.core.management.base import CommandError
from pytest_django import Settings

from django_absurd.backends import get_absurd_backends
from tests.utils import make_tasks_settings

pytestmark = pytest.mark.django_db(transaction=True)

# This suite never imports tests.tasks, so only "default" needs declaring.
SINGLE_QUEUE: dict[str, CreateQueueOptions] = {"default": {}}


def test_scheduler_is_pg_cron_when_app_installed(
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(queues=SINGLE_QUEUE)
    assert get_absurd_backends()["default"].scheduler == "pg_cron"


def test_beat_command_refuses_under_pg_cron(
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(queues=SINGLE_QUEUE)
    with pytest.raises(CommandError) as excinfo:
        call_command("absurd_beat")
    assert str(excinfo.value) == (
        "the pg_cron app is installed: schedules run in the database via pg_cron,"
        " so the beat process is disabled."
        " Reconcile the pg_cron jobs with 'manage.py absurd_sync_crons'"
        " (migrate does it too)."
    )


def test_worker_beat_flag_refuses_under_pg_cron(
    settings: Settings,
) -> None:
    settings.TASKS = make_tasks_settings(queues=SINGLE_QUEUE)
    with pytest.raises(CommandError) as excinfo:
        call_command("absurd_worker", queue="default", beat=True)
    assert str(excinfo.value) == (
        "the pg_cron app is installed: schedules run in the database via pg_cron,"
        " so the beat process is disabled."
        " Reconcile the pg_cron jobs with 'manage.py absurd_sync_crons'"
        " (migrate does it too)."
    )
