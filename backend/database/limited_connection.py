# Database connections that never wait for ever.
#
# There are two limits, because a database can fail in two ways:
#   1. A query is slow, but the database works. The database itself stops the query
#      (statement_timeout), and the connection can be used again.
#   2. The database is frozen and answers nothing at all. Then it cannot stop its own
#      query either, so we stop waiting on our side and close the connection.
# The second limit is a little longer, so a working database always gets to act first.

from typing import Any

import psycopg
from psycopg import errors

# A query may also wait because another transaction is changing the same row. That is not a
# broken database, so it ends a little earlier, with its own error (LockNotAvailable):
# the API can then say what is really going on.
LOCK_WAIT_PART = 0.8

# How much longer we wait than the database's own limit.
EXTRA_WAIT_SECONDS = 2


class LimitedConnection(psycopg.Connection):
    """A psycopg connection that gives up when the database does not answer."""

    # The most time one answer may take. None means no limit (while connecting,
    # where connect_timeout is the limit).
    most_wait_seconds: float | None = None

    # psycopg calls wait() each time it needs an answer: a query, a commit, a rollback.
    def wait(self, gen, interval: float = 0.1, timeout: float | None = None) -> Any:
        if timeout is None:
            timeout = self.most_wait_seconds
        try:
            return super().wait(gen, interval, timeout)
        except errors._WaitTimeout as error:
            # The late answer could still arrive and be taken for the answer to the next
            # query, so this connection must never be used again. close() sends nothing
            # that it waits for, so it cannot hang.
            self.close()
            raise psycopg.OperationalError("The database did not answer in time.") from error


# Open a connection where one query may take at most this many seconds.
# The other arguments are the ones of psycopg.connect.
def connect_with_limit(seconds: float, *arguments, **settings) -> LimitedConnection:
    # Keep options that are already there. The last one wins, so ours comes last.
    options = settings.pop("options", None) or ""
    milliseconds = int(seconds * 1000)
    lock_milliseconds = int(milliseconds * LOCK_WAIT_PART)
    options = f"{options} -c statement_timeout={milliseconds} -c lock_timeout={lock_milliseconds}"
    connection = LimitedConnection.connect(*arguments, options=options.strip(), **settings)
    connection.most_wait_seconds = seconds + EXTRA_WAIT_SECONDS
    return connection
