"""Baselines and totals of ports and nodes. Frozen: never edit it after release, add a new migration instead."""
import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'


def upgrade() -> None:
    op.create_table('traffic_counters',
    sa.Column('dimension', sa.String(), nullable=False),
    sa.Column('object_id', sa.BigInteger(), nullable=False),
    sa.Column('base_up', sa.BigInteger(), nullable=False),
    sa.Column('base_down', sa.BigInteger(), nullable=False),
    sa.Column('process_epoch', sa.BigInteger(), nullable=False),
    sa.Column('total_up', sa.BigInteger(), nullable=False),
    sa.Column('total_down', sa.BigInteger(), nullable=False),
    sa.Column('since', sa.DateTime(), nullable=False),
    sa.CheckConstraint("dimension IN ('port', 'node')", name=op.f('ck_traffic_counters_dimension')),
    sa.PrimaryKeyConstraint('dimension', 'object_id', name=op.f('pk_traffic_counters')),
    sqlite_with_rowid=False
    )
