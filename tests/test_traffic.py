"""Settlement, quota periods and status. The first part is ported from the old system's AccountingTests (F-92)."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from ixr import manage, quota, traffic
from ixr.db.models import AuditLog, CounterPending, Grant, Line, Node, Port, TrafficCounter, TrafficDaily, TrafficHourly, User
from ixr.settings import store
from ixr.traffic import Sample, parse, settle
from sqlalchemy import func, select

NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def world(db):
    return World(db)


class World:
    """One user with a port and a line. Like in the old tests both get the same counters."""

    def __init__(self, db, quota_bytes=300):
        self.db, self.now = db, NOW
        with db.write() as s:
            u = User(username="fixture", display_name="F", sub_token="a" * 64, quota_bytes=quota_bytes)
            n = Node(name="n", address="node.example.com", port=1, params={})
            p = Port(port=20001, alias="p", outlet_type="block")
            s.add_all([u, n, p])
            s.flush()
            x = Line(node_id=n.id)
            s.add(x)
            s.flush()
            grants = [Grant(user_id=u.id, target_name="x", uuid=str(uuid.uuid4()), process_epoch=7, **kw)
                      for kw in ({"kind": "port", "port_id": p.id}, {"kind": "line", "line_id": x.id})]
            s.add_all(grants)
            s.flush()
            self.user, self.ids, self.tags = u.id, [g.id for g in grants], [g.tag for g in grants]

    def sample(self, up=None, down=None, process=7, *, only=None, **more):
        got = {k: v for k, v in (("up", up), ("down", down)) if v is not None}
        users = {t: got for t in ([self.tags[only]] if only is not None else self.tags)} if got else {}
        with self.db.write() as s:
            settle(s, Sample(process, users, **more), self.now)
            quota.refresh_status(s, self.now)

    def grant(self, i=0):
        with self.db.read() as s:
            g = s.get_one(Grant, self.ids[i])
            return g.total_up + g.total_down, g.base_up, g.base_down, g.process_epoch

    def both(self):
        assert self.grant(0) == self.grant(1)
        return self.grant(0)

    @property
    def status(self):
        with self.db.read() as s:
            return s.get_one(User, self.user).status

    def used(self):
        with self.db.read() as s:
            u = s.get_one(User, self.user)
            return u.period_up + u.period_down


# ---------- ported ----------
def test_missing_user_or_direction_does_not_duplicate_traffic(world):
    world.sample(100, 30)
    world.sample()
    world.sample(100, process=0)
    world.sample(100, 30)
    assert world.both() == (130, 100, 30, 7) and world.status == "active"


def test_restart_counts_new_process_even_when_only_one_direction_arrives(world):
    world.sample(20, 30)
    world.sample(process=8)
    world.sample(25, process=8)
    world.sample(25, 35, 8)
    assert world.both() == (110, 25, 35, 8) and world.status == "active"


def test_parser_distinguishes_omission_from_measured_zero():
    raw = {"stat": [{"name": "user>>>u1.p1.g1@ixr.local>>>traffic>>>uplink", "value": "0"},
                    {"name": "inbound>>>port-000001>>>traffic>>>downlink", "value": 5},
                    {"name": "outbound>>>node-000001>>>traffic>>>uplink"}, {"name": "something>>>else"}]}
    assert parse(raw, 3) == Sample(3, {"u1.p1.g1@ixr.local": {"up": 0}}, {"port-000001": {"down": 5}},
                                   {"node-000001": {"up": 0}})
    assert parse({}, 3) == Sample(3)


@pytest.mark.parametrize("i", [0, 1])
@pytest.mark.parametrize("limit, middle, total", [(130, 20, 125), (230, 120, 225)])
def test_restart_with_temporarily_unknown_process_does_not_bill_twice(db, i, limit, middle, total):
    """The new process is seen before it can be identified, with counters below or above the old ones."""
    world = World(db, limit)
    for up, process in ((100, 7), (middle, 0), (25 if middle == 20 else 125, 8)):
        world.sample(up, process=process, only=i)
    assert world.grant(i) == (total, 25 if middle == 20 else 125, 0, 8) and world.status == "active"


def test_unknown_restart_resets_missing_direction_before_process_is_known(world):
    world.sample(100, 30)
    world.sample(20, process=0)
    world.sample(process=8)
    world.sample(down=5, process=8)
    world.sample(25, 8, 8)
    assert world.both() == (163, 25, 8, 8) and world.status == "quota_exhausted"


def test_unknown_process_credit_survives_missing_samples_and_direction(world):
    world.sample(100, 30)
    world.sample(120, process=0)
    world.sample(down=40, process=0)
    world.sample(process=8)
    world.sample(125, process=8)
    world.sample(down=45, process=8)
    assert world.both() == (300, 125, 45, 8) and world.status == "quota_exhausted"


def test_unknown_process_credit_confirmed_as_same_process_is_not_subtracted(world):
    world.sample(100, 30)
    world.sample(120, process=0)
    world.sample(125, process=7)
    world.sample(5, 8, 8)
    assert world.both() == (168, 5, 8, 8)


def test_multiple_unknown_samples_reconcile_only_once(world):
    for up, process in ((100, 7), (120, 0), (123, 0), (125, 8), (125, 8)):
        world.sample(up, process=process)
    assert world.both() == (225, 125, 0, 8)


def test_reconciliation_does_not_reuse_an_unobserved_old_direction(world):
    world.sample(100, 30)
    world.sample(120, process=0)
    world.sample(125, process=8)
    assert world.both() == (255, 125, 0, 8)
    world.sample(down=5, process=8)
    assert world.both() == (260, 125, 5, 8)


def test_another_baseline_invalidates_pending_credit(world):
    world.sample(100)
    world.sample(120, process=0)
    with world.db.write() as s:
        for g in s.scalars(select(Grant)):
            g.base_up, g.total_up = 130, 0
    world.sample(125, process=8)
    assert world.both() == (125, 125, 0, 8)


def test_failure_rolls_back_everything(world):
    world.sample(100)
    with pytest.raises(RuntimeError), world.db.write() as s:
        settle(s, Sample(0, dict.fromkeys(world.tags, {"up": 120})), NOW)
        raise RuntimeError
    with world.db.read() as s:
        assert s.scalar(select(func.count()).select_from(CounterPending)) == 0
    assert world.both() == (100, 100, 0, 7)
    world.sample(125, process=8)
    assert world.both() == (225, 125, 0, 8)


# ---------- new ----------
def test_user_is_the_sum_of_grants_in_every_table(world):
    for up, down, process, hours in ((10, 5, 7, 0), (30, 9, 7, 1), (8, None, 0, 2), (4, 4, 9, 30), (50, 60, 9, 31)):
        world.now = NOW + timedelta(hours=hours)
        world.sample(up, down, process)
        world.sample((up or 0) + 1, down, process, only=1)
    with world.db.read() as s:
        u, grants = s.get_one(User, world.user), s.scalars(select(Grant)).all()
        for way in ("up", "down"):
            assert getattr(u, f"total_{way}") == getattr(u, f"period_{way}") == sum(getattr(g, f"total_{way}") for g in grants)
            for t in (TrafficHourly, TrafficDaily):
                sums = dict(s.execute(select(t.dimension, func.sum(getattr(t, way))).group_by(t.dimension)).all())
                assert sums["user"] == sums["grant"] == getattr(u, f"total_{way}")
        assert s.scalar(select(func.count(TrafficHourly.bucket.distinct()))) == 5
        # Days begin at midnight of the system's time zone: 11:04 and 41 hours later fall on two days in Shanghai.
        assert [b.isoformat() for b in s.scalars(select(TrafficDaily.bucket).distinct().order_by(TrafficDaily.bucket))] == [
            "2030-01-01T16:00:00+00:00", "2030-01-02T16:00:00+00:00"]


def test_revoked_grants_are_followed_until_they_are_quiet(world):
    world.sample(10)
    with world.db.write() as s:
        manage.revoke(s.scalars(select(Grant)).all(), "test")
    for up in (20, 20, 20, 25, 25, 25, 25, 99):  # old connections stay open for a while
        world.sample(up)
    assert world.both()[0] == 25 and world.used() == 50


def test_clearing_and_quota(world):
    world.sample(150, 0)
    assert world.status == "quota_exhausted"
    with world.db.write() as s:
        u = manage.clear_usage(s, world.user)
        assert u.status == "active" and u.period_up == 0 and u.total_up == 300
    world.sample(150, 0)
    assert world.used() == 0
    world.sample(151, 1)
    assert world.used() == 4
    with world.db.read() as s:
        rows = s.scalars(select(AuditLog).where(AuditLog.action == "status_auto_changed")).all()
        assert [(a.actor, a.detail) for a in rows] == [("系统", {"before": "active", "after": "quota_exhausted"})]


def test_ports_and_nodes(world):
    wire = {"inbounds": {"port-000001": {"up": 5, "down": 6}, "ix": {"up": 1}, "probe-000001": {"up": 9}},
            "outbounds": {"node-000001": {"up": 7, "down": 8}, "block": {"up": 9}, "node-1": {"up": 0}}}
    world.sample(**wire)
    world.sample(**wire)
    world.sample(process=0, **wire)
    world.sample(process=8, **wire)
    with world.db.read() as s:
        got = {(c.dimension, c.object_id): (c.total_up, c.total_down) for c in s.scalars(select(TrafficCounter))}
        assert got == {("port", 1): (10, 12), ("port", 0): (2, 0), ("node", 1): (14, 16)}
        assert s.scalar(select(func.sum(TrafficDaily.up)).where(TrafficDaily.dimension == "node")) == 14


def test_old_rows_are_deleted(world):
    world.sample(5)
    world.now = NOW + timedelta(days=100)
    world.sample(6)
    with world.db.write() as s:
        traffic.clean_up(s, world.now)
        assert s.scalar(select(func.count(TrafficHourly.bucket.distinct()))) == 1
        assert s.scalar(select(func.count(TrafficDaily.bucket.distinct()))) == 2


# ---------- quota periods ----------
def at(text):
    return datetime.fromisoformat(text)


@pytest.mark.parametrize("mode, value, now, want", [
    ("none", None, "2030-01-15T10:00+08:00", None),
    ("monthly_day", 20, "2030-01-15T10:00+08:00", "2030-01-20"), ("monthly_day", 15, "2030-01-15T10:00+08:00", "2030-02-15"),
    ("monthly_day", 15, "2030-01-15T00:00+08:00", "2030-02-15"), ("monthly_day", 31, "2030-01-31T00:00+08:00", "2030-02-28"),
    ("monthly_day", 31, "2030-02-28T01:00+08:00", "2030-03-31"), ("monthly_day", 30, "2032-02-01T00:00+08:00", "2032-02-29"),
    ("monthly_day", 1, "2030-12-15T10:00+08:00", "2031-01-01"),
    ("monthly_day", 1, "2030-01-31T17:00+00:00", "2030-03-01"),  # it is already February in Shanghai
    ("monthly_created", None, "2030-06-15T10:00+08:00", "2030-06-30"),
    ("weekly", 1, "2030-01-15T10:00+08:00", "2030-01-21"), ("weekly", 2, "2030-01-15T10:00+08:00", "2030-01-22"),
    ("weekly", 3, "2030-01-15T10:00+08:00", "2030-01-16"), ("every_n_days", 10, "2030-01-15T10:00+08:00", "2030-01-25")])
def test_next_reset(mode, value, now, want):
    u = User(reset_mode=mode, reset_value=value, created_at=at("2030-05-30T20:00+00:00"))  # the 31st in Shanghai
    got = quota.next_reset(u, at(now), "Asia/Shanghai")
    assert (got and got.astimezone(at("2030-01-01T00:00+08:00").tzinfo).isoformat()) == (want and want + "T00:00:00+08:00")


def test_reset_happens_once_however_much_was_missed(db):
    with db.write() as s:
        resets = select(func.count()).select_from(AuditLog).where(AuditLog.action == "quota_auto_reset")
        u = manage.save_user(s, manage.UserIn(username="alice", quota_bytes=10, reset_mode="every_n_days", reset_value=7))
        off = manage.save_user(s, manage.UserIn(username="bob", enabled=False, reset_mode="weekly", reset_value=1))
        old = manage.save_user(s, manage.UserIn(username="carl", expires_at="2001-01-01T00:00", reset_mode="weekly",
                                                reset_value=1))
        for x in (u, off, old):
            x.period_up = 50
        quota.refresh_status(s, NOW)
        first = u.next_reset_at
        quota.run_resets(s, first - timedelta(seconds=1))
        assert (u.status, u.period_up) == ("quota_exhausted", 50)
        before = s.scalar(resets)  # depending on the day of the week the others were due already
        late = first + timedelta(days=23)
        quota.run_resets(s, late)
        assert (u.status, u.period_up, u.next_reset_at) == ("active", 0, first + timedelta(days=28))  # still the same rhythm
        assert (off.status, off.period_up, old.status, old.period_up) == ("disabled", 0, "expired", 0)
        u.period_up = 3
        quota.run_resets(s, late)
        s.flush()
        assert u.period_up == 3
        assert s.scalar(resets) == before + 3


def test_time_zone_moves_the_next_reset(cfg, db):
    with db.write() as s:
        u = manage.save_user(s, manage.UserIn(username="alice", reset_mode="monthly_day", reset_value=1))
        before = u.next_reset_at
        manage.save_settings(s, cfg, {"system.timezone": "UTC"})
        assert abs(u.next_reset_at - before) in [timedelta(days=d, hours=8) for d in (0, 28, 29, 30, 31)]
        assert u.next_reset_at.hour == 0 and store.get(s, "system.timezone") == "UTC"
