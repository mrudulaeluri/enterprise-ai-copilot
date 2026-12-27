"""Alembic entry point. copilot.migrate opens the connection and passes it in."""

from alembic import context

context.configure(connection=context.config.attributes["connection"])

with context.begin_transaction():
    context.run_migrations()
