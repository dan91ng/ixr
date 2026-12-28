"""Versions, jobs, rollback, and what is left after the panel is killed half-way (spec 8.4, 8.7). Uses the real Xray."""
import json
import os
import signal
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from ixr import config, manage, revisions
from ixr.db import lifecycle
from ixr.db.models import ConfigRevision, Grant, Job, Line, Node, Pool, PoolMember, Port, Rule, User
from ixr.errors import ApiError
from ixr.manage import NodeIn, PortIn, UserIn
from ixr.settings import store
from ixr.xray.apply import Applier
from ixr.xray.render import render
from ixr.xray.runtime import XrayError
from lab import XRAY, PidFileService, free_port
from sqlalchemy import select


class World:
    """A panel without its web side: database, applier and a running Xray."""

    def __init__(self, cfg, d):
        self.cfg, self.db = cfg, lifecycle.open_database(cfg)
        self.service = PidFileService(cfg.xray.config, d / "xray.pid")
        self.a = Applier(cfg, self.db, self.service)

    def do(self, work, **kw):
        """One change, applied. Returns (id, how it was applied, the finished job)."""
        r = self.a.change(work, **kw)
        self.a.run_jobs()
        return getattr(r.value, "id", None), r.mode, self.job(r.job) if r.job else None

    def job(self, i):
        with self.db.read() as s:
            return s.get_one(Job, i)

    def port(self, alias, number=None, **kw):
        body = PortIn(port=number or free_port(), alias=alias, outlet_type="block")
        return self.do(lambda s: manage.save_port(s, self.cfg, body), **kw)

    def user(self, name, **kw):
        return self.do(lambda s: manage.save_user(s, UserIn(username=name, **kw)))[0]

    @property
    def aliases(self):
        with self.db.read() as s:
            return sorted(s.scalars(select(Port.alias).where(Port.deleted_at.is_(None))))

    @property
    def versions(self):
        with self.db.read() as s:
            return list(s.scalars(select(ConfigRevision.state).order_by(ConfigRevision.id)))

    def grants(self, user):
        with self.db.read() as s:
            return {g.target_name: g.active for g in s.scalars(select(Grant).where(Grant.user_id == user))}

    def consistent(self):
        """Database, version, file and the running Xray all say the same."""
        with self.db.read() as s:
            want = render(s, self.cfg.xray.api)
            assert json.loads(self.cfg.xray.config.read_bytes()) == want
            assert revisions.pending(s) == 0
            assert revisions.latest(s, "applied").snapshot == revisions.snapshot(s)
        assert not self.a.marker.exists() and self.a.problem is None and self.a._healthy(), self.service.said()
        for i in want["inbounds"]:
            socket.create_connection(("127.0.0.1", i["port"]), 2).close()
        assert self.a.xray.users("ix") == {c["email"]: c["id"] for i in want["inbounds"] if i["tag"] == "ix"
                                           for c in i["settings"]["clients"]}
        return True


@pytest.fixture
def world(cfg, tmp_path):
    f = tmp_path / "server.toml"
    f.write_text(f.read_text().replace("/opt/ixr/bin/xray", str(XRAY)).replace("127.0.0.1:10086", f"127.0.0.1:{free_port()}"))
    cfg = config.load(f)
    first = lifecycle.open_database(cfg)
    with first.write() as s:
        store.put(s, {"entry.ix_port": free_port()}, "test")
    first.close()
    w = World(cfg, tmp_path)
    try:
        w.a.prepare()
        w.a.align()
        yield w
    finally:
        w.service.stop()
        w.db.close()


def new_node(w, name):
    n = NodeIn(name=name, address="node.example.com", port=443, id=str(uuid.uuid4()), probe_port=free_port())
    return w.do(lambda s: manage.save_node(s, w.cfg, n))[0]


def test_versions_and_jobs(world):
    w = world
    assert w.versions == ["applied"] and w.consistent()
    i, mode, job = w.port("one")
    assert (mode, job.state, job.stage, job.message) == ("restart", "succeeded", "done", None) and job.finished_at
    assert w.versions == ["applied"] * 2 and w.consistent()
    starts = w.service.starts
    # Users are not part of a version; a new alias is, but needs no restart.
    assert w.do(lambda s: manage.save_user(s, UserIn(username="alice", port_ids=[i])))[1] == "users"
    assert len(w.versions) == 2
    with w.db.read() as s:
        number = s.get_one(Port, i).port
    body = PortIn(port=number, alias="renamed", outlet_type="block")
    assert w.do(lambda s: manage.save_port(s, w.cfg, body, i))[1] == "none"
    assert w.do(lambda s: manage.save_port(s, w.cfg, body, i))[1] == "none"  # nothing changed: no new version
    assert w.versions == ["applied"] * 3 and w.service.starts == starts and w.consistent()


