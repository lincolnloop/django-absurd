import typing as t
from io import StringIO

import pytest
from django.apps import apps
from django.core.management import call_command
from django.db import connections, models
from pytest_django import DjangoDbBlocker

from django_absurd.admin_views import (
    ADMIN_ENTITY_SPECS,
    build_admin_model,
    rebuild_views,
)
from django_absurd.apps import provision_queues_after_migrate
from django_absurd.exceptions import ViewNotProvisionedError
from django_absurd.flush import flush_absurd_state
from django_absurd.models import Queue
from tests import tasks, utils

if t.TYPE_CHECKING:
    from django.apps.config import AppConfig

pytestmark = pytest.mark.django_db(transaction=True)


def view_oid(name: str) -> int | None:
    with connections["default"].cursor() as cur:
        cur.execute("SELECT to_regclass(%s)::oid", [f"absurd.{name}"])
        row = t.cast("tuple[int | None]", cur.fetchone())
        return row[0]


def list_view_names() -> list[str]:
    with connections["default"].cursor() as cur:
        cur.execute(
            "SELECT viewname FROM pg_views WHERE schemaname = 'absurd' ORDER BY 1"
        )
        return [row[0] for row in cur.fetchall()]


def test_rebuild_views_builds_all_five() -> None:
    rebuild_views("default")
    assert list_view_names() == [
        "checkpoints_view",
        "events_view",
        "runs_view",
        "tasks_view",
        "waits_view",
    ]


def test_read_path_does_no_ddl() -> None:
    rebuild_views("default")
    spec = next(s for s in ADMIN_ENTITY_SPECS if s.name == "tasks")
    before = view_oid(spec.view_name)
    task_model: t.Any = build_admin_model(spec)
    list(task_model.objects.all())
    list(task_model.objects.filter(state="completed"))
    task_model.objects.exists()
    task_model.objects.aggregate(models.Count("natural_key"))
    assert view_oid(spec.view_name) == before


@pytest.mark.django_db(transaction=True)
def test_migrate_provisions_declared_queues_and_views(
    django_db_blocker: DjangoDbBlocker,
) -> None:
    # `migrate` fires post_migrate → sync_queues: declared queues created + views
    # built, reported on stdout in Django's migrate style.
    buf = StringIO()
    flush_absurd_state(drop_schema=True)  # unprovisioned, schema intact
    with django_db_blocker.unblock():
        call_command("migrate", verbosity=1, stdout=buf)
    assert buf.getvalue() == (
        "Operations to perform:\n"
        "  Apply all migrations: admin, auth, contenttypes, django_absurd, sessions, "
        "tests\n"
        "Running migrations:\n"
        "  No migrations to apply.\n"
        "Provisioning Absurd queues (default):\n"
        "  Created 'default'\n"
        "  Created 'other'\n"
        "  Created 'reports'\n"
    )
    assert list_view_names() == [
        "checkpoints_view",
        "events_view",
        "runs_view",
        "tasks_view",
        "waits_view",
    ]
    assert list(
        Queue.objects.order_by("queue_name").values_list("queue_name", flat=True)
    ) == ["default", "other", "reports"]
    task_cls: t.Any = build_admin_model(
        next(s for s in ADMIN_ENTITY_SPECS if s.name == "tasks")
    )
    assert list(task_cls.objects.all()) == []


@pytest.mark.django_db(transaction=True)
def test_provision_skips_when_schema_absent(
    django_db_blocker: DjangoDbBlocker,
) -> None:
    # post_migrate: best-effort; missing schema swallowed, not raised
    with utils.hide_absurd_schema():
        config: AppConfig = apps.get_app_config("django_absurd")
        provision_queues_after_migrate(config)


def test_sync_command_rebuilds_views_with_new_queue() -> None:
    task_model: t.Any = build_admin_model(
        next(s for s in ADMIN_ENTITY_SPECS if s.name == "tasks")
    )
    tasks.add.using(queue_name="other").enqueue(1, 1)
    utils.start_worker_until_done(
        lambda: task_model.objects.filter(queue="other").exists(), queue="other"
    )
    qs = task_model.objects.values_list("queue", flat=True)
    assert list(qs) == ["other"]


def test_dropped_queue_read_raises_typed_error() -> None:
    rebuild_views("default")
    with connections["default"].cursor() as cur:
        cur.execute("DROP VIEW IF EXISTS absurd.tasks_view")
    task_model: t.Any = build_admin_model(
        next(s for s in ADMIN_ENTITY_SPECS if s.name == "tasks")
    )
    with pytest.raises(ViewNotProvisionedError):
        list(task_model.objects.all())
    with pytest.raises(ViewNotProvisionedError):
        task_model.objects.count()
    with pytest.raises(ViewNotProvisionedError):
        task_model.objects.exists()
    with pytest.raises(ViewNotProvisionedError):
        task_model.objects.aggregate(models.Count("natural_key"))
    call_command("absurd_sync_queues")  # rebuild the view this test dropped
    list(task_model.objects.all())
