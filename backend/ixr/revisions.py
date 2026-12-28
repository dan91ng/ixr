"""Versions of the configuration (the ★ tables and settings): taking, comparing and restoring snapshots (spec 5.3, 8.4).

A snapshot holds the rows that exist, not the soft-deleted ones. Restoring never removes a node, line or port physically,
because grants and traffic records refer to them.
"""
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, func, insert, or_, select, text, update
from sqlalchemy.orm import Session

from ixr.db.models import CONFIG_MODELS, ConfigRevision, DnsServer, Grant, Line, Node, Pool, PoolMember, Port, Rule, Setting, User
from ixr.db.types import UtcDateTime, utcnow
from ixr.manage import revoke
from ixr.settings import store
from ixr.settings.registry import SETTINGS

KEEP = 50
SOFT = (Node, Line, Port)  # have deleted_at
HARD = (Pool, PoolMember, DnsServer, Rule)
XRAY_SETTINGS = [k for k, spec in SETTINGS.items() if spec.xray]
assert set(SOFT + HARD) == set(CONFIG_MODELS)  # noqa: S101 - a new ★ table must be handled here


def snapshot(s: Session) -> dict[str, Any]:
    s.flush()
    tables = {}
    for m in SOFT + HARD:
        t = m.__table__
        q = select(*(c for c in t.c if c.name != "deleted_at")).order_by(*t.primary_key)
        if m in SOFT:
            q = q.where(t.c.deleted_at.is_(None))
        tables[t.name] = [{k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}
                          for row in s.execute(q).mappings()]
    return {"tables": tables, "settings": store.get_many(s, XRAY_SETTINGS)}


def restore(s: Session, snap: dict[str, Any]) -> None:
    """Bring the ★ tables and settings back to `snap`. Grants are not touched; see lost_grants()."""
    s.flush()
    s.execute(text("PRAGMA defer_foreign_keys=ON"))  # until the commit, while pools are taken out and put back

    def rows(m):
        t = m.__table__  # columns that a later version of the program dropped are ignored
        return [{k: datetime.fromisoformat(v) if v and isinstance(t.c[k].type, UtcDateTime) else v
                 for k, v in row.items() if k in t.c} for row in snap["tables"][t.name]]

    # Everything goes first, so that names and port numbers are free when the old rows return.
    for m in SOFT:
        t = m.__table__
        s.execute(update(t).where(t.c.deleted_at.is_(None)).values(deleted_at=utcnow(), updated_at=t.c.updated_at))
    for m in reversed(HARD):
        s.execute(delete(m.__table__))
    for m in HARD:
        for row in rows(m):
            s.execute(insert(m.__table__).values(row))
    for m in SOFT:
        t = m.__table__
        for row in rows(m):
            if s.execute(update(t).where(t.c.id == row["id"]).values(**row, deleted_at=None)).rowcount != 1:
                raise RuntimeError(f"{t.name} {row['id']} is missing")
    # Ports that are gone may still name a pool that has just disappeared.
    s.execute(update(Port.__table__).where(Port.deleted_at.is_not(None), Port.outlet_pool_id.is_not(None),
                                           Port.outlet_pool_id.not_in(select(Pool.id)))
              .values(outlet_type="block", outlet_pool_id=None))
    s.expire_all()
    for k, v in snap["settings"].items():
        if k in XRAY_SETTINGS and (row := s.get(Setting, k)) and row.value != v:
            row.value = v
    s.flush()


def lost_grants(s: Session) -> list[Grant]:
    """Active grants whose port or line does not exist (any more)."""
    ports = select(Port.id).where(Port.deleted_at.is_(None))
    lines = select(Line.id).where(Line.deleted_at.is_(None), Line.enabled)
    # By kind: SQLite calls "NULL NOT IN (nothing)" true, which would hit every port grant while there are no lines.
    gone = or_(and_(Grant.kind == "port", Grant.port_id.not_in(ports)), and_(Grant.kind == "line", Grant.line_id.not_in(lines)))
    return list(s.scalars(select(Grant).where(Grant.active, gone).order_by(Grant.id)))


def latest(s: Session, *states: str) -> ConfigRevision | None:
    return s.scalar(select(ConfigRevision).where(ConfigRevision.state.in_(states or ("pending", "applied")))
                    .order_by(ConfigRevision.id.desc()).limit(1))


def pending(s: Session) -> int:
    return s.scalar(select(func.count()).select_from(ConfigRevision).where(ConfigRevision.state == "pending"))


def record(s: Session, actor: str, summary: str) -> ConfigRevision | None:
    """A new version, unless the configuration is what the latest one says."""
    snap, last = snapshot(s), latest(s)
    if last and last.snapshot == snap:
        return None
    rev = ConfigRevision(actor=actor, summary=summary[:200], snapshot=snap)
    s.add(rev)
    s.flush()
    keep = select(ConfigRevision.id).order_by(ConfigRevision.id.desc()).limit(KEEP)
    good = latest(s, "applied")
    s.execute(delete(ConfigRevision).where(ConfigRevision.id.not_in(keep), ConfigRevision.state != "pending",
                                           ConfigRevision.id != (good.id if good else 0)))
    return rev


def mark_applied(s: Session) -> None:
    """What runs now contains every change saved so far."""
    s.execute(update(ConfigRevision).where(ConfigRevision.state == "pending").values(state="applied", applied_at=utcnow()))


def roll_back(s: Session) -> bool:
    """Return to the last version that worked, with the grants that were revoked since. False: there is nothing to undo."""
    target = latest(s, "applied") or s.scalar(select(ConfigRevision).order_by(ConfigRevision.id).limit(1))
    undone = list(s.scalars(select(ConfigRevision).where(ConfigRevision.state == "pending",
                                                         ConfigRevision.id > (target.id if target else 0))))
    if not undone:
        return False
    restore(s, target.snapshot)
    revoke(lost_grants(s), "配置已回滚，目标不存在")
    for g in s.scalars(select(Grant).where(Grant.revoke_revision_id.in_([r.id for r in undone]), Grant.active.is_(False))).all():
        same = select(Grant.id).where(Grant.active, Grant.user_id == g.user_id, Grant.port_id.is_(g.port_id),
                                      Grant.line_id.is_(g.line_id))
        if s.get_one(User, g.user_id).deleted_at is None and s.scalar(same) is None:
            g.active, g.revoked_at, g.revoke_reason, g.revoke_revision_id, g.quiet_rounds = True, None, None, None, 0
            s.flush()
    for r in undone:
        r.state = "rolled_back"
    s.flush()
    return True
