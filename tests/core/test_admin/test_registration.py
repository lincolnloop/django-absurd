import pytest
from django.contrib import admin as djadmin
from django.contrib.auth.models import User
from django.test import Client, override_settings
from django.urls import reverse_lazy

from django_absurd.admin import autoregister_admin
from tests.admin import custom_site, gated_site, other_site
from tests.core.test_admin.utils import BACKEND, parse_html

pytestmark = pytest.mark.django_db(transaction=True)

LOGIN = reverse_lazy("admin:login")
INDEX = reverse_lazy("admin:index")


def test_login_page_renders(client: Client) -> None:
    assert client.get(LOGIN).status_code == 200


def test_six_entries_registered_on_default_site() -> None:
    assert sorted(m._meta.label for m in djadmin.site._registry) == [
        "auth.Group",
        "auth.User",
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
    ]


def test_staff_user_sees_entries_in_index(client: Client, staff_user: User) -> None:
    client.force_login(staff_user)
    soup = parse_html(client.get(INDEX))
    link = soup.select_one('a[href$="/django_absurd/task/"]')
    assert link is not None
    assert link.get_text(strip=True) == "Tasks"


@override_settings(
    TASKS={
        "default": {
            "BACKEND": BACKEND,
            "QUEUES": ["default"],
            "OPTIONS": {"ADMIN_SITE": ("tests.admin.custom_site",)},
        }
    }
)
def test_custom_site_registration() -> None:
    autoregister_admin()
    assert sorted(m._meta.label for m in custom_site._registry) == [
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
    ]


@override_settings(
    TASKS={
        "default": {
            "BACKEND": BACKEND,
            "QUEUES": ["default"],
            "OPTIONS": {
                "ADMIN_SITE": (
                    "nonexistent.module.site",
                    "decimal.Decimal",
                    "tests.admin.other_site",
                )
            },
        }
    }
)
def test_bad_admin_site_entries_are_skipped() -> None:
    autoregister_admin()
    assert sorted(m._meta.label for m in other_site._registry) == [
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
    ]


@override_settings(
    TASKS={
        "default": {
            "BACKEND": BACKEND,
            "QUEUES": ["default"],
            "OPTIONS": {
                "ENABLE_ADMIN": False,
                "ADMIN_SITE": ("tests.admin.gated_site",),
            },
        }
    }
)
def test_admin_disabled_skips_registration() -> None:
    autoregister_admin()
    assert sorted(m._meta.label for m in gated_site._registry) == []
    # flipping the switch on the same site registers — proves the gate, not emptiness
    enabled = {
        "default": {
            "BACKEND": BACKEND,
            "QUEUES": ["default"],
            "OPTIONS": {
                "ENABLE_ADMIN": True,
                "ADMIN_SITE": ("tests.admin.gated_site",),
            },
        }
    }
    with override_settings(TASKS=enabled):
        autoregister_admin()
    assert sorted(m._meta.label for m in gated_site._registry) == [
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
    ]


@override_settings(
    TASKS={
        "default": {
            "BACKEND": BACKEND,
            "QUEUES": ["default"],
            "OPTIONS": {
                "ADMIN_SITE": ("tests.admin.custom_site", "tests.admin.other_site")
            },
        }
    }
)
def test_admin_site_tuple_registers_on_all_sites() -> None:
    autoregister_admin()
    assert sorted(m._meta.label for m in custom_site._registry) == [
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
    ]
    assert sorted(m._meta.label for m in other_site._registry) == [
        "django_absurd.Checkpoint",
        "django_absurd.Event",
        "django_absurd.Queue",
        "django_absurd.Run",
        "django_absurd.Task",
        "django_absurd.Wait",
    ]
