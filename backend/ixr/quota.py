"""Quota periods and the status of users (F-62, F-63, N-02)."""
import calendar
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ixr import audit
from ixr.db.models import User
from ixr.db.types import UTC
from ixr.settings import store
from ixr.xray.render import user_status

# mode -> what its value means: (name, smallest, largest); None: takes no value
MODES = {"none": None, "monthly_created": None, "monthly_day": ("每月几号", 1, 31), "weekly": ("星期几", 1, 7),
         "every_n_days": ("间隔天数", 1, 365)}


def _midnight(d: date, zone: ZoneInfo) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=zone).astimezone(UTC)


def _monthly(day: int, after: datetime, zone: ZoneInfo) -> datetime:
    """The next time the month reaches `day`; its last day if the month is shorter."""
    today = after.astimezone(zone).date()
    for step in range(3):
        year, month = divmod(today.year * 12 + today.month - 1 + step, 12)
        found = _midnight(date(year, month + 1, min(day, calendar.monthrange(year, month + 1)[1])), zone)
        if found > after:
            return found
    raise AssertionError("unreachable")


def next_reset(u: User, after: datetime, zone_name: str) -> datetime | None:
    """The first reset later than `after`, at midnight of the system's time zone."""
    zone = ZoneInfo(zone_name)
    if u.reset_mode == "monthly_day":
        return _monthly(u.reset_value, after, zone)
    if u.reset_mode == "monthly_created":
        return _monthly((u.created_at or after).astimezone(zone).day, after, zone)
    today = after.astimezone(zone).date()
    if u.reset_mode == "weekly":
        return _midnight(today + timedelta(days=(u.reset_value - today.isoweekday() - 1) % 7 + 1), zone)
    if u.reset_mode == "every_n_days":
        # Keeps its rhythm: counted from the reset that was due, however late the panel notices.
        start = u.next_reset_at.astimezone(zone).date() if u.next_reset_at else today
        missed = max(0, (today - start).days // u.reset_value)
        return _midnight(start + timedelta(days=(missed + 1) * u.reset_value), zone)
    return None


def clear(u: User, now: datetime) -> None:
    """Totals and history stay (F-63)."""
    u.period_up = u.period_down = 0
    u.status = user_status(u, now)


def run_resets(s: Session, now: datetime) -> None:
    """One reset for each user who is due, no matter how many were missed."""
    due = s.scalars(select(User).where(User.next_reset_at <= now, User.deleted_at.is_(None))).all()
    zone = store.get(s, "system.timezone") if due else ""
    for u in due:
        used = u.period_up + u.period_down
        clear(u, now)
        u.next_reset_at = next_reset(u, now, zone)
        audit.record(s, audit.SYSTEM, "quota_auto_reset", u, used_bytes=used)


def refresh_status(s: Session, now: datetime) -> None:
    for u in s.scalars(select(User).where(User.deleted_at.is_(None))):
        if (status := user_status(u, now)) != u.status:
            audit.record(s, audit.SYSTEM, "status_auto_changed", u, before=u.status, after=status)
            u.status = status
