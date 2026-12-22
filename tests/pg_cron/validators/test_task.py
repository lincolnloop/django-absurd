import pytest

from tests.pg_cron.validators.utils import ValidateSubject


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("os.getpid", "'os.getpid' is not a Django task."),
        (
            "tests.raises_on_import.anything",
            (
                "task 'tests.raises_on_import.anything' could not be imported:"
                " RuntimeError('boom at import')"
            ),
        ),
        (
            "tests.tasks.not_a_task",
            (
                "task 'tests.tasks.not_a_task' could not be imported:"
                ' ImportError(\'Module "tests.tasks" does not define a "not_a_task"'
                " attribute/class')"
            ),
        ),
    ],
)
def test_bad_task_rejected(
    validate: ValidateSubject,
    path: str,
    message: str,
) -> None:
    # both subjects (model full_clean + core system check) via the fixture
    result = validate(task=path)
    assert result == [message]
