"""Who did what (N-07). Written in the same transaction as the change itself; passwords, UUIDs and tokens never get in."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from ixr.db.models import AuditLog, Grant, Node, Pool, Port, Rule, Setting, Tutorial, User

SECRET = {"password_hash", "sub_token", "uuid"}
SECRET_PARAMS = {"id"}  # inside a node's params
NOISE = {"id", "tag", "created_at", "updated_at", "password_version", "status", "deleted_at", "next_reset_at", "updated_by",
         "revoked_at", "revoke_revision_id", "quiet_rounds", "period_up", "period_down", "total_up", "total_down", "base_up",
         "base_down", "process_epoch", "last_login_at"}
WATCHED = (User, Grant, Node, Port, Rule, Pool, Setting, Tutorial)
CHANGED = "已修改"


@dataclass(frozen=True)
class Actor:
    type: str  # admin / user / system / anonymous
    name: str
    id: int | None = None
    ip: str | None = None


SYSTEM = Actor("system", "系统")


def name_of(row: Any) -> str | None:
    for field in ("username", "alias", "target_name", "name", "title", "key"):
        if value := getattr(row, field, None):
            return str(value)
    return None


def record(s: Session, actor: Actor, action: str, target: Any = None, *, success: bool = True, **detail: Any) -> None:
    """`target`: the row this is about, if there is one."""
    s.add(AuditLog(actor_type=actor.type, actor=actor.name, ip=actor.ip, action=action, success=success, detail=detail,
                   target_type=getattr(target, "__tablename__", None), target_id=getattr(target, "id", None),
                   target_name=name_of(target)))


def _plain(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field in SECRET:
        return CHANGED
    if field == "params":
        return {k: CHANGED if k in SECRET_PARAMS else v for k, v in value.items()}
    return value.isoformat() if isinstance(value, datetime) else value


@contextmanager
def watch(s: Session):
    """Collects what changes in the watched tables until the block ends: {table, name, fields: {name: [before, after]}}."""
    found: list[dict[str, Any]] = []

    def collect(session, *_):
        for row in [*session.new, *session.dirty]:
            if not isinstance(row, WATCHED):
                continue
            state, fields = inspect(row), {}
            for column in state.mapper.column_attrs:
                history = state.attrs[column.key].history
                if column.key in NOISE or not history.has_changes():
                    continue
                before, after = (list(x or [None])[0] for x in (history.deleted, history.added))
                if before != after:
                    fields[column.key] = [_plain(column.key, before), _plain(column.key, after)]
            if fields:
                found.append({"table": row.__tablename__, "name": name_of(row), "fields": fields})

    event.listen(s, "before_flush", collect)
    try:
        yield found
        s.flush()
    finally:
        event.remove(s, "before_flush", collect)
