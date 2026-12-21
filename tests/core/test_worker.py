import asyncio
import contextlib
import logging
import os
import re
import signal
import threading
import time

import psycopg.errors
import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command, load_command_class
from django.core.management.base import CommandError
from django.db import connection
from django.tasks import task
from pytest_django import Settings

from django_absurd.backends import AbsurdBackend, get_absurd_backends
from django_absurd.exceptions import (
    DjangoAbsurdError,
    MultipleBackendsConfiguredError,
    QueueNotDeclaredError,
    QueueNotProvisionedError,
    SchemaNotInstalledError,
)
from django_absurd.models import Queue
from django_absurd.queues import get_absurd_client
from django_absurd.test import AbsurdTestRuntime
from django_absurd.worker import (
    WorkerOptions,
    aworker_client,
    drain_queue,
    run_blocking_worker,
    run_worker,
)
from tests import atasks, tasks, utils
from tests.jobs import record_from_jobs

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("_isolate_queues"),
]


def backend() -> AbsurdBackend:
    backends = get_absurd_backends()
    return backends["default"]


def test_worker_client_uses_dedicated_connection() -> None:
    call_command("absurd_sync_queues")

    async def _enter() -> list[str]:
        async with aworker_client(backend(), "default") as client:
            return sorted(await client.list_queues())

    assert asyncio.run(_enter()) == ["default", "other", "reports"]


@pytest.mark.django_db(databases=["default", "sqlite"], transaction=True)
def test_worker_client_rejects_non_psycopg3(settings: Settings) -> None:
    settings.TASKS = {
        "default": {
            "BACKEND": "django_absurd.backends.AbsurdBackend",
            "QUEUES": ["default"],
            "OPTIONS": {"DATABASE": "sqlite"},
        }
    }
    with pytest.raises(CommandError, match="psycopg"):
        call_command("absurd_worker", queue="default")


def test_worker_client_absent_schema_errors() -> None:
    async def _enter() -> None:
        # Entering is what raises, so the entry is the whole body — a statement after it
        # would never run.
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(aworker_client(backend(), "default"))

    with (
        utils.hide_absurd_schema(),
        pytest.raises(
            SchemaNotInstalledError,
            match=r"^Absurd schema is not installed\. Run: manage\.py migrate$",
        ),
    ):
        asyncio.run(_enter())


