import typing as t

import pytest
from pytest_django import Settings

from tests.pg_cron.validators.utils import ValidateSubject, validate_from_model


# One rule per field, all real entrypoints: args must be a JSON array, kwargs a JSON
# object. A wrong shape is serializable JSON (so it slips past the serializability
# rule) but breaks task(*args, **kwargs) at fire time.
@pytest.mark.parametrize(
    ("field", "message", "value"),
    [
        ("args", "args must be a JSON array (list).", {"a": 1}),
        ("kwargs", "kwargs must be a JSON object (dict).", [1, 2]),
    ],
)
def test_wrong_shape_rejected(
    validate: ValidateSubject,
    field: str,
    message: str,
    value: t.Any,
) -> None:
    result = validate(**{field: value})
    assert result == [message]


# headers is model/admin-only (not a SCHEDULE key), so the check subject can't express
# it — validate it through full_clean. null is allowed; any other non-object is not.
def test_headers_wrong_shape_rejected_by_model(
    settings: Settings,
) -> None:
    result = validate_from_model(settings, headers=[1, 2])
    assert result == ["headers must be a JSON object (dict)."]


def test_headers_object_accepted_by_model(
    settings: Settings,
) -> None:
    assert validate_from_model(settings, headers={"x": "y"}) == []
