"""Reading and writing settings. A missing or invalid value is an error, never a silent default (R-5)."""
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ixr.db.models import Setting
from ixr.settings.registry import SETTINGS, SettingError, check_together


def get_many(s: Session, keys: Iterable[str]) -> dict[str, Any]:
    keys = list(keys)
    for k in keys:
        if k not in SETTINGS:
            raise KeyError(k)
    rows = dict(s.execute(select(Setting.key, Setting.value).where(Setting.key.in_(keys))).all())
    if missing := [k for k in keys if k not in rows]:
        raise SettingError(missing[0], "数据库缺少设置：" + "、".join(missing))
    return {k: SETTINGS[k].clean(rows[k]) for k in keys}


def get(s: Session, key: str) -> Any:
    return get_many(s, [key])[key]


def get_all(s: Session) -> dict[str, Any]:
    values = get_many(s, SETTINGS)
    check_together(values)
    return values


def put(s: Session, changes: Mapping[str, Any], actor: str) -> dict[str, tuple[Any, Any]]:
    """Validate and save; returns {key: (old, new)} for the keys that really changed."""
    if unknown := [k for k in changes if k not in SETTINGS]:
        raise SettingError(unknown[0], "没有这个设置：" + "、".join(unknown))
    current = get_all(s)
    new = {k: SETTINGS[k].clean(v) for k, v in changes.items()}
    check_together(current | new)
    changed = {k: (current[k], v) for k, v in new.items() if v != current[k]}
    for k, (_, v) in changed.items():
        row = s.get_one(Setting, k)
        row.value, row.updated_by = v, actor
    s.flush()
    return changed