def test_end_to_end_executes_and_records_result(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    result = tasks.make_group.enqueue("alpha")
    utils.run_absurd_worker()
    assert list(Group.objects.values_list("name", flat=True)) == ["alpha"]
    snap = dj_absurd.get_result(result.id)
    assert snap.state == "completed"
    assert snap.result == "alpha"


def test_failing_task_records_failure(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    result = tasks.boom.enqueue()
    utils.run_absurd_worker()
    snap = dj_absurd.get_result(result.id)
    assert snap.state == "failed"


def test_takes_context_attempt_is_one_on_first_run(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    dj_absurd.sync_queues()
    result = tasks.report_attempt.enqueue()
    utils.run_absurd_worker()
    snap = dj_absurd.get_result(result.id)
    assert snap.result == 1


def test_takes_context_task_result_carries_real_args(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    dj_absurd.sync_queues()
    result = tasks.report_args.enqueue("x", "y")
    utils.run_absurd_worker()
    snap = dj_absurd.get_result(result.id)
    assert snap.result == ["x", "y"]


def test_using_queue_name_routes_to_worker_queue() -> None:
    call_command("absurd_sync_queues")
    tasks.routed.using(queue_name="default").enqueue()
    utils.run_absurd_worker()
    assert list(Group.objects.values_list("name", flat=True)) == ["routed"]


def test_handler_logs_task_outcome(caplog: pytest.LogCaptureFixture) -> None:
    call_command("absurd_sync_queues")
    result = tasks.make_group.enqueue("logged")
    with caplog.at_level(logging.INFO, logger="django_absurd"):
        utils.run_absurd_worker()
    task_id = result.id.rsplit(":", 1)[-1]
    # duration is real monotonic elapsed time, which no clock freeze reaches.
    assert [
        re.sub(r"duration=\d+\.\d{3}$", "duration=<elapsed>", r.getMessage())
        for r in caplog.records
        if r.name == "django_absurd.hooks"
    ] == [
        (
            f'task started: name="tests.tasks.make_group" task_id="{task_id}" '
            "attempt=1 max_attempts=5"
        ),
        (
            f'task completed: name="tests.tasks.make_group" task_id="{task_id}" '
            "attempt=1 max_attempts=5 duration=<elapsed>"
        ),
    ]


def test_unregistered_name_defers_not_crashes(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    spawn = get_absurd_client("default").spawn(
        "not.a.real.task", {"args": [], "kwargs": {}}, queue="default"
    )
    utils.run_absurd_worker()
    snap = dj_absurd.get_result(spawn["task_id"])
    assert snap.state == "sleeping"


def test_task_outside_tasks_py_runs(dj_absurd: AbsurdTestRuntime) -> None:
    # record_from_jobs is in tests/jobs.py, NOT tests/tasks.py — the old scan would
    # never find it (it would defer forever). Lazy resolution runs it by module_path.
    dj_absurd.sync_queues()
    result = record_from_jobs.enqueue("from-jobs")
    utils.run_absurd_worker()
    assert list(Group.objects.values_list("name", flat=True)) == ["from-jobs"]
    snap = dj_absurd.get_result(result.id)
    assert snap.result == "from-jobs"


def test_queue_defaults_to_default(
    capsys: pytest.CaptureFixture[str], dj_absurd: AbsurdTestRuntime, settings: Settings
) -> None:
    settings.TASKS = {
        "default": {
            "BACKEND": "django_absurd.backends.AbsurdBackend",
            "QUEUES": ["default"],
        }
    }
    dj_absurd.sync_queues()  # _isolate_queues dropped the catalog on the way in
    tasks.make_group.enqueue("dflt")
    utils.start_worker_until_done(  # no --queue -> "default"
        lambda: Group.objects.filter(name="dflt").exists()
    )
    out = capsys.readouterr().out
    assert out == (
        "🐘 Started worker on queue 'default'.\n"
        "🐘 Stop requested on queue 'default'; finishing in-flight tasks.\n"
        "🐘 Stopped worker on queue 'default'.\n"
    )
    assert list(Group.objects.values_list("name", flat=True)) == ["dflt"]


def test_unknown_queue_errors_listing_valid(settings: Settings) -> None:
    with pytest.raises(CommandError) as exc:
        call_command("absurd_worker", queue="nope")
    assert str(exc.value) == (
        "Queue 'nope' is not declared for backend 'default'. Valid queues: default, "
        "other, reports. Add it to the QUEUES list in your TASKS backend settings."
    )


def test_worker_rejects_alias_flag(settings: Settings) -> None:
    with pytest.raises(CommandError):
        call_command("absurd_worker", "--alias", "default")


def test_worker_uses_single_backend_at_nondefault_alias(
    capsys: pytest.CaptureFixture[str], dj_absurd: AbsurdTestRuntime, settings: Settings
) -> None:
    settings.TASKS = {
        "myabsurd": {
            "BACKEND": "django_absurd.backends.AbsurdBackend",
            "QUEUES": ["default"],
        }
    }
    dj_absurd.sync_queues()  # _isolate_queues dropped the catalog on the way in
    utils.start_worker()
    assert capsys.readouterr().out == (
        "🐘 Started worker on queue 'default'.\n"
        "🐘 Stop requested on queue 'default'; finishing in-flight tasks.\n"
        "🐘 Stopped worker on queue 'default'.\n"
    )


def test_worker_no_backend_errors(settings: Settings) -> None:
    settings.TASKS = {
        "default": {"BACKEND": "django.tasks.backends.dummy.DummyBackend"}
    }
    with pytest.raises(
        CommandError,
        match=(
            r"No Absurd backend configured\. Add a "
            r"django_absurd\.backends\.AbsurdBackend entry to TASKS\."
        ),
    ):
        call_command("absurd_worker")


def test_worker_multiple_backends_errors(settings: Settings) -> None:
    # absurd.E004 is a system check, not a runtime guard, so a command run with
    # two Absurd backends still reaches resolve_backend's defensive branch.
    settings.TASKS = {
        "a": {
            "BACKEND": "django_absurd.backends.AbsurdBackend",
            "QUEUES": ["default"],
        },
        "b": {
            "BACKEND": "django_absurd.backends.AbsurdBackend",
            "QUEUES": ["default"],
        },
    }
    with pytest.raises(CommandError) as exc:
        call_command("absurd_worker")
    assert str(exc.value) == (
        "django-absurd supports one Absurd backend per project; "
        "configure exactly one AbsurdBackend in TASKS."
    )
    assert isinstance(exc.value.__cause__, MultipleBackendsConfiguredError)


def test_command_parses_all_flags_with_defaults() -> None:
    cmd = load_command_class("django_absurd", "absurd_worker")
    parser = cmd.create_parser("manage.py", "absurd_worker")
    opts = vars(parser.parse_args([]))
    assert opts == {
        "verbosity": 1,
        "settings": None,
        "pythonpath": None,
        "traceback": False,
        "no_color": False,
        "force_color": False,
        "skip_checks": False,
        "queue": "default",
        "concurrency": 1,
        "claim_timeout": 120,
        "poll_interval": 0.25,
        "batch_size": None,
        "worker_id": None,
        "beat": False,
    }


def test_command_runs_task_end_to_end(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    result = tasks.make_group.enqueue("via-command")
    utils.start_worker_until_done(
        lambda: Group.objects.filter(name="via-command").exists(), queue="default"
    )
    assert list(Group.objects.values_list("name", flat=True)) == ["via-command"]
    snap = dj_absurd.get_result(result.id)
    assert snap.state == "completed"


def test_worker_refuses_an_unprovisioned_queue(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # _isolate_queues dropped the catalog and nothing at boot puts it back, so the
    # worker must refuse before it announces itself rather than reach the claim loop.
    with connection.cursor() as cur:
        cur.execute(
            "drop view if exists absurd.tasks_view, absurd.runs_view, "
            "absurd.checkpoints_view, absurd.waits_view, absurd.events_view cascade"
        )
    with pytest.raises(CommandError) as exc:
        utils.start_worker(queue="default")
    assert str(exc.value) == (
        "Queue 'default' is declared but its Absurd table is not provisioned. "
        "Run: manage.py absurd_sync_queues"
    )
    assert capsys.readouterr().out == ""
    assert Queue.objects.filter(queue_name="default").exists() is False
    with connection.cursor() as cur:
        cur.execute("select count(*) from pg_views where schemaname = 'absurd'")
        assert cur.fetchone() == (0,)


@pytest.mark.parametrize(
    ("entrypoint", "expected_error"),
    [
        ("command", CommandError),
        ("function", QueueNotProvisionedError),
    ],
)
def test_a_half_provisioned_queue_is_refused(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    entrypoint: str,
    expected_error: type[Exception],
) -> None:
    # The catalog row outlives its tables, so the catalog guard reads the queue as
    # provisioned and the table probe beside it is what refuses. Nothing may announce a
    # start first: under `restart: on-failure` that line is all an operator sees, and it
    # would be describing a worker that never claimed anything.
    call_command("absurd_sync_queues")
    capsys.readouterr()  # drop the sync report; the worker's own output is the subject
    with connection.cursor() as cur:
        cur.execute(
            "drop table absurd.t_default, absurd.r_default, absurd.c_default, "
            "absurd.e_default, absurd.w_default cascade"
        )

    def consume_the_queue() -> None:
        if entrypoint == "command":
            call_command("absurd_worker", queue="default")
        else:
            drain_queue("default")

    with (
        caplog.at_level(logging.INFO, logger="django_absurd"),
        pytest.raises(expected_error) as exc,
    ):
        consume_the_queue()
    assert str(exc.value) == (
        "Queue 'default' is declared but its Absurd table is not provisioned. "
        "Run: manage.py absurd_sync_queues"
    )
    assert capsys.readouterr().out == ""
    assert [
        r.getMessage() for r in caplog.records if r.name == "django_absurd.worker"
    ] == []
    assert Queue.objects.filter(queue_name="default").exists() is True


def test_worker_translates_a_queue_dropped_under_a_running_worker(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # What the boot probe cannot answer, and the only event left for run_worker's own
    # translation: the tables were there at boot and gone by the next claim. This worker
    # really did start, so it says so, and the failure still names the repair command.
    call_command("absurd_sync_queues")
    capsys.readouterr()  # drop the sync report; the worker's own output is the subject

    def drop_the_queue_tables() -> bool:
        # IF EXISTS because the predicate is polled: the drop lands once and every later
        # call has to be a harmless no-op, not an exception on a watcher thread.
        with connection.cursor() as cur:
            cur.execute(
                "drop table if exists absurd.t_default, absurd.r_default, "
                "absurd.c_default, absurd.e_default, absurd.w_default cascade"
            )
        return False

    with pytest.raises(CommandError) as exc:
        utils.start_worker_until_done(drop_the_queue_tables, queue="default")
    assert str(exc.value) == (
        "Queue 'default' is declared but its Absurd table is not provisioned. "
        "Run: manage.py absurd_sync_queues"
    )
    assert capsys.readouterr().out == "🐘 Started worker on queue 'default'.\n"


@task(queue_name="default")
def drop_its_own_queue_tables() -> None:
    """Take the queue's tables away from under the drain that is running this."""
    with connection.cursor() as cur:
        cur.execute(
            "drop table if exists absurd.t_default, absurd.r_default, "
            "absurd.c_default, absurd.e_default, absurd.w_default cascade"
        )


def test_drain_translates_a_queue_dropped_under_a_running_drain() -> None:
    # The drain's half of the same backstop: its claim found the tables and its
    # bookkeeping no longer does, which no boot probe could have known.
    call_command("absurd_sync_queues")
    drop_its_own_queue_tables.enqueue()
    with pytest.raises(QueueNotProvisionedError) as exc:
        drain_queue("default")
    assert str(exc.value) == (
        "Queue 'default' is declared but its Absurd table is not provisioned. "
        "Run: manage.py absurd_sync_queues"
    )


def test_worker_command_schema_absent_errors_migrate() -> None:
    # The provision_backend error translation errors before ever
    # reaching the blocking worker loop. Driven through the live-worker helper: a
    # command that fails this early installs no signal handler, so the stop signal
    # that helper exists to send must never go out — pytest installs no SIGTERM
    # handler of its own, so a stray kill would hit Python's default (SIG_DFL) and
    # take the session down with it.
    with utils.hide_absurd_schema(), pytest.raises(CommandError) as excinfo:
        utils.start_worker(queue="default")
    assert (
        str(excinfo.value) == "Absurd schema is not installed. Run: manage.py migrate"
    )


def test_start_worker_drains_concurrently() -> None:
    call_command("absurd_sync_queues")
    for i in range(5):
        tasks.make_group.enqueue(f"g{i}")

    utils.run_absurd_worker()
    assert sorted(Group.objects.values_list("name", flat=True)) == [
        "g0",
        "g1",
        "g2",
        "g3",
        "g4",
    ]


def test_async_task_runs_end_to_end(dj_absurd: AbsurdTestRuntime) -> None:
    dj_absurd.sync_queues()
    r = atasks.aecho.enqueue("hi-async")
    utils.run_absurd_worker()
    snap = dj_absurd.get_result(r.id)
    assert snap.state == "completed"
    assert snap.result == "hi-async"


def test_blocking_worker_drains_then_stops() -> None:
    # Exercises the blocking (live-worker) path deterministically — no sleeps:
    # the stopper awaits each task to a terminal state (SDK await_task_result),
    # THEN sets the stop event the worker loop polls.
    # run_blocking_worker returns once stopped.
    call_command("absurd_sync_queues")
    results = [tasks.make_group.enqueue(f"blk-{i}") for i in range(3)]
    task_ids = [r.id.rsplit(":", 1)[-1] for r in results]

    async def drive() -> None:
        stop = asyncio.Event()
        async with aworker_client(backend(), "default") as client:

            async def stopper() -> None:
                for tid in task_ids:
                    await client.await_task_result(tid)
                stop.set()

            await asyncio.gather(
                run_blocking_worker(client, WorkerOptions(concurrency=2), stop=stop),
                stopper(),
            )

    asyncio.run(drive())
    assert sorted(Group.objects.values_list("name", flat=True)) == [
        "blk-0",
        "blk-1",
        "blk-2",
    ]


@pytest.mark.parametrize(
    ("entrypoint", "expected_error"),
    [("command", CommandError), ("function", QueueNotDeclaredError)],
)
def test_undeclared_queue_is_rejected(
    entrypoint: str, expected_error: type[Exception]
) -> None:
    # Same rule, two enforcing entrypoints, two vocabularies: the management command
    # raises CommandError, drain_queue raises the package's own QueueNotDeclaredError.
    def invoke() -> None:
        if entrypoint == "command":
            call_command("absurd_worker", queue="nope")
        else:
            drain_queue("nope")

    with pytest.raises(expected_error) as exc:
        invoke()
    message = str(exc.value)
    expected = (
        "Queue 'nope' is not declared for backend 'default'. "
        "Valid queues: default, other, reports. "
        "Add it to the QUEUES list in your TASKS backend settings."
    )
    assert message == expected


def test_undeclared_queue_error_is_also_a_django_absurd_error() -> None:
    # QueueNotDeclaredError is a DjangoAbsurdError: the base catches it too, pinning
    # the base's purpose (a caller can catch the package's typed errors generically).
    with pytest.raises(DjangoAbsurdError):
        drain_queue("nope")


def test_drain_queue_on_an_unprovisioned_queue_errors_sync_queues() -> None:
    # Declared but never provisioned (no absurd_sync_queues, and _isolate_queues
    # dropped every queue's tables): drain_queue does not provision, so the missing
    # table surfaces as the curated error naming the command that fixes it.
    with pytest.raises(QueueNotProvisionedError) as exc:
        drain_queue("default")

    assert str(exc.value) == (
        "Queue 'default' is declared but its Absurd table is not provisioned. "
        "Run: manage.py absurd_sync_queues"
    )


@pytest.mark.parametrize("entrypoint", ["command", "function"])
def test_an_unrelated_missing_relation_is_not_relabelled(entrypoint: str) -> None:
    """A missing relation that is NOT one of this queue's own Absurd tables surfaces as
    itself, on the live worker and the in-process drain alike. Relabeling it "run
    absurd_sync_queues" would send the reader to the wrong door, and dropping the cause
    would hide which relation is actually missing.

    Driven the way it happens in production: an audit trigger on a queue table whose
    target relation is gone. A plpgsql body carries no dependency on the tables it
    names, so nothing blocks the drop and the failure lands when the trigger next fires
    — from inside the claim, which is where both entry points translate.
    """

    def consume_the_queue() -> None:
        if entrypoint == "command":
            call_command("absurd_worker", queue="default")
        else:
            drain_queue("default")

    call_command("absurd_sync_queues")
    tasks.add.enqueue(2, 3)
    try:
        with connection.cursor() as cur:
            cur.execute(
                "create or replace function absurd.record_audit_probe() "
                "returns trigger language plpgsql as $$ begin "
                "insert into absurd.audit_probe (run_id) values (new.run_id); "
                "return new; end; $$"
            )
            cur.execute(
                "create trigger audit_probe_after_claim after update "
                "on absurd.r_default for each row "
                "execute function absurd.record_audit_probe()"
            )

        with pytest.raises(psycopg.errors.UndefinedTable) as undefined:
            consume_the_queue()

        assert (
            undefined.value.diag.message_primary
            == 'relation "absurd.audit_probe" does not exist'
        )
    finally:
        # cascade takes the trigger with it; `if exists` keeps the cleanup honest even
        # if the trigger DDL above is what failed.
        with connection.cursor() as cur:
            cur.execute("drop function if exists absurd.record_audit_probe() cascade")


def test_non_task_name_defers_not_crashes(dj_absurd: AbsurdTestRuntime) -> None:
    # A name that IMPORTS but is not a Task (asleep is the asyncio.sleep alias
    # in atasks) -> LazyTaskRegistry resolves it, sees it's not a Task, defers
    # (state not failed).
    dj_absurd.sync_queues()
    spawn = get_absurd_client("default").spawn(
        "tests.atasks.asleep", {"args": [], "kwargs": {}}, queue="default"
    )
    utils.run_absurd_worker()
    snap = dj_absurd.get_result(spawn["task_id"])
    assert snap.state == "sleeping"


STOP_REQUESTED_LOG = "worker stop requested: finishing in-flight tasks"

TASK_STARTED: dict[str, threading.Event] = {}
RELEASE_GATE: dict[str, threading.Event] = {}


@task(queue_name="default")
async def wait_for_release(name: str) -> None:
    """Announce it started, then park on a `threading.Event` a signal-sending OS
    thread can set — an `asyncio.Event` would not be thread-safe to set from there."""
    TASK_STARTED[name].set()
    await asyncio.to_thread(RELEASE_GATE[name].wait)


def test_worker_command_reports_the_stop_request_on_both_channels(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    dj_absurd: AbsurdTestRuntime,
) -> None:
    dj_absurd.sync_queues()
    with caplog.at_level(logging.INFO, logger="django_absurd"):
        utils.start_worker(queue="default")

    assert capsys.readouterr().out == (
        "🐘 Started worker on queue 'default'.\n"
        "🐘 Stop requested on queue 'default'; finishing in-flight tasks.\n"
        "🐘 Stopped worker on queue 'default'.\n"
    )
    messages = [
        r.getMessage() for r in caplog.records if r.name == "django_absurd.worker"
    ]
    assert messages == [
        (
            'worker started: alias="default" queue="default" database="default"'
            " concurrency=1"
        ),
        STOP_REQUESTED_LOG,
        'worker stopped: alias="default" queue="default" database="default"',
    ]


def test_worker_command_logs_the_stop_request_again_on_a_second_signal(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    dj_absurd: AbsurdTestRuntime,
) -> None:
    # A held task keeps the worker mid-shutdown (looping never re-checked, handler
    # still installed) long enough to deliver a SECOND signal deterministically —
    # gated on the first stop-requested log line landing, never on a sleep — and
    # proves the operator's second Ctrl-C gets answered too, not swallowed.
    dj_absurd.sync_queues()
    TASK_STARTED["repeat"] = threading.Event()
    RELEASE_GATE["repeat"] = threading.Event()
    wait_for_release.enqueue("repeat")
    previous_handler = signal.getsignal(signal.SIGTERM)

    def count_stop_requested() -> int:
        return sum(
            1
            for r in caplog.records
            if r.name == "django_absurd.worker" and r.getMessage() == STOP_REQUESTED_LOG
        )

    def deliver_two_signals_then_release() -> None:
        assert TASK_STARTED["repeat"].wait(5) is True
        if utils.stop_handler_is_installed(previous_handler):  # pragma: no branch
            os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:  # pragma: no branch
            if count_stop_requested() >= 1:
                break
            time.sleep(0.005)
        if utils.stop_handler_is_installed(previous_handler):  # pragma: no branch
            os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:  # pragma: no branch
            if count_stop_requested() >= 2:
                break
            time.sleep(0.005)
        RELEASE_GATE["repeat"].set()

    killer = threading.Thread(target=deliver_two_signals_then_release, daemon=True)
    with caplog.at_level(logging.INFO, logger="django_absurd"):
        killer.start()
        try:
            call_command("absurd_worker", poll_interval=0.05, queue="default")
        finally:
            killer.join(timeout=5)
            signal.signal(signal.SIGTERM, previous_handler)

    assert count_stop_requested() == 2
    assert capsys.readouterr().out == (
        "🐘 Started worker on queue 'default'.\n"
        "🐘 Stop requested on queue 'default'; finishing in-flight tasks.\n"
        "🐘 Stop requested on queue 'default'; finishing in-flight tasks.\n"
        "🐘 Stopped worker on queue 'default'.\n"
    )


def test_run_worker_without_on_stop_requested_writes_nothing_to_stdout(
    capsys: pytest.CaptureFixture[str], dj_absurd: AbsurdTestRuntime
) -> None:
    # run_worker (the library entrypoint, not the command) is the "default stays
    # silent" case: nothing under django_absurd/ writes to stdout on its own, so a
    # real stop signal through it must produce no output even though the log line
    # still fires.
    dj_absurd.sync_queues()
    previous_handler = signal.getsignal(signal.SIGTERM)

    def fire_sigterm_once_installed() -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:  # pragma: no branch
            if utils.stop_handler_is_installed(previous_handler):
                os.kill(os.getpid(), signal.SIGTERM)
                break
            time.sleep(0.005)

    killer = threading.Thread(target=fire_sigterm_once_installed, daemon=True)
    try:
        killer.start()
        run_worker(backend(), "default", options=WorkerOptions(poll_interval=0.05))
    finally:
        killer.join(timeout=5)
        signal.signal(signal.SIGTERM, previous_handler)

    assert capsys.readouterr().out == ""


def test_worker_client_propagates_a_torn_install() -> None:
    """Schema present, only ``absurd.queues`` gone. Relabelling that as absence names a
    fix that replays no DDL — the migration is already recorded applied — so the advice
    loops instead of resolving anything.
    """
    with connection.cursor() as cursor:
        cursor.execute("alter table absurd.queues rename to queues_hidden")

    async def _enter() -> None:
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(aworker_client(backend(), "default"))

    try:
        with pytest.raises(psycopg.errors.UndefinedTable) as excinfo:
            asyncio.run(_enter())
    finally:
        with connection.cursor() as cursor:
            cursor.execute("alter table absurd.queues_hidden rename to queues")
    assert (
        excinfo.value.diag.message_primary == 'relation "absurd.queues" does not exist'
    )
