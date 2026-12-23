# Connects to the PostgreSQL database.

import logging
import os
from collections.abc import Iterator
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

logger = logging.getLogger(__name__)

# Read settings, such as the database password, from the .env file.
load_dotenv()

# pool_pre_ping replaces connections that died, for example when the container restarted.
# connect_timeout=3 gives up after 3 seconds when the database does not answer at all,
# so a health check never hangs.
engine = create_engine(
    os.environ["DATABASE_URL"],
    pool_pre_ping=True,
    connect_args={"connect_timeout": 3},
)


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

# The errors that mean "the database itself has a problem", so trying again can help:
#   OperationalError   it cannot be reached, it stopped during our work, or it is overloaded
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
