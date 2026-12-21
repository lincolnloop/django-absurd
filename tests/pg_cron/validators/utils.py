"""Subject adapters for the validator tests: run a case through a real enforcing
entrypoint and return the error messages it emitted, sorted (empty when it
validates)."""

import json
import re
import typing as t

import pytest
from absurd_sdk import CreateQueueOptions
from bs4 import BeautifulSoup
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import Client
from django.urls import reverse
from pytest_django import Settings

from django_absurd.pg_cron.models import ScheduledTask


class ValidateSubject(t.Protocol):
    """A validator-test subject: run field overrides through a real enforcing
    entrypoint (system check / model full_clean / admin POST) and return the error
    messages it emitted, sorted; empty when it validates."""

    def __call__(self, **kwargs: t.Any) -> list[str]: ...


def get_change_url(pk: int) -> str:
    return reverse("admin:django_absurd_pg_cron_scheduledtask_change", args=[pk])


BACKEND = "django_absurd.backends.AbsurdBackend"
# The check prefixes each schedule message with its entry; the rule's own text follows.
SCHEDULE_ENTRY_PREFIX = re.compile(
    r"^\?: \(absurd\.E007\) django-absurd: invalid SCHEDULE entry\. Schedule '[^']*': "
)
QUEUES: dict[str, CreateQueueOptions] = {
    "default": {},
    "other": {},
    "reports": {},
}

# Valid baseline: every field passes, so a single override isolates one rule.
VALID: dict[str, t.Any] = {
    "source": "a",
    "name": "ok",
    "task": "tests.tasks.add",
    "queue": "default",
    "args": [],
    "kwargs": {},
    "cron": "0 2 * * *",
    "enabled": True,
}


def configure_pg_cron_backend(
    settings: Settings,
    schedule: dict[str, dict[str, object]] | None = None,
) -> None:
    """A pg_cron 'default' backend so model clean() resolves it (declared queues),
    and the check has a SCHEDULE to validate.

    No PG_CRON_ON_TEST_DB opt-in: every rule these subjects exercise is decided in
    Python, so none of them reaches the central catalog."""
    settings.TASKS = {
        "default": {
            "BACKEND": BACKEND,
            "OPTIONS": {"QUEUES": QUEUES, "SCHEDULE": schedule or {}},
        }
    }


def clean_scheduled_task(**kwargs: t.Any) -> list[str]:
    """Run ScheduledTask.full_clean() over the baseline + overrides. Return its
    messages, sorted. Does NOT configure settings — callers needing a specific TASKS
    layout (e.g. a non-pg_cron backend) set it first."""
    try:
        ScheduledTask(**{**VALID, **kwargs}).full_clean()
    except ValidationError as exc:
        return sorted(exc.messages)
    return []


def validate_from_model(
    settings: Settings,
    **kwargs: t.Any,
) -> list[str]:
    """Subject: ScheduledTask.full_clean()."""
    configure_pg_cron_backend(settings)
    return clean_scheduled_task(**kwargs)


def validate_from_system_check(
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    **kwargs: t.Any,
) -> list[str]:
    """Subject: the system check over a pg_cron SCHEDULE. Every reported issue line,
    with a schedule entry's prefix stripped so the rule's text compares directly."""
    fields = {**VALID, **kwargs}
    entry: dict[str, object] = {
        "cron": fields["cron"],
        "task": fields["task"],
    }
    # omit empty optionals so the baseline is clean (a literal queue="" would read
    # as an undeclared queue; empty args/kwargs are the defaults)
    for key in ("args", "kwargs", "queue"):
        if fields[key]:
            entry[key] = fields[key]
    configure_pg_cron_backend(settings, {fields["name"]: entry})
    try:
        call_command("check", "django_absurd")
    except SystemCheckError as exc:
        reported = str(exc)
    else:
        reported = ""
    captured = capsys.readouterr()
    lines = (captured.out + captured.err + reported).splitlines()
    return sorted(
        SCHEDULE_ENTRY_PREFIX.sub("", line) for line in lines if line.startswith("?: (")
    )


def validate_from_admin_post(
    client: Client,
    admin_user: User,
    settings: Settings,
    **kwargs: t.Any,
) -> list[str]:
    """Subject: the admin change-form POST over a pre-seeded admin row. Return the
    error list items the re-rendered page shows; empty when the POST redirects.

    The two-step create form collects only identity + cron and resolves every spawn
    column from the task, so it can't express rules about args/kwargs/queue/retry/
    cancellation. The change form exposes those fields, so drive validation there:
    seed a baseline admin row, then POST the overrides to its editable fields. name
    is read-only on the change form; rules on it move to the
    check + model subjects."""
    configure_pg_cron_backend(settings)
    client.force_login(admin_user)
    fields = {**VALID, **kwargs}
    scheduled_task = ScheduledTask.objects.create(
        source="a",
        name=t.cast("str", VALID["name"]),
        task=t.cast("str", VALID["task"]),
        queue="default",
        cron=t.cast("str", VALID["cron"]),
    )
    payload: dict[str, str] = {
        "task": fields["task"],
        "queue": fields["queue"],
        "cron": fields["cron"],
        "enabled": "on",
        "args": json.dumps(fields["args"]),
        "kwargs": json.dumps(fields["kwargs"]),
        "max_attempts": "",
        "retry_kind": "",
        "retry_base_seconds": "",
        "retry_factor": "",
        "retry_max_seconds": "",
        "headers": "",
        "cancellation_max_duration": "",
        "cancellation_max_delay": "",
        "idempotency_key": "",
    }
    response = client.post(get_change_url(scheduled_task.pk), payload)
    if response.status_code == 302:
        return []
    soup = BeautifulSoup(response.content, "html.parser")
    return sorted(item.get_text() for item in soup.select("ul.errorlist li"))
