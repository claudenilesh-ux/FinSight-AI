# Alembic runs this file when we change the database tables ("migrations").
# Command to bring your database up to date: alembic upgrade head

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from database.connection import engine
from database.tables import CHECKPOINT_TABLES, Base

# The database URL comes from database/connection.py (.env), so alembic.ini holds no credentials.
if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)



# LangGraph's checkpoint tables (spec 08b) are made by our migration from frozen SQL
# and have no model in database/tables.py. Leave them, and their indexes, out of
# Alembic's comparison, so `alembic check` does not ask to drop them.
def include_object(object, name, type_, reflected, compare_to):
    if type_ == "table" and name in CHECKPOINT_TABLES:
        return False
    if type_ == "index" and object.table.name in CHECKPOINT_TABLES:
        return False
    return True


# The app's engine stops a query after 10 seconds. A change to a big table may need longer,
# so migrations get their own engine for the same database, without that limit.
migration_engine = create_engine(
    engine.url, poolclass=NullPool, connect_args={"connect_timeout": 3}
)

# Connect to the database and run every migration that has not run yet.
with migration_engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()
