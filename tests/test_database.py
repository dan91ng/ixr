import json
import shutil
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from ixr import revisions
from ixr.db import lifecycle
from ixr.db.engine import DatabaseError
from ixr.db.models import (
    CONFIG_MODELS,
    Base,
    Grant,
    Line,
    Node,
    Pool,
    Port,
    Rule,
    Setting,
    User,
)
from ixr.seed.initial import INITIAL_SETTINGS
from ixr.settings import store
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)


def user(name="alice", **kw):
    return User(username=name, display_name=name, sub_token=uuid.uuid4().hex * 2, **kw)


def node(name="n1", **kw):
    return Node(name=name, address="node.example.com", port=443, params={}, **kw)


def grant(u, **kw):
    return Grant(user_id=u.id, target_name="x", uuid=str(uuid.uuid4()), **kw)


def refused(db, *objs):
    with pytest.raises(IntegrityError), db.write() as s:
        s.add_all(objs)


# ---------- creating, opening, upgrading ----------
def test_create(make_config):
    cfg = make_config()
    lifecycle.create(cfg, {"system.public_url": "https://panel.example.com/"})
    assert cfg.db_path.stat().st_mode & 0o777 == 0o600 and cfg.storage.data_dir.stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in cfg.storage.data_dir.iterdir()) == ["ixr.db", "ixr.lock"]
    db = lifecycle.open_database(cfg)
    with db.read() as s:
        assert store.get(s, "system.public_url") == "https://panel.example.com"
        assert s.scalar(text("PRAGMA journal_mode")) == "wal" and s.scalar(text("PRAGMA foreign_keys")) == 1
    db.close()


def test_create_never_overwrites(cfg):
    before = cfg.db_path.read_bytes()
    with pytest.raises(DatabaseError, match="已存在"):
        lifecycle.create(cfg)
    assert cfg.db_path.read_bytes() == before


def test_failed_create_leaves_nothing(make_config):
    cfg = make_config()
    with pytest.raises(ValueError):
        lifecycle.create(cfg, {"system.public_url": "nonsense"})
    assert not cfg.db_path.exists() and not list(cfg.storage.data_dir.glob("ixr.db*"))


@pytest.mark.parametrize("content", [b"", b"garbage" * 1000, None, "cut", "foreign"])
def test_missing_or_damaged_database_is_an_error_not_a_fresh_start(cfg, content):
    """B-05: the old system replaced unreadable data with defaults."""
    if content is None:
        cfg.db_path.unlink()
    elif content == "cut":
        cfg.db_path.write_bytes(cfg.db_path.read_bytes()[:9000])
    elif content == "foreign":
        cfg.db_path.unlink()
        con = sqlite3.connect(cfg.db_path)
        con.execute("CREATE TABLE other(x)")
        con.close()
    else:
        cfg.db_path.write_bytes(content)
    before = cfg.db_path.read_bytes() if cfg.db_path.exists() else None
    with pytest.raises(DatabaseError):
        lifecycle.open_database(cfg)
    assert (cfg.db_path.read_bytes() if cfg.db_path.exists() else None) == before


def test_missing_setting_is_reported(cfg):
    con = sqlite3.connect(cfg.db_path)
    con.execute("DELETE FROM settings WHERE key='route.hijack_dns'")
    con.commit()
    con.close()
    with pytest.raises(DatabaseError, match="route.hijack_dns"):
        lifecycle.open_database(cfg)


def test_migrations_match_models(db):
    with db.engine.connect() as c:
        assert compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), Base.metadata) == []


def _next_version(tmp_path, body):
    d = tmp_path / "migrations"
    shutil.copytree(lifecycle.MIGRATIONS, d, ignore=shutil.ignore_patterns("__pycache__"))
    (d / "versions/0006_next.py").write_text(
        "import sqlalchemy as sa\nfrom alembic import op\nrevision='0006'\ndown_revision='0005'\n"
        "def upgrade():\n" + body)
    return d


