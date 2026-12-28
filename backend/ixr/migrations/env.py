from alembic import context
from ixr.db.models import Base
from ixr.db.types import UtcDateTime


def render_item(kind, obj, _autogen):
    # Migrations are frozen history and must not import application code.
    return "sa.DateTime()" if kind == "type" and isinstance(obj, UtcDateTime) else False


def run():
    connection = context.config.attributes["connection"]  # always handed over by ixr.db.lifecycle
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True, compare_type=True,
                      render_item=render_item)
    with context.begin_transaction():
        context.run_migrations()


run()
