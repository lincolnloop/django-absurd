import re

from django.apps import apps

from django_absurd import ABSURD_SCHEMA_VERSION
from django_absurd.exceptions import QueueReadOnlyError
from django_absurd.models import QueueReadOnlyError as ReExportedQueueReadOnlyError


def test_app_is_registered() -> None:
    assert apps.get_app_config("django_absurd").name == "django_absurd"


def test_schema_version_is_concrete_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", ABSURD_SCHEMA_VERSION) is not None


def test_models_reexports_the_read_only_error() -> None:
    assert QueueReadOnlyError is ReExportedQueueReadOnlyError
