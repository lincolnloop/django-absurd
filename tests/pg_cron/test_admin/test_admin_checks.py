import typing as t

import pytest
from django.contrib import admin
from django.core import checks

from django_absurd.pg_cron.admin import ScheduledTaskAdmin
from django_absurd.pg_cron.models import ScheduledTask

if t.TYPE_CHECKING:
    from django.core.checks import CheckMessage

pytestmark = pytest.mark.django_db(transaction=True)


def test_scheduledtask_admin_is_registered() -> None:
    """Guard the check test below: it only catches a bad field if the admin is
    actually registered when checks run."""
    assert type(admin.site._registry[ScheduledTask]) is ScheduledTaskAdmin


def test_scheduledtask_admin_has_no_config_errors() -> None:
    """The hand-listed list_display/fieldsets field names must reference real
    fields — Django surfaces a typo only as admin.E0* under the check framework,
    and registration happens under contextlib.suppress at import, so without this
    guard a bad field name would ship silently."""
    admin_messages: list[CheckMessage] = checks.run_checks(tags=["admin"])
    assert admin_messages == []
