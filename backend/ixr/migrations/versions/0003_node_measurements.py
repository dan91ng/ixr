"""What a node's status was measured on, and how long the way through it takes. Frozen: add a new migration instead."""
import sqlalchemy as sa
from alembic import op

revision = '0003'
down_revision = '0002'


def upgrade() -> None:
    op.add_column('node_status', sa.Column('fingerprint', sa.String(), nullable=True))
    op.add_column('node_status', sa.Column('state_since', sa.DateTime(), nullable=True))
    op.add_column('node_status', sa.Column('exit_ms', sa.BigInteger(), nullable=True))
