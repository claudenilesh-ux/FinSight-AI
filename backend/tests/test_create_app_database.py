# Tests for database/create_app_database.py (spec 12b, R10). They create and drop only
# the scratch database finsight_createtest, never finsight.
import os

import psycopg
import pytest
from sqlalchemy.engine import make_url

from database import create_app_database

SCRATCH = "finsight_createtest"


def url_with_database(name: str) -> str:
    url = make_url(os.environ["DATABASE_URL"]).set(database=name)
    return url.render_as_string(hide_password=False)


def drop_scratch() -> None:
    address = create_app_database.server_address(url_with_database(SCRATCH))
    with psycopg.connect(address, autocommit=True) as connection:
        connection.execute(f"DROP DATABASE IF EXISTS {SCRATCH}")


@pytest.fixture
def scratch_url():
    drop_scratch()
    yield url_with_database(SCRATCH)
    drop_scratch()


def scratch_exists(url: str) -> bool:
    with psycopg.connect(create_app_database.server_address(url), autocommit=True) as connection:
        return create_app_database.database_exists(connection, SCRATCH)


def test_a_missing_database_is_created(scratch_url):
    assert scratch_exists(scratch_url) is False
    assert create_app_database.create_if_missing(scratch_url) is True
    assert scratch_exists(scratch_url) is True


def test_a_database_that_is_there_is_left_alone(scratch_url):
    assert create_app_database.create_if_missing(scratch_url) is True
    assert create_app_database.create_if_missing(scratch_url) is False
    assert scratch_exists(scratch_url) is True


@pytest.mark.parametrize(
    "name",
    ["Finsight", "finsight-app", "x;drop", 'a"b', "", "a" * 41, "app1"],
)
def test_a_bad_name_is_refused(name):
    url = "postgresql+psycopg://u:p@127.0.0.1:5433/" + name
    with pytest.raises(create_app_database.DatabaseNameError):
        create_app_database.database_name(url)


def test_the_address_names_the_postgres_database_and_a_plain_driver():
    address = create_app_database.server_address("postgresql+psycopg://u:secret@db:5432/finsight_app")
    assert address == "postgresql://u:secret@db:5432/postgres"


def test_main_never_prints_the_password(scratch_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", scratch_url)
    create_app_database.main()
    printed = capsys.readouterr()
    password = make_url(scratch_url).password
    assert "Created the database finsight_createtest." in printed.out
    if password:
        assert password not in printed.out + printed.err
