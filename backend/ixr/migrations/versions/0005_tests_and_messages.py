"""Version 1.1: tests through the nodes, messages to the administrator. Frozen: add a new migration instead."""
import json
import re
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from ixr.seed.initial import INITIAL_SETTINGS

revision = '0005'
down_revision = '0004'

NEW_SETTINGS = (
    'health.test_url', 'health.test_interval', 'stats.test_days', 'subscription.groups', 'subscription.rules',
    'notify.telegram_chat', 'notify.telegram_api', 'notify.nodes', 'notify.apply', 'notify.xray', 'notify.expiry',
    'notify.quota', 'notify.backup', 'notify.login', 'notify.expiry_days', 'notify.quota_percent', 'notify.cooldown',
)


def _pool_addresses(db) -> dict[int, str]:
    """A pool with a DNS server of its own is tested with that one. On an ordinary installation this is the DN42 pool."""
    found = db.execute(sa.text(
        "SELECT p.id, d.address FROM pools p JOIN dns_servers d ON d.outlet_pool_id = p.id "
        "WHERE p.is_system = 0 AND d.skip_fallback = 1 AND d.address LIKE 'tcp://%' ORDER BY d.sort_order DESC, d.id DESC"))
    return {i: address if re.search(r':\d+$', address) else address + ':53' for i, address in found}


def upgrade() -> None:
    op.create_table(
        'node_tests',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('node_id', sa.Integer(), nullable=False),
        sa.Column('pool_id', sa.BigInteger(), nullable=True),
        sa.Column('at', sa.DateTime(), nullable=False),
        sa.Column('ok', sa.Boolean(), nullable=False),
        sa.Column('ms', sa.BigInteger(), nullable=True),
        sa.Column('problem', sa.String(), nullable=True),
        sa.Column('doubtful', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['node_id'], ['nodes.id'], name=op.f('fk_node_tests_node_id'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_node_tests')),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f('ix_node_tests_at'), 'node_tests', ['at'])
    op.create_index('ix_node_tests_node', 'node_tests', ['node_id', 'id'])
    op.create_table(
        'stored_secrets',
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('sealed', sa.LargeBinary(), nullable=False),
        sa.Column('hint', sa.String(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('name', name=op.f('pk_stored_secrets')),
    )
    op.create_table(
        'alerts',
        sa.Column('key', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('mark', sa.String(), nullable=False),
        sa.Column('text', sa.String(), nullable=False),
        sa.Column('back', sa.String(), nullable=True),
        sa.Column('due', sa.Boolean(), nullable=False),
        sa.Column('told', sa.Boolean(), nullable=False),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.Column('seen_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('key', name=op.f('pk_alerts')),
    )
    op.add_column('nodes', sa.Column('test_url', sa.String(), nullable=True))
    op.add_column('pools', sa.Column('test_url', sa.String(), nullable=True))

    db = op.get_bind()
    addresses = _pool_addresses(db)
    for i, address in addresses.items():
        db.execute(sa.text('UPDATE pools SET test_url = :a WHERE id = :i'), {'a': address, 'i': i})
    now = datetime.now(UTC).replace(tzinfo=None)
    settings = sa.table('settings', sa.column('key'), sa.column('value', sa.JSON(none_as_null=False)),
                        sa.column('updated_at', sa.DateTime()), sa.column('updated_by'))
    if db.scalar(sa.text('SELECT count(*) FROM settings')):  # a new database gets all of them right after this
        op.bulk_insert(settings, [{'key': k, 'value': INITIAL_SETTINGS[k], 'updated_at': now, 'updated_by': 'system'}
                                  for k in NEW_SETTINGS])
    # Earlier versions say the same about the new columns, so that nothing looks changed.
    for i, text in db.execute(sa.text('SELECT id, snapshot FROM config_revisions')).all():
        snapshot = json.loads(text)
        for row in snapshot['tables']['nodes']:
            row['test_url'] = None
        for row in snapshot['tables']['pools']:
            row['test_url'] = addresses.get(row['id'])
        db.execute(sa.text('UPDATE config_revisions SET snapshot = :s WHERE id = :i'),
                   {'s': json.dumps(snapshot), 'i': i})
