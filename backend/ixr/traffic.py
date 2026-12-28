"""Turning Xray's counters into usage (F-90 to F-95, N-01). One call of settle() is one transaction.

Xray counts from zero after every start, and a sample may lack a user or a direction. Each grant therefore keeps the counter
values of the last sample (the baseline) and the process they belong to. The rules are those of the old system.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from ixr.db.models import (
    AuditLog,
    CounterPending,
    Grant,
    LoginSession,
    NodeTest,
    TrafficCounter,
    TrafficDaily,
    TrafficHourly,
    User,
)
from ixr.db.types import UTC
from ixr.settings import store

QUIET = 3  # a revoked grant is followed until its counters stood still this many times (B-16)
IX_ENTRY = 0  # the shared IX entry among the ports
Counters = dict[str, dict[str, int]]  # name -> {"up": bytes, "down": bytes}; a direction may be missing


@dataclass(frozen=True)
class Sample:
    process: int  # which Xray process this is; 0: could not be found out
    users: Counters = field(default_factory=dict)  # by the grant's tag
    inbounds: Counters = field(default_factory=dict)
    outbounds: Counters = field(default_factory=dict)


def parse(answer: dict[str, Any], process: int) -> Sample:
    """The answer of `xray api statsquery`. A missing counter stays missing; it is not zero."""
    found: dict[str, Counters] = {"user": {}, "inbound": {}, "outbound": {}}
    for x in answer.get("stat") or []:
        kind, _, rest = x["name"].partition(">>>")
        name, _, way = rest.rpartition(">>>traffic>>>")
        if kind in found and way in ("uplink", "downlink"):
            found[kind].setdefault(name, {})[way.removesuffix("link")] = max(0, int(x.get("value") or 0))
    return Sample(process, found["user"], found["inbound"], found["outbound"])


def _new_bytes(g: Grant, got: dict[str, int], process: int, pending: CounterPending | None) -> tuple[int, int]:
    """Bytes since the last sample. Moves the baseline."""
    base = {"up": g.base_up, "down": g.base_down}
    restarted = bool(process and g.process_epoch and process != g.process_epoch)
    unknown_restart = not process and any(w in got and got[w] < base[w] for w in base)
    if restarted and pending:
        # A direction missing now may have been seen while the process was unknown.
        got = {w: v for w in base if (v := getattr(pending, f"sampled_{w}")) is not None} | got
    delta = {}
    for w, old in base.items():
        old = 0 if restarted or unknown_restart else old
        now = got.get(w, old)
        delta[w] = now if now < old else now - old
        if restarted and pending:
            # Already billed while the process was unknown.
            delta[w] -= getattr(pending, f"credited_{w}")
        setattr(g, f"base_{w}", now)
    # An unidentified process that starts from zero must not be mistaken for the previous one.
    g.process_epoch = 0 if unknown_restart else process or g.process_epoch
    return delta["up"], delta["down"]


def _settle_grant(s: Session, g: Grant, got: dict[str, int], process: int, pending: CounterPending | None) -> tuple[int, int]:
    if pending and any(getattr(pending, f) != getattr(g, f) for f in (
            "process_epoch", "base_up", "base_down", "total_up", "total_down")):
        s.delete(pending)  # belongs to another baseline
        s.flush()
        pending = None
    up, down = _new_bytes(g, got, process, pending)
    g.total_up += up
    g.total_down += down
    if not process and g.process_epoch:
        p = pending or CounterPending(grant_id=g.id, credited_up=0, credited_down=0)
        p.process_epoch, p.base_up, p.base_down, p.total_up, p.total_down = \
            g.process_epoch, g.base_up, g.base_down, g.total_up, g.total_down
        p.credited_up += up
        p.credited_down += down
        p.sampled_up, p.sampled_down = got.get("up", p.sampled_up), got.get("down", p.sampled_down)
        s.add(p)
    elif pending:
        s.delete(pending)
    return up, down


def _settle_wire(s: Session, sample: Sample, now: datetime) -> dict[tuple[str, int], tuple[int, int]]:
    """Ports and nodes. Only for display, so an unidentified process is simply skipped until it is known."""
    if not sample.process:
        return {}
    have = {(c.dimension, c.object_id): c for c in s.scalars(select(TrafficCounter))}
    out = {}
    found = [("port", IX_ENTRY, v) for k, v in sample.inbounds.items() if k == "ix"]
    for dimension, prefix, counters in (("port", "port", sample.inbounds), ("node", "node", sample.outbounds)):
        found += [(dimension, int(m[1]), v) for k, v in counters.items() if (m := re.fullmatch(prefix + r"-(\d{6,})", k))]
    for dimension, i, got in found:
        c = have.get((dimension, i))
        if c is None:
            c = TrafficCounter(dimension=dimension, object_id=i, base_up=0, base_down=0, process_epoch=sample.process,
                               total_up=0, total_down=0, since=now)
            s.add(c)
        delta = []
        for w in ("up", "down"):
            old = getattr(c, f"base_{w}") if c.process_epoch == sample.process else 0
            value = got.get(w, old)
            delta.append(value - old if value >= old else value)
            setattr(c, f"base_{w}", value)
            setattr(c, f"total_{w}", getattr(c, f"total_{w}") + delta[-1])
        c.process_epoch = sample.process
        out[dimension, i] = (delta[0], delta[1])
    return out


def day_start(now: datetime, zone: str) -> datetime:
    return now.astimezone(ZoneInfo(zone)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def settle(s: Session, sample: Sample, now: datetime) -> None:
    pending = {p.grant_id: p for p in s.scalars(select(CounterPending))}
    moved: dict[tuple[str, int], tuple[int, int]] = {}
    people: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for g in s.scalars(select(Grant).where(or_(Grant.active, Grant.quiet_rounds < QUIET))).all():
        up = down = 0
        if got := sample.users.get(g.tag):
            up, down = _settle_grant(s, g, got, sample.process, pending.get(g.id))
        if not g.active:
            g.quiet_rounds = 0 if up or down else g.quiet_rounds + 1
        if up or down:
            moved["grant", g.id] = up, down
            people[g.user_id][0] += up
            people[g.user_id][1] += down
    for u in s.scalars(select(User).where(User.id.in_(list(people)))):
        up, down = moved["user", u.id] = tuple(people[u.id])
        u.total_up += up
        u.total_down += down
        # A correction can be larger than what was used since the quota was last reset.
        u.period_up, u.period_down = max(0, u.period_up + up), max(0, u.period_down + down)
    moved |= _settle_wire(s, sample, now)
    s.flush()
    day = day_start(now, store.get(s, "system.timezone"))
    for table, bucket in ((TrafficHourly, now.replace(minute=0, second=0, microsecond=0)), (TrafficDaily, day)):
        if rows := [{"bucket": bucket, "dimension": d, "object_id": i, "up": up, "down": down}
                    for (d, i), (up, down) in moved.items() if up or down]:
            q = insert(table)
            s.execute(q.on_conflict_do_update(index_elements=["bucket", "dimension", "object_id"], set_={
                "up": table.up + q.excluded.up, "down": table.down + q.excluded.down}), rows)


def clean_up(s: Session, now: datetime) -> None:
    """Rows older than the settings allow."""
    conf = store.get_many(s, ["stats.hourly_days", "stats.daily_days", "stats.audit_days", "stats.test_days"])
    s.execute(delete(TrafficHourly).where(TrafficHourly.bucket < now - timedelta(days=conf["stats.hourly_days"])))
    s.execute(delete(TrafficDaily).where(TrafficDaily.bucket < now - timedelta(days=conf["stats.daily_days"])))
    s.execute(delete(AuditLog).where(AuditLog.at < now - timedelta(days=conf["stats.audit_days"])))
    s.execute(delete(NodeTest).where(NodeTest.at < now - timedelta(days=conf["stats.test_days"])))
    s.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
