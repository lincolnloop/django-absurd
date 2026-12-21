import logging
import pathlib
import re

import pytest
from absurd_sdk import RetryStrategy
from django.tasks import TaskResultStatus, task_backends
from django.tasks.signals import task_finished, task_started

from django_absurd import params as params_module
from django_absurd.backends import AbsurdBackend
from django_absurd.test import AbsurdTestRuntime
from tests import tasks, utils

pytestmark = pytest.mark.django_db(transaction=True)


def test_only_the_terminal_attempt_reports_a_failure(
    caplog: pytest.LogCaptureFixture, dj_absurd: AbsurdTestRuntime
) -> None:
    finished = utils.RecordingReceiver()
    started = utils.RecordingReceiver()
    two_attempts = params_module.absurd_params(max_attempts=2).bind(tasks.boom)
    caplog.set_level(logging.DEBUG, logger="django.tasks")
    with (
        utils.connect_receiver(task_started, started, sender=AbsurdBackend),
        utils.connect_receiver(task_finished, finished, sender=AbsurdBackend),
        dj_absurd.freeze_time(),
    ):
        two_attempts.enqueue()
        # Default retry strategy is kind 'none' -> delay 0, so both attempts are
        # claimable inside one drain; no clock movement needed.
        dj_absurd.drain()

    failed = finished.results[0]
    assert [r.id for r in started.results] == [failed.id, failed.id]
    assert [r.status for r in finished.results] == [TaskResultStatus.FAILED]
    assert [error.exception_class_path for error in failed.errors] == [
        "builtins.ValueError"
    ]

    records = [r for r in caplog.records if r.name == "django.tasks"]
    assert [(r.levelname, r.getMessage()) for r in records] == [
        (
            "DEBUG",
            f"Task id={failed.id} path=tests.tasks.boom enqueued backend=default",
        ),
        ("INFO", f"Task id={failed.id} path=tests.tasks.boom state=RUNNING"),
        ("INFO", f"Task id={failed.id} path=tests.tasks.boom state=RUNNING"),
        ("ERROR", f"Task id={failed.id} path=tests.tasks.boom state=FAILED"),
    ]
    exc_info = records[-1].exc_info
    assert isinstance(exc_info, tuple)
    # The line names the task's OWN exception: the send happens inside the handler's
    # except arm, so sys.exc_info() is what the task raised.
    assert exc_info[0] is ValueError


def test_unbounded_attempts_never_report_terminal(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    finished = utils.RecordingReceiver()
    # A backoff is mandatory here: with max_attempts=None and the default delay-0
    # strategy, the drain re-claims the failing task forever and the test hangs
    # until pytest-timeout kills it.
    unbounded = params_module.absurd_params(
        max_attempts=None,
        retry_strategy=RetryStrategy(kind="fixed", base_seconds=3600),
    ).bind(tasks.boom)
    with (
        utils.connect_receiver(task_finished, finished, sender=AbsurdBackend),
        dj_absurd.freeze_time(),
    ):
        unbounded.enqueue()
        dj_absurd.drain()

    assert finished.results == []


def test_the_persisted_traceback_holds_only_the_tasks_own_failure(
    dj_absurd: AbsurdTestRuntime,
) -> None:
    """The SDK formats the live exception's __traceback__ into failure_reason, so
    anything django-absurd runs while REPORTING that failure must stay off it.
    """
    one_attempt = params_module.absurd_params(max_attempts=1).bind(tasks.boom)
    with dj_absurd.freeze_time():
        result = one_attempt.enqueue()
        dj_absurd.drain()

    failure = dj_absurd.get_result(result.id).failure
    assert failure is not None
    traceback = failure["traceback"]
    frames = re.findall(r'^  File "(.+)", line \d+, in (\w+)$', traceback, re.MULTILINE)
    # Install paths and SDK/stdlib frames differ per machine and Python version; this
    # package's own frames, and the closing line, are the same everywhere.
    assert [
        (pathlib.Path(path).name, function)
        for path, function in frames
        if "/django_absurd/" in path or "/tests/" in path
    ] == [
        ("hooks.py", "log_task_execution"),
        ("worker.py", "handler"),
        ("worker.py", "call_sync"),
        ("tasks.py", "boom"),
    ]
    assert traceback.splitlines()[-1] == "ValueError: boom"
    assert [
        error.traceback
        for error in task_backends["default"].get_result(result.id).errors
    ] == [traceback]
