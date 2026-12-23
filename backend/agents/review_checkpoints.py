# The checkpoints of a multi-agent review (spec 08b, R5).
#
# LangGraph saves the review's state in PostgreSQL after every superstep, so a review
# whose worker died goes on from its last checkpoint. This file wraps the library's
# PostgresSaver in GuardedSaver, which adds three guards:
#
#   1. The thread: a saver only reads and writes the checkpoints of its own run
#      (thread_id is always the run id). Any other thread raises WrongThread (hard
#      rule 5, case isolation).
#   2. The lease: every write (put, put_writes, delete_thread) first renews the run's
#      lease IN THE SAME TRANSACTION. A job whose run was claimed by another job raises
#      LeaseLost and writes nothing.
#   3. Only the methods the graph needs work. Every other public method of
#      PostgresSaver raises CheckpointMethodRefused, and setup() raises
#      CheckpointSetupRefused (the tables come from our Alembic migration).
#
# Error objects that LangGraph saves (channel "__error__") are replaced by
# RuntimeError(<the error's type name>): an error message can hold document text.
#
# Also here: checkpoint_url(), open_checkpointer(), delete_checkpoints() and
# delete_orphan_checkpoints().

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from sqlalchemy import text
from sqlalchemy.orm import Session

import database.connection
from agents.review_store import Lease, LeaseLost
from database.limited_connection import connect_with_limit
from jobs.time_limits import DATABASE_WORK_SECONDS

# LangGraph's channel for the error of a node (langgraph._internal._constants.ERROR).
LANGGRAPH_ERROR_CHANNEL = "__error__"

# The checkpoint connection's limits: 3 s to connect, and DATABASE_WORK_SECONDS (30 s) for
# one statement (database/limited_connection.py).
CHECKPOINT_CONNECT_TIMEOUT_SECONDS = 3

# The public methods of PostgresSaver that work in GuardedSaver (S3). The graph calls
# put, put_writes, get_tuple and list; the job calls delete_thread; get_next_version is
# a pure version counter (no database, no thread).
ALLOWED_SAVER_METHODS = {
    "put",
    "put_writes",
    "get_tuple",
    "list",
    "delete_thread",
    "get_next_version",
}

# Every other public method of PostgresSaver 3.2.1, except setup. Each one is overridden
# below and raises CheckpointMethodRefused. A test compares these lists with the
# library, so an upgrade that adds a method fails it.
REFUSED_SAVER_METHODS = {
    "acopy_thread",
    "adelete_for_runs",
    "adelete_thread",
    "aget",
    "aget_delta_channel_history",
    "aget_transcript",
    "aget_tuple",
    "alist",
    "aprune",
    "aput",
    "aput_writes",
    "copy_thread",
    "delete_for_runs",
    "from_conn_string",
    "get",
    "get_delta_channel_history",
    "get_transcript",
    "prune",
    "with_allowlist",
}

# Renews the lease of the saver's run. Locks the run row first (lock order of R7).
RENEW_LEASE_SQL = (
    "UPDATE agent_runs SET lease_until = now() + make_interval(secs => %s) "
    "WHERE id = %s AND lease_token = %s AND status = 'running' RETURNING id"
)


class CheckpointSetupRefused(Exception):
    """setup() would create or change tables: only Alembic may do that."""


class CheckpointMethodRefused(Exception):
    """A method of PostgresSaver that the review does not use."""


class WrongThread(Exception):
    """A read or write of a thread that is not the saver's own run."""

    def __init__(self) -> None:
        # A fixed message: never an id.
        super().__init__("This checkpointer only reads and writes its own run.")


# The database URL for psycopg: the app's URL with the driver name "postgresql" and
# without the query keys connect_timeout and options, so a DATABASE_URL that carries
# its own can never replace the checkpoint connection's limits (M8).
# The URL holds the password: never log it.
def checkpoint_url() -> str:
    url = database.connection.engine.url
    url = url.set(drivername="postgresql")
    url = url.difference_update_query(["connect_timeout", "options"])
    return url.render_as_string(hide_password=False)


# One dedicated connection for the job's checkpointer (not from the app's pool). It is
# always closed when the "with" block ends, also after an error.
@contextmanager
def open_checkpointer(lease: Lease) -> Iterator["GuardedSaver"]:
    connection = connect_with_limit(
        DATABASE_WORK_SECONDS,
        checkpoint_url(),
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
        connect_timeout=CHECKPOINT_CONNECT_TIMEOUT_SECONDS,
    )
    try:
        yield GuardedSaver(connection, lease)
    finally:
        connection.close()


# The thread id of a LangGraph config, or None when it has none.
def thread_of(config: dict | None) -> str | None:
    if config is None:
        return None
    configurable = config.get("configurable")
    if configurable is None:
        return None
    return configurable.get("thread_id")


# The same writes, with every error value replaced by an error that names only its type.
def without_error_messages(writes) -> list:
    safe_writes = []
    for channel, value in writes:
        if channel == LANGGRAPH_ERROR_CHANNEL:
            value = RuntimeError(type(value).__name__)
        safe_writes.append((channel, value))
    return safe_writes


