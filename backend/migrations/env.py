# Alembic runs this file when we change the database tables ("migrations").
# Command to bring your database up to date: alembic upgrade head

from logging.config import fileConfig

from alembic import context

from db import Base, engine

# The database URL comes from db.py (.env), so alembic.ini holds no credentials.
if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

# Connect to the database and run every migration that has not run yet.
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
