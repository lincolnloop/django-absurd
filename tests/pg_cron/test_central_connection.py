import psycopg
import pytest
from django.db import ProgrammingError
from pytest_django import Settings

from django_absurd import connection
from tests.pg_cron import utils


@pytest.mark.django_db(transaction=True)
def test_open_central_connection_reaches_central_db(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks({})
    with connection.open_central_connection("default") as cur:
        cur.execute("select current_database()")
        assert cur.fetchone() == ("postgres",)


@pytest.mark.django_db(transaction=True)
def test_open_central_connection_translates_psycopg_errors(
    settings: Settings,
) -> None:
    settings.TASKS = utils.build_pg_cron_tasks({})
    with (
        pytest.raises(ProgrammingError) as excinfo,
        connection.open_central_connection("default") as cur,
    ):
        cur.execute("select * from this_table_does_not_exist")
    assert str(excinfo.value) == (
        'relation "this_table_does_not_exist" does not exist\n'
        "LINE 1: select * from this_table_does_not_exist\n"
        "                      ^"
    )
    assert type(excinfo.value.__cause__) is psycopg.errors.UndefinedTable
