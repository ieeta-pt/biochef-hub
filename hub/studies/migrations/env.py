"""Alembic's environment: the URL comes from the settings, never from a file."""

from alembic import context
from sqlalchemy import create_engine

from studies.db import Base

url = context.config.attributes["url"]
connectable = create_engine(url)
try:
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata,
                          render_as_batch=connection.dialect.name == "sqlite")
        with context.begin_transaction():
            context.run_migrations()
finally:
    connectable.dispose()
