import asyncio
import datetime as dt
import logging
import typing as t

import pytest
from django.tasks import TaskResultStatus
from django.tasks.signals import task_enqueued, task_finished, task_started
from django.utils import timezone

from django_absurd.backends import AbsurdBackend
from django_absurd.test import AbsurdTestRuntime
from tests import tasks, utils


def test_enqueue_sends_task_enqueued(caplog: pytest.LogCaptureFixture) -> None:
    receiver = utils.RecordingReceiver()
    # tests/settings.py sets no LOGGING, so Django's default puts "django" at INFO and
    # the DEBUG record this asserts on is dropped at the logger before any handler sees
    # it.
    caplog.set_level(logging.DEBUG, logger="django.tasks")
    with utils.connect_receiver(task_enqueued, receiver, sender=AbsurdBackend):
        result = tasks.add.enqueue(1, 2)

    assert [r.id for r in receiver.results] == [result.id]
    assert receiver.results[0].status == TaskResultStatus.READY
    assert receiver.results[0].task.module_path == tasks.add.module_path

    assert [
        (r.levelname, r.getMessage())
        for r in caplog.records
        if r.name == "django.tasks"
    ] == [
        (
            "DEBUG",
            (
                f"Task id={result.id} path={tasks.add.module_path} enqueued "
                f"backend={result.backend}"
            ),
        )
    ]


@pytest.mark.django_db(transaction=True)
def test_aenqueue_sends_one_task_enqueued() -> None:
    receiver = utils.RecordingReceiver()
    with utils.connect_receiver(task_enqueued, receiver, sender=AbsurdBackend):
        result = asyncio.run(tasks.add.aenqueue(1, 2))

    assert [r.id for r in receiver.results] == [result.id]


def test_enqueue_survives_a_receiver_that_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def explode(sender: type, task_result: t.Any, **kwargs: t.Any) -> None:
        msg = "receiver is broken"
        raise RuntimeError(msg)

    with (
        utils.connect_receiver(task_enqueued, explode, sender=AbsurdBackend),
        caplog.at_level(logging.ERROR, logger="django_absurd"),
    ):
        result = tasks.add.enqueue(1, 2)

    assert result.status == TaskResultStatus.READY
    errors = [r for r in caplog.records if r.name == "django_absurd.dispatch"]
    assert [(r.levelname, r.getMessage()) for r in errors] == [
        (
            "ERROR",
            f'task_enqueued receiver failed for task result id="{result.id}"',
        )
    ]
    exc_info = errors[0].exc_info
    assert isinstance(exc_info, tuple)
    assert exc_info[0] is RuntimeError


def test_absurd_sender_filter_ignores_another_backend() -> None:
    receiver = utils.RecordingReceiver()
    on_immediate = tasks.add.using(backend="immediate")
    with utils.connect_receiver(task_enqueued, receiver, sender=AbsurdBackend):
        on_immediate.enqueue(1, 2)

    assert receiver.results == []


@pytest.mark.django_db(transaction=True)
def test_a_deferred_enqueue_sends_two_signals(dj_absurd: AbsurdTestRuntime) -> None:
    enqueued = utils.RecordingReceiver()
    started = utils.RecordingReceiver()
    finished = utils.RecordingReceiver()
    with (
        utils.connect_receiver(task_enqueued, enqueued, sender=AbsurdBackend),
        utils.connect_receiver(task_started, started, sender=AbsurdBackend),
        utils.connect_receiver(task_finished, finished, sender=AbsurdBackend),
        dj_absurd.freeze_time(
            dt.datetime(2026, 3, 1, 12, tzinfo=dt.UTC)
        ) as frozen_time,
    ):
        due = timezone.now() + dt.timedelta(hours=1)
        wrapper = tasks.add.using(run_after=due).enqueue(1, 2)
        assert [r.id for r in enqueued.results] == [wrapper.id]

        frozen_time.shift(dt.timedelta(hours=2))
        runs = dj_absurd.drain()

    target_id = f"default:{runs[1].task_id}"
    sent = enqueued.results
    assert [r.id for r in sent] == [wrapper.id, target_id]
    assert [r.task.run_after for r in sent] == [
        dt.datetime(2026, 3, 1, 13, tzinfo=dt.UTC),
        None,
    ]
    # The wrapper's id is a permanent orphan: the wrapper handler sends nothing, so only
    # the real task's id ever starts or finishes.
    assert [r.id for r in started.results] == [target_id]
    assert [r.id for r in finished.results] == [target_id]
