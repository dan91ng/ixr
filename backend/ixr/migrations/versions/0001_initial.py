"""Initial structure. Frozen: never edit it after release, add a new migration instead."""
import sqlalchemy as sa
from alembic import op

revision = '0001'
down_revision = None


def upgrade() -> None:
    op.create_table('admins',
    sa.Column('username', sa.String(collation='NOCASE'), nullable=False),
    sa.Column('password_hash', sa.String(), nullable=False),
    sa.Column('password_version', sa.BigInteger(), nullable=False),
    sa.Column('totp_secret_enc', sa.LargeBinary(), nullable=True),
    sa.Column('totp_enabled', sa.Boolean(), nullable=False),
    sa.Column('totp_last_step', sa.BigInteger(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_admins')),
    sa.UniqueConstraint('username', name=op.f('uq_admins_username')),
    sqlite_autoincrement=True
    )
    op.create_table('audit_logs',
    sa.Column('at', sa.DateTime(), nullable=False),
    sa.Column('actor_type', sa.String(), nullable=False),
    sa.Column('actor', sa.String(), nullable=False),
    sa.Column('ip', sa.String(), nullable=True),
    sa.Column('action', sa.String(), nullable=False),
    sa.Column('target_type', sa.String(), nullable=True),
    sa.Column('target_id', sa.BigInteger(), nullable=True),
    sa.Column('target_name', sa.String(), nullable=True),
    sa.Column('success', sa.Boolean(), nullable=False),
    sa.Column('detail', sa.JSON(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.CheckConstraint("actor_type IN ('admin', 'user', 'system', 'anonymous')", name=op.f('ck_audit_logs_actor_type')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_logs')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('audit_logs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_audit_logs_action'), ['action'], unique=False)
        batch_op.create_index(batch_op.f('ix_audit_logs_at'), ['at'], unique=False)

    op.create_table('backups',
    sa.Column('filename', sa.String(), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=False),
    sa.Column('sha256', sa.String(), nullable=False),
    sa.Column('automatic', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_backups')),
    sa.UniqueConstraint('filename', name=op.f('uq_backups_filename')),
    sqlite_autoincrement=True
    )
    op.create_table('config_revisions',
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('actor', sa.String(), nullable=False),
    sa.Column('summary', sa.String(), nullable=False),
    sa.Column('snapshot', sa.JSON(), nullable=False),
    sa.Column('state', sa.String(), nullable=False),
    sa.Column('applied_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.CheckConstraint("state IN ('pending', 'applied', 'rolled_back')", name=op.f('ck_config_revisions_state')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_config_revisions')),
    sqlite_autoincrement=True
    )
    op.create_table('nodes',
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('protocol', sa.String(), nullable=False),
    sa.Column('address', sa.String(), nullable=False),
    sa.Column('port', sa.BigInteger(), nullable=False),
    sa.Column('params', sa.JSON(), nullable=False),
    sa.Column('probe_port', sa.BigInteger(), nullable=True),
    sa.Column('deleted_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('port BETWEEN 1 AND 65535', name=op.f('ck_nodes_port')),
    sa.CheckConstraint('probe_port IS NULL OR probe_port BETWEEN 1 AND 65535', name=op.f('ck_nodes_probe_port')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_nodes')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('nodes', schema=None) as batch_op:
        batch_op.create_index('uq_nodes_name_alive', ['name'], unique=True, sqlite_where=sa.text('deleted_at IS NULL'))
        batch_op.create_index('uq_nodes_probe_port_alive', ['probe_port'], unique=True, sqlite_where=sa.text('deleted_at IS NULL'))

    op.create_table('settings',
    sa.Column('key', sa.String(), nullable=False),
    sa.Column('value', sa.JSON(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.Column('updated_by', sa.String(), nullable=False),
    sa.PrimaryKeyConstraint('key', name=op.f('pk_settings'))
    )
    op.create_table('traffic_daily',
    sa.Column('bucket', sa.DateTime(), nullable=False),
    sa.Column('dimension', sa.String(), nullable=False),
    sa.Column('object_id', sa.BigInteger(), nullable=False),
    sa.Column('up', sa.BigInteger(), nullable=False),
    sa.Column('down', sa.BigInteger(), nullable=False),
    sa.CheckConstraint("dimension IN ('user', 'grant', 'port', 'node')", name=op.f('ck_traffic_daily_dimension')),
    sa.PrimaryKeyConstraint('bucket', 'dimension', 'object_id', name=op.f('pk_traffic_daily')),
    sqlite_with_rowid=False
    )
    with op.batch_alter_table('traffic_daily', schema=None) as batch_op:
        batch_op.create_index('ix_traffic_daily_object', ['dimension', 'object_id', 'bucket'], unique=False)

    op.create_table('traffic_hourly',
    sa.Column('bucket', sa.DateTime(), nullable=False),
    sa.Column('dimension', sa.String(), nullable=False),
    sa.Column('object_id', sa.BigInteger(), nullable=False),
    sa.Column('up', sa.BigInteger(), nullable=False),
    sa.Column('down', sa.BigInteger(), nullable=False),
    sa.CheckConstraint("dimension IN ('user', 'grant', 'port', 'node')", name=op.f('ck_traffic_hourly_dimension')),
    sa.PrimaryKeyConstraint('bucket', 'dimension', 'object_id', name=op.f('pk_traffic_hourly')),
    sqlite_with_rowid=False
    )
    with op.batch_alter_table('traffic_hourly', schema=None) as batch_op:
        batch_op.create_index('ix_traffic_hourly_object', ['dimension', 'object_id', 'bucket'], unique=False)

    op.create_table('tutorials',
    sa.Column('title', sa.String(), nullable=False),
    sa.Column('platform', sa.String(), nullable=False),
    sa.Column('body', sa.String(), nullable=False),
    sa.Column('downloads', sa.JSON(), nullable=False),
    sa.Column('sort_order', sa.BigInteger(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tutorials')),
    sqlite_autoincrement=True
    )
    op.create_table('users',
    sa.Column('username', sa.String(collation='NOCASE'), nullable=False),
    sa.Column('display_name', sa.String(), nullable=False),
    sa.Column('password_hash', sa.String(), nullable=True),
    sa.Column('password_version', sa.BigInteger(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('quota_bytes', sa.BigInteger(), nullable=True),
    sa.Column('expires_at', sa.DateTime(), nullable=True),
    sa.Column('reset_mode', sa.String(), nullable=False),
    sa.Column('reset_value', sa.BigInteger(), nullable=True),
    sa.Column('next_reset_at', sa.DateTime(), nullable=True),
    sa.Column('period_up', sa.BigInteger(), nullable=False),
    sa.Column('period_down', sa.BigInteger(), nullable=False),
    sa.Column('total_up', sa.BigInteger(), nullable=False),
    sa.Column('total_down', sa.BigInteger(), nullable=False),
    sa.Column('sub_token', sa.String(), nullable=False),
    sa.Column('last_login_at', sa.DateTime(), nullable=True),
    sa.Column('deleted_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("kind IN ('normal', 'system')", name=op.f('ck_users_kind')),
    sa.CheckConstraint("reset_mode IN ('none', 'monthly_day', 'monthly_created', 'weekly', 'every_n_days')", name=op.f('ck_users_reset_mode')),
    sa.CheckConstraint("status IN ('active', 'disabled', 'expired', 'quota_exhausted')", name=op.f('ck_users_status')),
    sa.CheckConstraint('length(sub_token) = 64', name=op.f('ck_users_token')),
    sa.CheckConstraint('period_up >= 0 AND period_down >= 0 AND total_up >= 0 AND total_down >= 0', name=op.f('ck_users_usage')),
    sa.CheckConstraint('quota_bytes IS NULL OR quota_bytes > 0', name=op.f('ck_users_quota')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('sub_token', name=op.f('uq_users_sub_token')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_users_next_reset_at'), ['next_reset_at'], unique=False)
        batch_op.create_index('uq_users_username_alive', ['username'], unique=True, sqlite_where=sa.text('deleted_at IS NULL'))

    op.create_table('admin_recovery_codes',
    sa.Column('admin_id', sa.Integer(), nullable=False),
    sa.Column('code_hash', sa.String(), nullable=False),
    sa.Column('used_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.ForeignKeyConstraint(['admin_id'], ['admins.id'], name=op.f('fk_admin_recovery_codes_admin_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_admin_recovery_codes')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('admin_recovery_codes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_admin_recovery_codes_admin_id'), ['admin_id'], unique=False)

    op.create_table('jobs',
    sa.Column('queue', sa.String(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('dedupe_key', sa.String(), nullable=True),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('state', sa.String(), nullable=False),
    sa.Column('stage', sa.String(), nullable=False),
    sa.Column('message', sa.String(), nullable=True),
    sa.Column('actor', sa.String(), nullable=False),
    sa.Column('revision_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('started_at', sa.DateTime(), nullable=True),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.CheckConstraint("queue IN ('config', 'probe')", name=op.f('ck_jobs_queue')),
    sa.CheckConstraint("state IN ('queued', 'running', 'succeeded', 'failed', 'interrupted')", name=op.f('ck_jobs_state')),
    sa.ForeignKeyConstraint(['revision_id'], ['config_revisions.id'], name=op.f('fk_jobs_revision_id'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jobs')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_jobs_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_jobs_state'), ['state'], unique=False)
        batch_op.create_index('uq_jobs_queued_key', ['queue', 'dedupe_key'], unique=True, sqlite_where=sa.text("state = 'queued' AND dedupe_key IS NOT NULL"))

    op.create_table('lines',
    sa.Column('node_id', sa.Integer(), nullable=False),
    sa.Column('display_name', sa.String(), nullable=True),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('sort_order', sa.BigInteger(), nullable=False),
    sa.Column('deleted_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['node_id'], ['nodes.id'], name=op.f('fk_lines_node_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_lines')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('lines', schema=None) as batch_op:
        batch_op.create_index('uq_lines_node_id_alive', ['node_id'], unique=True, sqlite_where=sa.text('deleted_at IS NULL'))

    op.create_table('node_status',
    sa.Column('node_id', sa.Integer(), nullable=False),
    sa.Column('state', sa.String(), nullable=False),
    sa.Column('latency_ms', sa.BigInteger(), nullable=True),
    sa.Column('ok_count', sa.BigInteger(), nullable=False),
    sa.Column('fail_count', sa.BigInteger(), nullable=False),
    sa.Column('checked_at', sa.DateTime(), nullable=True),
    sa.Column('resolved_ip', sa.String(), nullable=True),
    sa.Column('resolved_at', sa.DateTime(), nullable=True),
    sa.Column('exit_ip', sa.String(), nullable=True),
    sa.Column('exit_checked_at', sa.DateTime(), nullable=True),
    sa.CheckConstraint("state IN ('unknown', 'ok', 'watching', 'offline')", name=op.f('ck_node_status_state')),
    sa.ForeignKeyConstraint(['node_id'], ['nodes.id'], name=op.f('fk_node_status_node_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('node_id', name=op.f('pk_node_status'))
    )
    op.create_table('pools',
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('keyword', sa.String(), nullable=False),
    sa.Column('fallback_type', sa.String(), nullable=False),
    sa.Column('fallback_node_id', sa.Integer(), nullable=True),
    sa.Column('is_system', sa.Boolean(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("(fallback_type = 'block' AND fallback_node_id IS NULL) OR (fallback_type = 'node' AND fallback_node_id IS NOT NULL)", name=op.f('ck_pools_fallback')),
    sa.ForeignKeyConstraint(['fallback_node_id'], ['nodes.id'], name=op.f('fk_pools_fallback_node_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_pools')),
    sa.UniqueConstraint('name', name=op.f('uq_pools_name')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('pools', schema=None) as batch_op:
        batch_op.create_index('uq_pools_system', ['is_system'], unique=True, sqlite_where=sa.text('is_system = 1'))

    op.create_table('sessions',
    sa.Column('token_hash', sa.String(), nullable=False),
    sa.Column('admin_id', sa.Integer(), nullable=True),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('password_version', sa.BigInteger(), nullable=False),
    sa.Column('csrf_token', sa.String(), nullable=False),
    sa.Column('ip', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(), nullable=False),
    sa.Column('expires_at', sa.DateTime(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.CheckConstraint('(admin_id IS NULL) <> (user_id IS NULL)', name=op.f('ck_sessions_owner')),
    sa.ForeignKeyConstraint(['admin_id'], ['admins.id'], name=op.f('fk_sessions_admin_id'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_sessions_user_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sessions')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_sessions_token_hash')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_sessions_admin_id'), ['admin_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_sessions_expires_at'), ['expires_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_sessions_user_id'), ['user_id'], unique=False)

    op.create_table('tutorial_images',
    sa.Column('tutorial_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('mime', sa.String(), nullable=False),
    sa.Column('data', sa.LargeBinary(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.CheckConstraint('length(data) <= 1048576', name=op.f('ck_tutorial_images_size')),
    sa.ForeignKeyConstraint(['tutorial_id'], ['tutorials.id'], name=op.f('fk_tutorial_images_tutorial_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_tutorial_images')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('tutorial_images', schema=None) as batch_op:
        batch_op.create_index('uq_tutorial_images_name', ['tutorial_id', 'name'], unique=True)

    op.create_table('dns_servers',
    sa.Column('sort_order', sa.BigInteger(), nullable=False),
    sa.Column('address', sa.String(), nullable=False),
    sa.Column('domains', sa.JSON(), nullable=False),
    sa.Column('skip_fallback', sa.Boolean(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.Column('outlet_type', sa.String(), nullable=False),
    sa.Column('outlet_node_id', sa.Integer(), nullable=True),
    sa.Column('outlet_pool_id', sa.Integer(), nullable=True),
    sa.CheckConstraint("(outlet_type = 'node' AND outlet_node_id IS NOT NULL AND outlet_pool_id IS NULL) OR (outlet_type = 'pool' AND outlet_node_id IS NULL AND outlet_pool_id IS NOT NULL)", name=op.f('ck_dns_servers_outlet')),
    sa.ForeignKeyConstraint(['outlet_node_id'], ['nodes.id'], name=op.f('fk_dns_servers_outlet_node_id')),
    sa.ForeignKeyConstraint(['outlet_pool_id'], ['pools.id'], name=op.f('fk_dns_servers_outlet_pool_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_dns_servers')),
    sqlite_autoincrement=True
    )
    op.create_table('pool_members',
    sa.Column('pool_id', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['node_id'], ['nodes.id'], name=op.f('fk_pool_members_node_id')),
    sa.ForeignKeyConstraint(['pool_id'], ['pools.id'], name=op.f('fk_pool_members_pool_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('pool_id', 'node_id', name=op.f('pk_pool_members'))
    )
    op.create_table('ports',
    sa.Column('port', sa.BigInteger(), nullable=False),
    sa.Column('alias', sa.String(), nullable=False),
    sa.Column('sniffing', sa.Boolean(), nullable=False),
    sa.Column('sniff_route_only', sa.Boolean(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('deleted_at', sa.DateTime(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.Column('outlet_type', sa.String(), nullable=False),
    sa.Column('outlet_node_id', sa.Integer(), nullable=True),
    sa.Column('outlet_pool_id', sa.Integer(), nullable=True),
    sa.CheckConstraint("(outlet_type = 'node' AND outlet_node_id IS NOT NULL AND outlet_pool_id IS NULL) OR (outlet_type = 'pool' AND outlet_node_id IS NULL AND outlet_pool_id IS NOT NULL) OR (outlet_type = 'block' AND outlet_node_id IS NULL AND outlet_pool_id IS NULL)", name=op.f('ck_ports_outlet')),
    sa.CheckConstraint('port BETWEEN 1 AND 65535', name=op.f('ck_ports_port')),
    sa.ForeignKeyConstraint(['outlet_node_id'], ['nodes.id'], name=op.f('fk_ports_outlet_node_id')),
    sa.ForeignKeyConstraint(['outlet_pool_id'], ['pools.id'], name=op.f('fk_ports_outlet_pool_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ports')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('ports', schema=None) as batch_op:
        batch_op.create_index('uq_ports_port_alive', ['port'], unique=True, sqlite_where=sa.text('deleted_at IS NULL'))

    op.create_table('grants',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('port_id', sa.Integer(), nullable=True),
    sa.Column('line_id', sa.Integer(), nullable=True),
    sa.Column('target_name', sa.String(), nullable=False),
    sa.Column('uuid', sa.String(), nullable=False),
    sa.Column('tag', sa.String(), nullable=True),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('revoked_at', sa.DateTime(), nullable=True),
    sa.Column('revoke_reason', sa.String(), nullable=True),
    sa.Column('revoke_revision_id', sa.Integer(), nullable=True),
    sa.Column('base_up', sa.BigInteger(), nullable=False),
    sa.Column('base_down', sa.BigInteger(), nullable=False),
    sa.Column('process_epoch', sa.BigInteger(), nullable=False),
    sa.Column('total_up', sa.BigInteger(), nullable=False),
    sa.Column('total_down', sa.BigInteger(), nullable=False),
    sa.Column('quiet_rounds', sa.BigInteger(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.CheckConstraint("(kind = 'port' AND line_id IS NULL AND (active = 0 OR port_id IS NOT NULL)) OR (kind = 'line' AND port_id IS NULL AND (active = 0 OR line_id IS NOT NULL))", name=op.f('ck_grants_target')),
    sa.CheckConstraint('active = 1 OR revoked_at IS NOT NULL', name=op.f('ck_grants_revoked')),
    sa.CheckConstraint('base_up >= 0 AND base_down >= 0 AND total_up >= 0 AND total_down >= 0', name=op.f('ck_grants_usage')),
    sa.ForeignKeyConstraint(['line_id'], ['lines.id'], name=op.f('fk_grants_line_id')),
    sa.ForeignKeyConstraint(['port_id'], ['ports.id'], name=op.f('fk_grants_port_id')),
    sa.ForeignKeyConstraint(['revoke_revision_id'], ['config_revisions.id'], name=op.f('fk_grants_revoke_revision_id'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_grants_user_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_grants')),
    sa.UniqueConstraint('tag', name=op.f('uq_grants_tag')),
    sa.UniqueConstraint('uuid', name=op.f('uq_grants_uuid')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('grants', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_grants_line_id'), ['line_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_grants_port_id'), ['port_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_grants_user_id'), ['user_id'], unique=False)
        batch_op.create_index('uq_grants_user_line_active', ['user_id', 'line_id'], unique=True, sqlite_where=sa.text('active = 1 AND line_id IS NOT NULL'))
        batch_op.create_index('uq_grants_user_port_active', ['user_id', 'port_id'], unique=True, sqlite_where=sa.text('active = 1 AND port_id IS NOT NULL'))

    op.create_table('rules',
    sa.Column('port_id', sa.Integer(), nullable=True),
    sa.Column('sort_order', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('match_all', sa.Boolean(), nullable=False),
    sa.Column('domains', sa.JSON(), nullable=False),
    sa.Column('ips', sa.JSON(), nullable=False),
    sa.Column('outlet_ip', sa.String(), nullable=True),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.Column('outlet_type', sa.String(), nullable=False),
    sa.Column('outlet_node_id', sa.Integer(), nullable=True),
    sa.Column('outlet_pool_id', sa.Integer(), nullable=True),
    sa.CheckConstraint("(match_all = 1 AND domains = '[]' AND ips = '[]') OR (match_all = 0 AND (domains <> '[]' OR ips <> '[]'))", name=op.f('ck_rules_condition')),
    sa.CheckConstraint("(outlet_type = 'node' AND outlet_node_id IS NOT NULL AND outlet_pool_id IS NULL AND outlet_ip IS NULL) OR (outlet_type = 'pool' AND outlet_node_id IS NULL AND outlet_pool_id IS NOT NULL AND outlet_ip IS NULL) OR (outlet_type = 'local_ip' AND outlet_node_id IS NULL AND outlet_pool_id IS NULL AND outlet_ip IS NOT NULL) OR (outlet_type = 'block' AND outlet_node_id IS NULL AND outlet_pool_id IS NULL AND outlet_ip IS NULL)", name=op.f('ck_rules_outlet')),
    sa.ForeignKeyConstraint(['outlet_node_id'], ['nodes.id'], name=op.f('fk_rules_outlet_node_id')),
    sa.ForeignKeyConstraint(['outlet_pool_id'], ['pools.id'], name=op.f('fk_rules_outlet_pool_id')),
    sa.ForeignKeyConstraint(['port_id'], ['ports.id'], name=op.f('fk_rules_port_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rules')),
    sqlite_autoincrement=True
    )
    with op.batch_alter_table('rules', schema=None) as batch_op:
        batch_op.create_index('ix_rules_scope', ['port_id', 'sort_order'], unique=False)

    op.create_table('counter_pending',
    sa.Column('grant_id', sa.Integer(), nullable=False),
    sa.Column('process_epoch', sa.BigInteger(), nullable=False),
    sa.Column('base_up', sa.BigInteger(), nullable=False),
    sa.Column('base_down', sa.BigInteger(), nullable=False),
    sa.Column('total_up', sa.BigInteger(), nullable=False),
    sa.Column('total_down', sa.BigInteger(), nullable=False),
    sa.Column('credited_up', sa.BigInteger(), nullable=False),
    sa.Column('credited_down', sa.BigInteger(), nullable=False),
    sa.Column('sampled_up', sa.BigInteger(), nullable=True),
    sa.Column('sampled_down', sa.BigInteger(), nullable=True),
    sa.ForeignKeyConstraint(['grant_id'], ['grants.id'], name=op.f('fk_counter_pending_grant_id'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('grant_id', name=op.f('pk_counter_pending'))
    )
