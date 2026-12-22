import pytest
from bs4 import BeautifulSoup
from django.contrib import admin as djadmin
from django.contrib.auth.models import Permission, User
from django.test import Client
from django.urls import reverse_lazy
from pytest_django import Settings

from django_absurd.pg_cron.admin import (
    autoregister_scheduled_task_admin,
    register_scheduled_task_admin,
)
from django_absurd.pg_cron.models import ScheduledTask
from tests.admin import custom_site, gated_site, other_site

pytestmark = pytest.mark.django_db(transaction=True)

INDEX = reverse_lazy("admin:index")
BACKEND = "django_absurd.backends.AbsurdBackend"


def test_scheduledtask_registered_on_default_site() -> None:
    assert sorted(model._meta.label for model in djadmin.site._registry) == [
        "auth.Group",
        "auth.User",
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
        "django_absurd_pg_cron.ScheduledTask",
    ]


def test_staff_user_with_view_permission_sees_scheduledtask_in_index(
    client: Client, staff_user: User
) -> None:
    staff_user.user_permissions.add(
        Permission.objects.get(
            codename="view_scheduledtask",
            content_type__app_label="django_absurd_pg_cron",
        )
    )
    client.force_login(staff_user)
    soup = BeautifulSoup(client.get(INDEX).content, "html.parser")
    link = soup.select_one("#django_absurd_pg_cron-scheduledtask a")
    assert link is not None
    assert link.get_text() == "Scheduled tasks"
    assert link.get("href") == "/admin/django_absurd_pg_cron/scheduledtask/"


def test_custom_admin_site_registration(
    settings: Settings,
) -> None:
    settings.TASKS = {
        "default": {
            "BACKEND": BACKEND,
            "OPTIONS": {"ADMIN_SITE": ("tests.admin.custom_site",)},
        }
    }
    autoregister_scheduled_task_admin()
    assert custom_site.is_registered(ScheduledTask) is True


def test_autoregister_skips_when_enable_admin_false(
    settings: Settings,
) -> None:
    gated_site._registry.pop(ScheduledTask, None)
    settings.TASKS = {
        "default": {
            "BACKEND": BACKEND,
            "OPTIONS": {
                "ENABLE_ADMIN": False,
                "ADMIN_SITE": ("tests.admin.gated_site",),
            },
        }
    }
    autoregister_scheduled_task_admin()
    assert gated_site.is_registered(ScheduledTask) is False


def test_register_is_idempotent(
    settings: Settings,
) -> None:
    other_site._registry.pop(ScheduledTask, None)
    register_scheduled_task_admin([other_site])
    register_scheduled_task_admin(
        [other_site]
    )  # second call skips (already registered)
    assert other_site.is_registered(ScheduledTask) is True


def test_autoregister_skips_when_no_absurd_backend(
    settings: Settings,
) -> None:
    gated_site._registry.pop(ScheduledTask, None)
    settings.TASKS = {}
    autoregister_scheduled_task_admin()  # backend is None -> no-op, no raise
    assert gated_site.is_registered(ScheduledTask) is False


def test_autoregister_registers_when_enable_admin_true(
    settings: Settings,
) -> None:
    other_site._registry.pop(ScheduledTask, None)
    settings.TASKS = {
        "default": {
            "BACKEND": BACKEND,
            "OPTIONS": {
                "ENABLE_ADMIN": True,
                "ADMIN_SITE": ("tests.admin.other_site",),
            },
        }
    }
    autoregister_scheduled_task_admin()
    assert other_site.is_registered(ScheduledTask) is True
