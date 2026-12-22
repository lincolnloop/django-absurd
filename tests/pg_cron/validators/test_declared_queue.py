import pytest
from pytest_django import Settings

from tests.pg_cron.validators.utils import (
    validate_from_model,
    validate_from_system_check,
)


def test_undeclared_queue_override_rejected_by_check(
    capsys: pytest.CaptureFixture[str],
    settings: Settings,
) -> None:
    # The core check validates explicit queue overrides via validate_schedule, which
    # calls validate_declared_queue with the override value and emits the custom
    # message.
    result = validate_from_system_check(settings, capsys, queue="ghost")
    assert result == ["queue 'ghost' is not declared."]


def test_undeclared_queue_override_rejected_by_model(
    settings: Settings,
) -> None:
    # Model full_clean: the queue field's callable choices enforce membership at the
    # field level (Django emits its own message) before clean() runs.
    result = validate_from_model(settings, queue="ghost")
    assert result == [
        "Value 'ghost' is not a valid choice.",
        "queue 'ghost' is not declared.",
    ]


# The form (admin POST) subject is omitted for the explicit-queue override case:
# a dropdown can only submit values from the rendered choices list, so an undeclared
# value like "ghost" cannot reach the server via the normal admin form POST.


# Blank queue + a path that is not a task: validate_declared_queue must SWALLOW the
# task error (reported by validate_task_path), not mislabel it as a queue error. Check
# + model only: queue is a required no-blank-choice field, so the admin form can't
# submit a blank queue to reach this branch.
def test_bad_task_no_queue_reports_task_not_queue_by_check(
    capsys: pytest.CaptureFixture[str],
    settings: Settings,
) -> None:
    result = validate_from_system_check(settings, capsys, queue="", task="os.getpid")
    assert result == ["'os.getpid' is not a Django task."]


def test_bad_task_no_queue_reports_task_not_queue_by_model(
    settings: Settings,
) -> None:
    result = validate_from_model(settings, queue="", task="os.getpid")
    assert result == [
        "'os.getpid' is not a Django task.",
        "This field cannot be blank.",
    ]