def test_asking_before_people_are_disconnected(world):
    w = world
    i = w.port("one", when="ask")[0]  # nobody can be connected yet, so there is nothing to ask
    w.user("alice", port_ids=[i])
    before, starts = w.versions, w.service.starts
    with pytest.raises(ApiError) as e:
        w.port("two", when="ask")
    assert e.value.code == "restart_needed" and w.aliases == ["one"] and w.versions == before and w.service.starts == starts


def test_save_now_apply_later(world):
    w = world
    a = w.port("a")[0]
    alice = w.user("alice", port_ids=[a])
    starts = w.service.starts
    assert w.port("b", when="later")[1] == w.port("c", when="later")[1] == "saved"
    assert w.versions[-2:] == ["pending"] * 2 and w.service.starts == starts
    # Meanwhile users still change at once, without the waiting changes.
    w.do(lambda s: manage.save_user(s, UserIn(username="alice", enabled=False), alice))
    tag = f"port-{a:06d}"
    assert w.a.xray.users(tag) == {} and w.service.starts == starts
    w.a.tick()
    assert w.versions[-2:] == ["pending"] * 2 and w.service.starts == starts
    # So does taking away a port together with its grants: nobody keeps using it until the restart.
    w.do(lambda s: manage.save_user(s, UserIn(username="alice", enabled=True), alice))
    assert len(w.a.xray.users(tag)) == 1
    assert w.do(lambda s: manage.delete_port(s, a, True), when="later")[1] == "saved"
    assert w.a.xray.users(tag) == {}
    job = w.a.apply()
    assert w.a.apply() == job  # a second request joins the one that is waiting
    w.a.run_jobs()
    assert w.job(job).stage == "done" and w.service.starts == starts + 1 and w.aliases == ["b", "c"] and w.consistent()
    with pytest.raises(ApiError, match="没有等待应用的修改"):
        w.a.apply()


def test_undoing_a_waiting_change_needs_no_restart(world):
    w = world
    starts = w.service.starts
    i = w.port("a", when="later")[0]
    assert w.do(lambda s: manage.delete_port(s, i, False))[1] == "none"
    assert set(w.versions) == {"applied"} and w.service.starts == starts and w.consistent()


def test_failed_start_returns_to_the_last_good_version(world):
    """Together with what was deleted in the same go: the port, its rule and the users' access to it."""
    w = world
    a = w.port("a")[0]
    alice, bob = w.user("alice", port_ids=[a]), w.user("bob", port_ids=[a])
    w.do(lambda s: s.add(Rule(port_id=a, sort_order=1, name="r", ips=["203.0.113.0/24"], outlet_type="block")))
    good = w.cfg.xray.config.read_bytes()
    w.do(lambda s: manage.delete_port(s, a, True), when="later")
    assert w.grants(alice) == {"a": False}
    w.do(lambda s: manage.delete_user(s, bob))
    carol = None
    with socket.socket() as thief:
        thief.bind(("0.0.0.0", 0))
        late = w.port("late", thief.getsockname()[1], when="later")[0]
        carol = w.user("carol", port_ids=[late])  # was given something that will not exist
        job = w.a.apply()
        w.a.run_jobs()
    job = w.job(job)
    assert (job.state, job.stage) == ("failed", "rolled_back") and "已恢复到上一个版本" in job.message
    assert w.aliases == ["a"] and w.versions[-2:] == ["rolled_back"] * 2 and w.consistent()
    assert w.grants(alice) == {"a": True} and w.grants(bob) == {"a": False} and w.grants(carol) == {"late": False}
    now, before = json.loads(w.cfg.xray.config.read_bytes()), json.loads(good)
    assert now["routing"] == before["routing"]
    assert [c["email"] for c in now["inbounds"][0]["settings"]["clients"]] == [f"u{alice}.p{a}.g1@ixr.local"]
    # The next change starts from the restored state.
    assert w.port("b")[2].stage == "done" and w.aliases == ["a", "b"] and w.consistent()


def test_refused_configuration_is_not_saved(world):
    w = world
    before, versions = w.cfg.xray.config.read_bytes(), w.versions
    with pytest.raises(XrayError, match="geosite|nonsense"):
        w.do(lambda s: s.add(Rule(sort_order=1, name="bad", domains=["geosite:nonsense"], outlet_type="block")) or w.port)
        w.port("x")
    if w.versions != versions:  # without a port the rule is not part of the configuration; the port made it so
        assert w.aliases == []
    assert w.cfg.xray.config.read_bytes() == before and w.a._healthy()


