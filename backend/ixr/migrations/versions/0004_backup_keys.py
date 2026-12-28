"""What the panel needs to write backups that only the backup password opens. Frozen: add a new migration instead."""
import sqlalchemy as sa
from alembic import op

revision = '0004'
down_revision = '0003'


def upgrade() -> None:
    op.create_table(
        'backup_keys',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('public_key', sa.String(), nullable=False),
        sa.Column('private_key', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_backup_keys')),
        sqlite_autoincrement=True,
    )