def test_upgrade_keeps_user_values(cfg, db, tmp_path):
    with db.write() as s:
        store.put(s, {"health.interval": 120}, "admin")
        s.add(node())
    db.close()
    d = _next_version(tmp_path, """
    with op.batch_alter_table('nodes') as t:
        t.add_column(sa.Column('remark', sa.String(), nullable=False, server_default=''))
    op.execute("INSERT INTO settings(key, value, updated_at, updated_by) VALUES ('new.key', '5', '2030-01-01', 'system')")
""")
    with pytest.raises(DatabaseError, match="ixr upgrade"):
        lifecycle.open_database(cfg, d)
    assert lifecycle.upgrade(cfg, d) == ("0005", "0006")
    assert lifecycle.upgrade(cfg, d) == ("0006", "0006")
    db2 = lifecycle.open_database(cfg, d)
    with db2.read() as s:
        assert store.get(s, "health.interval") == 120
        assert s.execute(text("SELECT name, remark FROM nodes")).all() == [("n1", "")]
        assert s.scalar(select(Setting.value).where(Setting.key == "new.key")) == 5
    db2.close()
    with pytest.raises(DatabaseError, match="比程序新"):
        lifecycle.upgrade(cfg)


def test_upgrade_from_1_0(cfg, db):
    """0005 on a database of version 1.0: the settings, the address for DN42, and the saved versions."""
    with db.write() as s:
        s.add(node())
        s.flush()
        assert revisions.record(s, "test", "x")
    db.close()
    con = sqlite3.connect(cfg.db_path)
    for t in ("node_tests", "stored_secrets", "alerts"):
        con.execute(f"DROP TABLE {t}")
    for t in ("nodes", "pools"):
        con.execute(f"ALTER TABLE {t} DROP COLUMN test_url")
    con.execute("DELETE FROM settings WHERE key LIKE 'notify.%' OR key IN ('health.test_url', 'health.test_interval', "
                "'stats.test_days', 'subscription.groups', 'subscription.rules')")
    for i, snapshot in con.execute("SELECT id, snapshot FROM config_revisions").fetchall():
        snapshot = json.loads(snapshot)
        for row in snapshot["tables"]["nodes"] + snapshot["tables"]["pools"]:
            del row["test_url"]
        con.execute("UPDATE config_revisions SET snapshot = ? WHERE id = ?", (json.dumps(snapshot), i))
    con.execute("UPDATE alembic_version SET version_num = '0004'")
    con.commit()
    con.close()
    assert lifecycle.upgrade(cfg) == ("0004", "0005")
    db2 = lifecycle.open_database(cfg)
    with db2.write() as s:
        assert store.get_all(s) == INITIAL_SETTINGS
        pools = dict(s.execute(select(Pool.name, Pool.test_url)).all())
        assert pools == {"auto-fast": None, "DN42": "tcp://172.20.0.53:53"}
        assert revisions.record(s, "test", "nothing changed") is None and s.scalar(select(Node.test_url)) is None
    db2.close()


def test_failed_upgrade_changes_nothing(cfg, tmp_path):
    d = _next_version(tmp_path, """
    op.add_column('nodes', sa.Column('remark', sa.String()))
    op.execute("DELETE FROM settings")
    op.execute("SELECT * FROM no_such_table")
""")
    with pytest.raises(DatabaseError, match="保持原样"):
        lifecycle.upgrade(cfg, d)
    db = lifecycle.open_database(cfg)
    with db.read() as s:
        assert "remark" not in [r[1] for r in s.execute(text("PRAGMA table_info(nodes)"))]
    db.close()


def test_maintenance_refuses_while_panel_runs(cfg):
    with lifecycle.exclusive(cfg), pytest.raises(DatabaseError, match="停止面板"):
        lifecycle.upgrade(cfg)


# ---------- transactions and time ----------
def test_write_is_all_or_nothing(db):
    with pytest.raises(RuntimeError), db.write() as s:
        s.add(node())
        s.flush()
        raise RuntimeError
    with db.read() as s:
        assert s.scalars(select(Node)).all() == []


