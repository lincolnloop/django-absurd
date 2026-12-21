import json
import typing as t

import pytest
from django.contrib.admin.utils import quote
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse, reverse_lazy

from django_absurd import worker
from django_absurd.models import Run
from django_absurd.test import AbsurdTestRuntime
from tests import tasks
from tests.core.test_admin.utils import (
    extract_filter_choices,
    parse_html,
    result_rows,
    seed_mixed,
)

if t.TYPE_CHECKING:
    from bs4 import Tag
    from django.tasks import TaskResult

pytestmark = pytest.mark.django_db(transaction=True)

CHANGELIST = reverse_lazy("admin:django_absurd_run_changelist")


def change_url(pk: str) -> str:
    return reverse("admin:django_absurd_run_change", args=[quote(pk)])


run_model: t.Any = Run


def run_for(result: "TaskResult[t.Any, t.Any]") -> t.Any:
    return run_model.objects.get(task_id=result.id.split(":", 1)[1])


def test_changelist_orders_newest_run_first(
    admin_user: User,
    client: Client,
) -> None:
    # The older run lands on a queue nothing drains, so it never starts: creation
    # order and start order disagree, and only creation order puts `newer` on top.
    older = tasks.add.using(queue_name="other").enqueue(1, 1)
    newer = tasks.add.enqueue(2, 2)
    worker.drain_queue("default")
    client.force_login(admin_user)
    response = client.get(CHANGELIST)
    soup = parse_html(response)
    keys: list[str] = [
        t.cast("Tag", r.select_one(".field-natural_key")).get_text(strip=True)
        for r in result_rows(soup)
    ]
    newer_key = run_for(newer).natural_key
    older_key = run_for(older).natural_key
    assert keys == [newer_key, older_key]


def test_changelist_filtered_to_task(
    admin_user: User,
    client: Client,
) -> None:
    _, failed, _ = seed_mixed()
    client.force_login(admin_user)
    # the natural_key is "<queue>:<task_id>";
    # search by the bare task_id
    task_id = failed.id.split(":", 1)[1]
    response = client.get(CHANGELIST, {"q": task_id})
    soup = parse_html(response)
    rows = result_rows(soup)
    # boom runs with max_attempts=1 → exactly one (failed) run for this task
    assert len(rows) == 1
    assert {
        t.cast("Tag", r.select_one(".field-task_id")).get_text(strip=True) for r in rows
    } == {task_id}
    assert {
        t.cast("Tag", r.select_one(".field-state")).get_text(strip=True) for r in rows
    } == {"failed"}


def test_detail_groups_fields_into_fieldsets(
    admin_user: User,
    client: Client,
) -> None:
    seed_mixed()  # produces runs
    client.force_login(admin_user)
    run_obj = run_model.objects.first()
    response = client.get(change_url(run_obj.natural_key))
    soup = parse_html(response)
    legends = [h.get_text(strip=True) for h in soup.select("h2.fieldset-heading")]
    assert legends == ["Claim", "Timing", "Event", "Result"]


def test_changelist_and_detail_survive_indefinite_available_at(
    admin_user: User,
    client: Client,
    dj_absurd: AbsurdTestRuntime,
) -> None:
    # await_event with no timeout writes Postgres's 'infinity' sentinel into
    # available_at (absurd.await_event, migrations/0001_initial_0_5_0.sql:1729:
    # `v_available_at := coalesce(v_timeout_at, 'infinity'::timestamptz)`).
    # psycopg cannot decode a literal infinity into a Python datetime, so an
    # un-guarded available_at column crashes both the changelist and the detail
    # page with a DataError before anything renders.
    tasks.sawait_event_once.enqueue("admin-infinity-check")
    dj_absurd.drain()  # suspends indefinitely

    client.force_login(admin_user)
    changelist_response = client.get(CHANGELIST)
    assert changelist_response.status_code == 200

    run_obj = run_model.objects.get()
    detail_response = client.get(change_url(run_obj.natural_key))
    assert detail_response.status_code == 200
    soup = parse_html(detail_response)
    available = soup.select_one(".field-available_at .readonly")
    assert available is not None
    assert available.get_text(strip=True) == "-"


def test_detail_shows_failure_reason(
    admin_user: User,
    client: Client,
) -> None:
    seed_mixed()
    client.force_login(admin_user)
    client.get(CHANGELIST)  # prime the runs view
    run_obj = run_model.objects.filter(queue="default", state="failed").first()
    response = client.get(change_url(run_obj.natural_key))
    soup = parse_html(response)
    failure = soup.select_one(".field-failure_reason .readonly")
    assert failure is not None
    failure_reason = json.loads(failure.get_text())
    # The traceback embeds install paths and version-specific carets; only its last
    # line is the same on every machine.
    assert {
        **failure_reason,
        "traceback": failure_reason["traceback"].splitlines()[-1],
    } == {"name": "ValueError", "message": "boom", "traceback": "ValueError: boom"}


def test_state_filter_lists_all_states_with_no_rows(
    admin_user: User, client: Client
) -> None:
    client.force_login(admin_user)
    resp = client.get(CHANGELIST)
    soup = parse_html(resp)
    assert extract_filter_choices(soup, "state") == {
        "pending",
        "running",
        "sleeping",
        "completed",
        "failed",
        "cancelled",
    }