def test_restoring_an_old_version(world):
    w = world
    a, b = new_node(w, "A"), new_node(w, "B")
    w.do(lambda s: manage.set_line(s, a, True, False))
    p = w.port("one")[0]

    def more(s):
        s.add(pool := Pool(name="P", fallback_type="node", fallback_node_id=a))
        s.flush()
        s.add(PoolMember(pool_id=pool.id, node_id=b))
        port = s.get_one(Port, p)
        port.outlet_type, port.outlet_pool_id = "pool", pool.id
        s.add(Rule(port_id=p, sort_order=1, name="r", ips=["203.0.113.0/24"], outlet_type="pool", outlet_pool_id=pool.id))
    w.do(more)
    with w.db.read() as s:
        wanted = revisions.latest(s)
        line = s.scalar(select(Line.id))

    # Afterwards nearly everything changes, and names and numbers are used again by other rows.
    def upheaval(s):
        s.execute(Rule.__table__.delete())
        s.execute(PoolMember.__table__.delete())
        port = s.get_one(Port, p)
        port.outlet_type, port.outlet_pool_id = "block", None
        s.flush()
        s.execute(Pool.__table__.delete().where(Pool.name == "P"))
        s.expire_all()
    w.do(upheaval)
    w.do(lambda s: manage.delete_node(s, a, True))
    again = new_node(w, "A")
    w.do(lambda s: manage.set_line(s, again, True, False))
    with w.db.read() as s:
        line2 = s.scalar(select(Line.id).where(Line.node_id == again))
    late = w.port("late")[0]

    def new_pool(s):
        s.add(pool := Pool(name="Q"))
        s.flush()
        port = s.get_one(Port, late)
        port.outlet_type, port.outlet_pool_id = "pool", pool.id
    w.do(new_pool)
    alice = w.user("alice", port_ids=[p, late], line_ids=[line2])

    def back(s):
        revisions.restore(s, s.get_one(ConfigRevision, wanted.id).snapshot)
        manage.revoke(lost := revisions.lost_grants(s), "x")
        assert sorted(g.target_name for g in lost) == ["A", "late"]
    assert w.do(back, summary="back")[2].stage == "done" and w.consistent()
    with w.db.read() as s:
        assert revisions.snapshot(s) == wanted.snapshot
        assert s.get_one(Node, a).deleted_at is None and s.get_one(Node, again).deleted_at is not None
        assert s.get_one(Line, line).deleted_at is None and s.get_one(Port, late).deleted_at is not None
        assert s.connection().exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert s.get_one(User, alice).deleted_at is None
    assert w.grants(alice) == {"one": True, "late": False, "A": False}


def test_old_versions_are_cleared_away(world):
    w = world
    p = w.port("p0")[0]
    with w.db.read() as s:
        number = s.get_one(Port, p).port
    for n in range(1, revisions.KEEP + 5):
        w.a.change(lambda s, n=n: manage.save_port(s, w.cfg, PortIn(port=number, alias=f"p{n}", outlet_type="block"), p))
    assert len(w.versions) == revisions.KEEP and w.consistent()


@pytest.mark.parametrize("moment", ["saved", "marked", "written", "stopped", "restarted", "checked", "recorded",
                                    "rolling back", "rolled back"])
def test_killed_half_way(world, tmp_path, moment):
    """Spec 8.7: kill the panel at every step; after the next start everything agrees again."""
    w = world
    a = w.port("a")[0]
    w.user("alice", port_ids=[a])
    fails = moment.startswith("roll")
    with socket.socket() as thief:
        thief.bind(("0.0.0.0", 0))
        port = thief.getsockname()[1] if fails else free_port()
        child = [sys.executable, Path(__file__).with_name("crash_child.py"), tmp_path / "server.toml", moment, str(port)]
        r = subprocess.run(child, capture_output=True, text=True, timeout=60)
        assert r.returncode == -signal.SIGKILL, r.stderr
        after = World(w.cfg, tmp_path)  # what a new start of the panel does
        after.a.prepare()
        after.a.align()
    with after.db.read() as s:
        states = list(s.scalars(select(Job.state).order_by(Job.id)))
    assert states[-1] == "interrupted" and "queued" not in states and "running" not in states
    assert after.aliases == (["a"] if fails else ["a", "late"])
    if moment == "rolling back":  # tried again, failed again, went back: the administrator is told
        assert "已恢复到上一个版本" in after.a.problem
        after.a.problem = None
    assert after.versions[-1] == ("rolled_back" if fails else "applied") and after.consistent()
    assert len(after.a.xray.users(f"port-{a:06d}")) == 1
    assert after.port("b")[2].stage == "done"
    os.kill(after.service.pid(), 0)
    after.db.close()
