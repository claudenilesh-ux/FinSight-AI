# Connects to the PostgreSQL database.

import logging
import os
from collections.abc import Iterator
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends
from psycopg.errors import LockNotAvailable
from sqlalchemy import URL, Engine, create_engine, event, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from database.limited_connection import connect_with_limit

logger = logging.getLogger(__name__)

# Read settings, such as the database password, from the .env file.
load_dotenv()

# The most time one query may take, in seconds. A person waits for the API, so its limit is
# short. Nobody waits for the worker, and saving the search index of a big file is slow
# (4 seconds measured for one query), so the worker sets a longer limit when it starts.
API_QUERY_SECONDS = 10
query_seconds = API_QUERY_SECONDS


# The worker calls this before its first query. It works for connections opened later.
def set_query_limit(seconds: float) -> None:
    global query_seconds
    query_seconds = seconds


# SQLAlchemy calls this each time it needs a new connection. We open it ourselves, so
# that it has the time limit (database/limited_connection.py).
def open_limited_connection(dialect, connection_record, arguments, settings):
    return connect_with_limit(query_seconds, *arguments, **settings)


# pool_pre_ping replaces connections that died, for example when the container restarted.
# connect_timeout=3 gives up after 3 seconds when no connection can be made.
def new_engine(url: str | URL) -> Engine:
    limited_engine = create_engine(
        url, pool_pre_ping=True, connect_args={"connect_timeout": 3}
    )
    event.listen(limited_engine, "do_connect", open_limited_connection)
    return limited_engine


engine = new_engine(os.environ["DATABASE_URL"])


# A small, separate engine only for the health check.
# NullPool keeps no connections: every check opens a fresh one, so connect_timeout=3
# always applies. A pooled connection could hang for minutes, or wait 30 seconds for a
# free place in a full pool.
# statement_timeout=3000 (milliseconds) stops a query that is stuck for 3 seconds.
health_engine = create_engine(
    os.environ["DATABASE_URL"],
    poolclass=NullPool,
    connect_args={"connect_timeout": 3, "options": "-c statement_timeout=3000"},
)


# Used by the health check: can we really talk to the database?
# engine_to_check is only changed by tests, to point at a database that is not there.
def database_is_reachable(engine_to_check: Engine = health_engine) -> bool:
    try:
        with engine_to_check.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        # The error text can hold the host and user name, so it stays in the server log
        # and never goes into the answer. SQLAlchemy hides the password in it.
        logger.warning("Database is not reachable: %s", error)
        return False
    return True


# What a person sees when the database does not work. It does not say "nothing was saved":
# when the connection breaks while the database confirms a save, we cannot know.
DATABASE_DOWN = "The database is not available right now. Please try again in a minute."

# What a person sees when another step holds the row they want to change, for example the
# worker is saving a big file that they want to delete.
STILL_WORKING = "The app is still working on this. Please try again in a minute."


# The sentence for one of the errors below.
def try_again_message(error: Exception) -> str:
    # error.orig is the error of the database driver.
    if isinstance(getattr(error, "orig", None), LockNotAvailable):
        return STILL_WORKING
    return DATABASE_DOWN


# The errors that mean "the database itself has a problem", so trying again can help:
#   OperationalError   it cannot be reached, it stopped or froze during our work, or it is overloaded
#   PoolTimeoutError   all our connections stayed busy for 30 seconds
# Other database errors, such as a wrong query, are bugs. They stay a general server error.
DATABASE_DOWN_ERRORS = (OperationalError, PoolTimeoutError)


# A session is one conversation with the database.
# yield hands the session to the endpoint and waits here. When the endpoint is done,
# "with" closes the session, even after an error.
def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


# A short name for "a session that FastAPI gives us". When an endpoint has an input
# of this type, FastAPI calls get_session and passes the result in.
DbSession = Annotated[Session, Depends(get_session)]
