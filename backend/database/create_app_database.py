# Creates the database named in DATABASE_URL when it is missing (spec 12b, R10).
#
# The Docker app keeps its data in its own database, finsight_app, beside the local
# setup's finsight. The migrate service runs this before "alembic upgrade head":
#   python -m database.create_app_database
#
# It connects to the built-in "postgres" database with the same user and password,
# because a database cannot create itself. The password is never printed.

import os
import re
import sys

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

NAME_PATTERN = re.compile(r"[a-z_]{1,40}")
BAD_NAME = "The database name in DATABASE_URL must be 1 to 40 letters a-z or '_'."


class DatabaseNameError(Exception):
    """The database name in DATABASE_URL is not a plain name."""


# The database name, after checking it is a plain name.
def database_name(url_text: str) -> str:
    name = make_url(url_text).database
    if name is None or NAME_PATTERN.fullmatch(name) is None:
        raise DatabaseNameError(BAD_NAME)
    return name


# The same server, user and password, but the built-in "postgres" database,
# in the form psycopg understands (without "+psycopg").
def server_address(url_text: str) -> str:
    url = make_url(url_text).set(drivername="postgresql", database="postgres")
    return url.render_as_string(hide_password=False)


def database_exists(connection, name: str) -> bool:
    row = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    return row is not None


# Creates the database if it is missing. Gives True when it was created.
def create_if_missing(url_text: str) -> bool:
    name = database_name(url_text)
    # CREATE DATABASE cannot run inside a transaction, so autocommit is on.
    with psycopg.connect(server_address(url_text), autocommit=True) as connection:
        if database_exists(connection, name):
            return False
        statement = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
        connection.execute(statement)
        return True


def main() -> None:
    url_text = os.environ.get("DATABASE_URL", "")
    try:
        created = create_if_missing(url_text)
    except DatabaseNameError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
    name = database_name(url_text)
    if created:
        print(f"Created the database {name}.")
    else:
        print(f"The database {name} is already there.")


if __name__ == "__main__":
    main()
