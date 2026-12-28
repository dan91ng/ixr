"""${message}

A setting added to the registry must get its initial value here (R-5):
    op.execute(...) an INSERT into settings; never touch values the user may have changed.
"""
import sqlalchemy as sa
from alembic import op
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}
