"""Usage over time and who used most (N-01). Reads what traffic.settle() has recorded; changes nothing."""
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ixr import manage
from ixr.db.models import Grant, Node, Port, TrafficDaily, TrafficHourly, User
from ixr.db.types import UTC, utcnow
from ixr.errors import ApiError
from ixr.settings import store
from ixr.traffic import IX_ENTRY

HOUR = timedelta(hours=1)
HOURLY_UP_TO = 3  # days; longer spans are shown by day, very long ones by month
DAILY_UP_TO = 92
LONGEST = 3660
TOP = 10
Moved = tuple[int, int]


@dataclass(frozen=True)
class Span:
    unit: str  # hour / day / month
    start: datetime
    end: datetime  # not included
    zone: ZoneInfo

    @property
    def table(self) -> type[TrafficHourly] | type[TrafficDaily]:
        return TrafficHourly if self.unit == "hour" else TrafficDaily

    def slot(self, at: datetime) -> datetime:
        """The column of the chart that a recorded hour or day belongs to."""
        if self.unit == "hour":
            return at
        d = at.astimezone(self.zone).date()
        return _midnight(d.replace(day=1) if self.unit == "month" else d, self.zone)

    def slots(self) -> Iterator[datetime]:
        if self.unit == "hour":
            at = self.start
            while at < self.end:
                yield at
                at += HOUR
            return
        d, last, seen = self.start.astimezone(self.zone).date(), self.end - timedelta(seconds=1), None
        while (at := _midnight(d, self.zone)) <= last:
            if (slot := self.slot(at)) != seen:
                seen = slot
                yield slot
            d += timedelta(days=1)


def _midnight(d: date, zone: ZoneInfo) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=zone).astimezone(UTC)


def span(s: Session, kind: str, since: date | None, until: date | None, now: datetime) -> Span:
    """24h / 7d / 30d / custom. Days are those of the system's time zone and include today."""
    conf = store.get_many(s, ["system.timezone", "stats.hourly_days"])
    zone = ZoneInfo(conf["system.timezone"])
    today, this_hour = now.astimezone(zone).date(), now.replace(minute=0, second=0, microsecond=0)
    if kind == "24h":
        return Span("hour", this_hour - 23 * HOUR, this_hour + HOUR, zone)
    if kind in ("7d", "30d"):
        since, until = today - timedelta(days=int(kind[:-1]) - 1), today
    elif kind != "custom" or since is None or until is None:
        raise ApiError(422, "invalid_input", "请选择开始和结束日期", "since")
    if since > until:
        raise ApiError(422, "invalid_input", "开始日期不能晚于结束日期", "since")
    if since > today:
        raise ApiError(422, "invalid_input", "开始日期不能晚于今天", "since")
    until = min(until, today)
    days = (until - since).days + 1
    if days > LONGEST:
        raise ApiError(422, "invalid_input", "时间范围太长，最多 10 年", "since")
    start, end = _midnight(since, zone), _midnight(until + timedelta(days=1), zone)
    if days <= HOURLY_UP_TO and start > now - timedelta(days=conf["stats.hourly_days"]):
        # In zones with half hours a day begins in the middle of a recorded hour.
        return Span("hour", start.replace(minute=0), min(end, this_hour + HOUR), zone)
    return Span("day" if days <= DAILY_UP_TO else "month", start, end, zone)


def _names(s: Session, dimension: str, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    model = {"user": User, "port": Port, "node": Node}[dimension]
    out = {}
    for x in s.scalars(select(model).where(model.id.in_(list(ids)))):
        name = x.display_name if dimension == "user" else f"{x.alias}（{x.port}）" if dimension == "port" else x.name
        out[x.id] = {"name": name, "deleted": x.deleted_at is not None}
    if dimension == "port":
        out[IX_ENTRY] = {"name": "IX 共享入口", "deleted": False}
    return out


def _sums(s: Session, w: Span, dimension: str, ids: list[int] | None = None) -> dict[int, Moved]:
    t = w.table
    q = select(t.object_id, func.sum(t.up), func.sum(t.down)).where(
        t.dimension == dimension, t.bucket >= w.start, t.bucket < w.end).group_by(t.object_id)
    return {i: (up, down) for i, up, down in s.execute(q if ids is None else q.where(t.object_id.in_(ids)))}


def _by_grant(s: Session, w: Span, user_id: int) -> list[dict[str, Any]]:
    """By port and line; what was taken away and given again is one."""
    grants = {g.id: g for g in s.scalars(select(Grant).where(Grant.user_id == user_id))}
    rows: dict[tuple, dict[str, Any]] = {}
    for i, (up, down) in sorted(_sums(s, w, "grant", list(grants)).items()):
        g = grants[i]
        key = g.kind, g.port_id or g.line_id or g.target_name
        r = rows.setdefault(key, {"id": i, "deleted": True, "up": 0, "down": 0})
        r |= {"kind": g.kind, "name": manage.target_name(s, g), "deleted": r["deleted"] and not g.active,
              "up": r["up"] + up, "down": r["down"] + down}
    return list(rows.values())


def look(request: Request, dimension: str, object_id: int | None, kind: str, since: date | None, until: date | None,
         ) -> dict[str, Any]:
    """The columns of the chart, the total, and the ranking: of all objects, or of one user's ports and lines."""
    if dimension not in ("user", "port", "node"):
        raise ApiError(422, "invalid_input", "不认识这种统计", "dimension")
    with request.app.state.db.read() as s:
        w = span(s, kind, since, until, utcnow())
        t = w.table
        q = select(t.bucket, func.sum(t.up), func.sum(t.down)).where(
            t.dimension == dimension, t.bucket >= w.start, t.bucket < w.end).group_by(t.bucket)
        moved: dict[datetime, list[int]] = defaultdict(lambda: [0, 0])
        for at, up, down in s.execute(q if object_id is None else q.where(t.object_id == object_id)):
            slot = moved[w.slot(at)]
            slot[0] += up
            slot[1] += down
        points = [{"at": at, "up": moved[at][0], "down": moved[at][1]} for at in w.slots()]
        up, down = sum(p["up"] for p in points), sum(p["down"] for p in points)
        rows = []
        if object_id is None:
            sums = _sums(s, w, dimension)
            best = sorted(sums, key=lambda i: -sum(sums[i]))[:TOP]
            names = _names(s, dimension, best)
            rows = [{"id": i, "name": f"编号 {i}", "deleted": True, **names.get(i, {}), "up": sums[i][0], "down": sums[i][1]}
                    for i in best]
        elif dimension == "user":
            rows = _by_grant(s, w, object_id)
        rows = sorted((r for r in rows if r["up"] + r["down"]), key=lambda r: -(r["up"] + r["down"]))[:TOP]
        return {"unit": w.unit, "points": points, "up": up, "down": down, "ranking": rows}
