# Connects to the PostgreSQL database.

import os
from collections.abc import Iterator
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

# Read settings, such as the database password, from the .env file.
load_dotenv()

# pool_pre_ping replaces connections that died, for example when the container restarted.
engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


# A session is one conversation with the database.
# yield hands the session to the endpoint and waits here. When the endpoint is done,
# "with" closes the session, even after an error.
def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


# A short name for "a session that FastAPI gives us". When an endpoint has an input
# of this type, FastAPI calls get_session and passes the result in.
DbSession = Annotated[Session, Depends(get_session)]