def test_time_is_utc(db):
    local = NOW.astimezone(timezone(timedelta(hours=8)))
    with db.write() as s:
        s.add(user(expires_at=local))
    with db.read() as s:
        assert s.scalar(select(User.expires_at)) == NOW
        assert s.scalar(text("SELECT expires_at FROM users")).startswith("2030-01-02 03:04:05")
    with pytest.raises(Exception, match="timezone"), db.write() as s:
        s.add(user("bob", expires_at=datetime(2030, 1, 1)))  # noqa: DTZ001


# ---------- rules the database itself enforces ----------
def test_names_are_reusable_after_soft_delete(db):
    with db.write() as s:
        s.add_all([user("Alice"), node()])
    refused(db, user("aLICE"))
    refused(db, node())
    with db.write() as s:
        s.scalar(select(User)).deleted_at = NOW
        s.scalar(select(Node)).deleted_at = NOW
    with db.write() as s:
        s.add_all([user("alice"), node()])


def test_ids_are_never_reused(db):
    with db.write() as s:
        n = node()
        s.add(n)
        s.flush()
        first = n.id
        s.delete(n)
    with db.write() as s:
        n = node()
        s.add(n)
        s.flush()
        assert n.id > first


def test_empty_rule_is_refused(db):
    refused(db, Rule(sort_order=1, name="r", outlet_type="block"))
    refused(db, Rule(sort_order=1, name="r", outlet_type="block", match_all=True, ips=["10.0.0.0/8"]))
    with db.write() as s:
        s.add(Rule(sort_order=1, name="r", outlet_type="block", match_all=True))


def test_outlet_must_exist_and_fit_its_type(db):
    ok = dict(sort_order=1, name="r", match_all=True)
    refused(db, Rule(**ok, outlet_type="node"))
    refused(db, Rule(**ok, outlet_type="node", outlet_node_id=999))
    refused(db, Rule(**ok, outlet_type="block", outlet_pool_id=1))
    refused(db, Rule(**ok, outlet_type="direct"))
    refused(db, Port(port=20001, alias="p", outlet_type="local_ip"))
    with db.write() as s:
        s.add(Rule(**ok, outlet_type="local_ip", outlet_ip="203.0.113.5"))


def test_grants(db):
    with db.write() as s:
        u, n, p = user(), node(), Port(port=20001, alias="p", outlet_type="pool", outlet_pool_id=1)
        s.add_all([u, n, p])
        s.flush()
        ln = Line(node_id=n.id)
        s.add(ln)
        s.flush()
        g1, g2 = grant(u, kind="line", line_id=ln.id), grant(u, kind="port", port_id=p.id)
        s.add_all([g1, g2])
        s.flush()
        assert g1.tag == f"u{u.id}.l{ln.id}.g{g1.id}@ixr.local" and g2.tag == f"u{u.id}.p{p.id}.g{g2.id}@ixr.local"
    with db.read() as s:
        assert s.scalar(select(Grant.tag).where(Grant.id == g1.id)) == g1.tag
    refused(db, grant(u, kind="line", line_id=ln.id))  # one active grant per user and target
    refused(db, grant(u, kind="line", port_id=p.id))
    refused(db, grant(u, kind="port"))
    with db.write() as s:  # revoked: may be granted again, and may refer to a target that no longer exists (appendix B)
        g = s.get_one(Grant, g1.id)
        g.active, g.revoked_at = False, NOW
        s.flush()
        s.add_all([grant(u, kind="line", line_id=ln.id), grant(u, kind="line", active=False, revoked_at=NOW)])
    with pytest.raises(IntegrityError), db.write() as s:  # history keeps its target
        s.delete(s.get_one(Line, ln.id))
        s.flush()


def test_only_one_system_pool(db):
    refused(db, Pool(name="second", is_system=True))


def test_versioned_tables():
    assert {m.__tablename__ for m in CONFIG_MODELS} == {
        "nodes", "lines", "ports", "rules", "pools", "pool_members", "dns_servers"}
