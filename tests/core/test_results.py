import asyncio
import datetime as dt
import uuid

import pytest
from absurd_sdk import JsonValue
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import connections, transaction
from django.tasks import TaskResultStatus
from django.tasks.exceptions import TaskResultDoesNotExist

from django_absurd import absurd_params
from django_absurd.backends import AbsurdBackend, get_absurd_backends
from django_absurd.queues import get_absurd_client
from django_absurd.test import AbsurdTestRuntime
from tests import tasks
from tests.models import Payload

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("_isolate_queues"),
]


def backend() -> AbsurdBackend:
    return get_absurd_backends()["default"]


def test_get_result_pending(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    instant = dt.datetime(2026, 3, 1, 12, tzinfo=dt.UTC)
    with dj_absurd.freeze_time(instant):
        r = tasks.add.enqueue(2, 3)
    got = backend().get_result(r.id)
    assert got.id == r.id
    assert got.status == TaskResultStatus.READY
    assert got.args == [2, 3]
    assert got.kwargs == {}
    assert got.enqueued_at == instant
    assert got.started_at is None
    assert got.finished_at is None
    assert got.last_attempted_at is None
    assert got.worker_ids == []
    assert got.task.module_path == "tests.tasks.add"


def test_get_result_successful(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    instant = dt.datetime(2026, 3, 1, 12, tzinfo=dt.UTC)
    with dj_absurd.freeze_time(instant):
        r = tasks.add.enqueue(2, 3)
        assert [run.state for run in dj_absurd.drain()] == ["completed"]
    got = backend().get_result(r.id)
    assert got.status == TaskResultStatus.SUCCESSFUL
    assert got.return_value == 5
    assert got.enqueued_at == instant
    assert got.started_at == instant
    assert got.finished_at == instant
    assert got.last_attempted_at == instant
    assert got.worker_ids == ["worker"]


def test_get_result_suspended_on_indefinite_await_event(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    dj_absurd.sync_queues()
    r = tasks.sawait_event_once.enqueue("get-result-infinity-check")
    assert [run.state for run in dj_absurd.drain()] == ["sleeping"]
    got = backend().get_result(r.id)
    assert got.status == TaskResultStatus.RUNNING


def test_refresh_round_trip(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    r = tasks.add.enqueue(2, 3)
    assert r.status == TaskResultStatus.READY  # prior to running
    assert [run.state for run in dj_absurd.drain()] == ["completed"]
    r.refresh()
    assert r.status == TaskResultStatus.SUCCESSFUL
    assert r.return_value == 5


def test_get_result_failed_has_errors(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    r = absurd_params(max_attempts=1).bind(tasks.boom).enqueue()
    assert [run.state for run in dj_absurd.drain()] == ["failed"]
    got = backend().get_result(r.id)
    assert got.status == TaskResultStatus.FAILED
    assert len(got.errors) == 1
    # The traceback embeds install paths and version-specific carets; its last line
    # is the only part that is the same on every machine.
    assert got.errors[0].traceback.splitlines()[-1] == "ValueError: boom"


# Absurd records only the exception's bare class name ("ValueError"), and Django
# imports exception_class_path, so a failure read back cannot name its class.
@pytest.mark.xfail(raises=ImportError, strict=True)
def test_get_result_error_resolves_its_exception_class(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    dj_absurd.sync_queues()
    r = absurd_params(max_attempts=1).bind(tasks.boom).enqueue()
    dj_absurd.drain()
    assert backend().get_result(r.id).errors[0].exception_class is ValueError


def test_via_task_get_result() -> None:
    call_command("absurd_sync_queues")
    r = tasks.add.enqueue(2, 3)
    got = tasks.add.get_result(r.id)  # public path; must not raise TaskResultMismatch
    assert got.id == r.id


def test_unknown_id_raises_does_not_exist() -> None:
    call_command("absurd_sync_queues")
    with pytest.raises(TaskResultDoesNotExist):
        backend().get_result(f"default:{uuid.uuid4()}")


def test_malformed_id_raises_does_not_exist() -> None:
    call_command("absurd_sync_queues")
    with pytest.raises(TaskResultDoesNotExist):
        backend().get_result("nocolon")


def test_get_result_inside_atomic_does_not_poison_txn() -> None:
    call_command("absurd_sync_queues")
    with connections["default"].cursor() as cur:
        cur.execute("DROP TABLE absurd.t_other CASCADE")
    with transaction.atomic():
        with pytest.raises(TaskResultDoesNotExist):
            backend().get_result(f"other:{uuid.uuid4()}")
        # savepoint rolled back on ProgrammingError; outer transaction still usable
        assert get_absurd_client().list_queues() == ["default", "other", "reports"]


def test_removed_task_raises_improperly_configured() -> None:
    call_command("absurd_sync_queues")
    # spawn a row whose task_name does not import
    spawn = get_absurd_client().spawn(
        "tests.tasks.does_not_exist", {"args": [], "kwargs": {}}, queue="default"
    )
    rid = f"default:{spawn['task_id']}"
    with pytest.raises(ImproperlyConfigured):
        backend().get_result(rid)


def test_injection_in_queue_segment_is_safe() -> None:
    call_command("absurd_sync_queues")
    evil = 'default"; drop table absurd.queues; --'
    with pytest.raises(TaskResultDoesNotExist):
        backend().get_result(f"{evil}:{uuid.uuid4()}")
    # the queues table still exists
    assert get_absurd_client().list_queues() == ["default", "other", "reports"]


def test_aget_result_matches_get_result() -> None:
    call_command("absurd_sync_queues")
    r = tasks.add.enqueue(2, 3)
    got = asyncio.run(backend().aget_result(r.id))
    assert got.id == r.id
    assert got.status == TaskResultStatus.READY


def test_get_result_does_not_poison_jsonfield_reads() -> None:
    # get_result must not register a connection-scoped jsonb decoder: a later
    # ORM JSONField read on the same connection would then receive an
    # already-decoded dict and raise TypeError in json.loads.
    #
    # Start from a fresh psycopg connection with no prior loader registrations.
    conn = connections["default"]
    conn.close()
    # Provision a queue and spawn a task via raw SQL, bypassing build_absurd_client.
    with conn.cursor() as cursor:
        cursor.execute("SELECT absurd.create_queue(%s)", ["default"])
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT (absurd.spawn_task(%s, %s, %s::jsonb)).task_id",
            ["default", "tests.tasks.add", '{"args": [2, 3], "kwargs": {}}'],
        )
        task_id = cursor.fetchone()[0]
    result_id = f"default:{task_id}"
    # Verify JSONField reads work on the fresh connection BEFORE get_result.
    payload = Payload.objects.create(data={"key": "value", "n": 42})
    loaded = Payload.objects.get(pk=payload.pk)
    assert loaded.data == {"key": "value", "n": 42}
    # Call get_result; with the old connection-scoped loader this would poison
    # the Django connection so the assertion below would raise TypeError.
    backend().get_result(result_id)
    # JSONField reads must still succeed on the same connection after get_result.
    loaded_after = Payload.objects.get(pk=payload.pk)
    assert loaded_after.data == {"key": "value", "n": 42}


def test_enqueue_does_not_poison_jsonfield_reads() -> None:
    # Regression: build_absurd_client previously registered the jsonb loader at
    # connection scope, so enqueue() (which calls build_absurd_client) poisoned the
    # shared Django connection. A JSONField read on the same connection after any
    # enqueue call would raise TypeError. This test fails pre-fix.
    call_command("absurd_sync_queues")
    tasks.add.enqueue(1, 2)
    payload = Payload.objects.create(data={"key": "value", "n": 99})
    loaded = Payload.objects.get(pk=payload.pk)
    assert loaded.data == {"key": "value", "n": 99}


@pytest.mark.parametrize(
    "value",
    [
        None,
        0,
        False,
        "",
        [],
        {},
        {"nested": [1, 2, {"a": None, "b": "ünïçødé"}]},
    ],
)
def test_echo_return_value_round_trips(
    dj_absurd: AbsurdTestRuntime, value: JsonValue
) -> None:
    dj_absurd.sync_queues()
    r = tasks.echo.enqueue(value)
    assert [run.result for run in dj_absurd.drain()] == [value]
    got = backend().get_result(r.id)
    assert got.status == TaskResultStatus.SUCCESSFUL
    assert got.return_value == value


def test_echo_args_round_trip(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    nested = {"items": [1, None, False, "ünïçødé"], "sub": {"x": 0}}
    r = tasks.echo.enqueue(nested)
    assert [run.result for run in dj_absurd.drain()] == [nested]
    got = backend().get_result(r.id)
    assert got.status == TaskResultStatus.SUCCESSFUL
    assert got.return_value == nested


def test_echo_kwargs_round_trip(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    r = tasks.echo.using(queue_name="default").enqueue(value={"k": [True, None, 42]})
    assert [run.result for run in dj_absurd.drain()] == [{"k": [True, None, 42]}]
    got = backend().get_result(r.id)
    assert got.status == TaskResultStatus.SUCCESSFUL
    assert got.return_value == {"k": [True, None, 42]}


def test_non_json_serializable_arg_rejected_at_enqueue() -> None:
    # datetime is not JSON-serializable; the backend must reject it at enqueue
    # time rather than silently producing a broken task row.
    call_command("absurd_sync_queues")
    with pytest.raises((TypeError, ValueError)):
        tasks.echo.enqueue(dt.datetime.now(tz=dt.UTC))