def refuse() -> None:
    raise CheckpointMethodRefused("This checkpoint method is not used by the review.")


class GuardedSaver(PostgresSaver):
    """PostgresSaver for one review run, guarded by the run's thread and lease."""

    def __init__(self, conn: psycopg.Connection, lease: Lease) -> None:
        # The strict serializer: a checkpoint row only ever loads LangGraph's safe types
        # back, never an object of any type the row names (M9).
        strict_serializer = JsonPlusSerializer(allowed_msgpack_modules=None)
        super().__init__(conn, serde=strict_serializer)
        self.lease = lease
        # Three analyst threads share the connection: one guarded write at a time.
        self.guard = threading.Lock()

    # ---------- The guards ----------

    def check_thread(self, thread_id: Any) -> None:
        if thread_id is None or str(thread_id) != str(self.lease.run_id):
            raise WrongThread()

    # The first statement of every guarded transaction. No row: LeaseLost, and the
    # transaction around it is rolled back.
    def renew_lease(self) -> None:
        values = (self.lease.seconds, self.lease.run_id, self.lease.token)
        row = self.conn.execute(RENEW_LEASE_SQL, values).fetchone()
        if row is None:
            raise LeaseLost()

    # ---------- The methods the review uses ----------

    def setup(self) -> None:
        raise CheckpointSetupRefused("The checkpoint tables come from Alembic.")

    def put(self, config, checkpoint, metadata, new_versions):
        self.check_thread(thread_of(config))
        with self.guard:
            with self.conn.transaction():
                self.renew_lease()
                return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        self.check_thread(thread_of(config))
        safe_writes = without_error_messages(writes)
        with self.guard:
            with self.conn.transaction():
                self.renew_lease()
                super().put_writes(config, safe_writes, task_id, task_path)

    # The two reads below do not take self.guard. LangGraph 1.3.0 calls them only
    # before the supersteps run, when no guarded write is open on this connection,
    # and they only read. If a later version reads during a superstep, take the guard here.
    def get_tuple(self, config):
        self.check_thread(thread_of(config))
        return super().get_tuple(config)

    def list(self, config, *, filter=None, before=None, limit=None):
        self.check_thread(thread_of(config))
        return super().list(config, filter=filter, before=before, limit=limit)

    def delete_thread(self, thread_id):
        self.check_thread(thread_id)
        with self.guard:
            with self.conn.transaction():
                self.renew_lease()
                super().delete_thread(thread_id)

    # ---------- Every other public method is refused (S3) ----------

    @classmethod
    def from_conn_string(cls, *args, **kwargs):
        refuse()

    def with_allowlist(self, *args, **kwargs):
        refuse()

    def get(self, *args, **kwargs):
        refuse()

    def copy_thread(self, *args, **kwargs):
        refuse()

    def delete_for_runs(self, *args, **kwargs):
        refuse()

    def prune(self, *args, **kwargs):
        refuse()

    def get_transcript(self, *args, **kwargs):
        refuse()

    def get_delta_channel_history(self, *args, **kwargs):
        refuse()

    async def aget(self, *args, **kwargs):
        refuse()

    async def aget_tuple(self, *args, **kwargs):
        refuse()

    async def alist(self, *args, **kwargs):
        refuse()

    async def aput(self, *args, **kwargs):
        refuse()

    async def aput_writes(self, *args, **kwargs):
        refuse()

    async def adelete_thread(self, *args, **kwargs):
        refuse()

    async def adelete_for_runs(self, *args, **kwargs):
        refuse()

    async def acopy_thread(self, *args, **kwargs):
        refuse()

    async def aprune(self, *args, **kwargs):
        refuse()

    async def aget_transcript(self, *args, **kwargs):
        refuse()

    async def aget_delta_channel_history(self, *args, **kwargs):
        refuse()


# Deletes every checkpoint row of the run's thread, in the caller's session (the caller
# commits). Used when a run ends, in the same transaction (R10), and by the sweep.
def delete_checkpoints(session: Session, run_id: UUID) -> None:
    parameters = {"thread": str(run_id)}
    session.execute(text("DELETE FROM checkpoint_writes WHERE thread_id = :thread"), parameters)
    session.execute(text("DELETE FROM checkpoint_blobs WHERE thread_id = :thread"), parameters)
    session.execute(text("DELETE FROM checkpoints WHERE thread_id = :thread"), parameters)


# The threads that have checkpoint rows but are not a queued or running review run:
# ended runs, runs of deleted cases, any other id (R11 (d)).
ORPHAN_THREADS_SQL = """
SELECT thread_id FROM checkpoints
UNION SELECT thread_id FROM checkpoint_blobs
UNION SELECT thread_id FROM checkpoint_writes
EXCEPT
SELECT id::text FROM agent_runs WHERE kind = 'review' AND status IN ('queued', 'running')
"""


# Deletes the checkpoints of every orphan thread, in the caller's session (the caller
# commits). Returns the number of threads removed.
def delete_orphan_checkpoints(session: Session) -> int:
    threads = session.scalars(text(ORPHAN_THREADS_SQL)).all()
    for thread in threads:
        delete_checkpoints(session, thread)
    return len(threads)
