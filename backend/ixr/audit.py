"""Who did what (N-07). Written in the same transaction as the change itself; passwords, UUIDs and tokens never get in."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from ixr.db.models import AuditLog, DnsServer, Grant, Line, Node, Pool, Port, Rule, Setting, Tutorial, User
from ixr.settings.registry import SETTINGS

SECRET = {"password_hash", "sub_token", "uuid"}
LONG = {"body"}  # a whole text: that it changed is enough
SECRET_PARAMS = {"id"}  # inside a node's params
NOISE = {"id", "tag", "created_at", "updated_at", "password_version", "status", "deleted_at", "next_reset_at", "updated_by",
         "revoked_at", "revoke_revision_id", "quiet_rounds", "period_up", "period_down", "total_up", "total_down", "base_up",
         "base_down", "process_epoch", "last_login_at"}
WATCHED = (User, Grant, Node, Line, Port, Rule, Pool, DnsServer, Setting, Tutorial)
CHANGED = "已修改"


@dataclass(frozen=True)
class Actor:
    type: str  # admin / user / system / anonymous
    name: str
    id: int | None = None
    ip: str | None = None


SYSTEM = Actor("system", "系统")


def name_of(row: Any) -> str | None:
    for field in ("username", "alias", "target_name", "name", "title", "key", "filename", "address"):
        if value := getattr(row, field, None):
            return str(value)
    return None


def record(s: Session, actor: Actor, action: str, target: Any = None, *, success: bool = True, **detail: Any) -> None:
    """`target`: the row this is about, if there is one. `action`: one of ACTIONS."""
    s.add(AuditLog(actor_type=actor.type, actor=actor.name, ip=actor.ip, action=action, success=success, detail=detail,
                   target_type=getattr(target, "__tablename__", None), target_id=getattr(target, "id", None),
                   target_name=name_of(target)))


def _plain(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field in SECRET | LONG:
        return CHANGED
    if field == "downloads":
        return [f"{x['label']} {x['url']}" for x in value]
    if field == "params":
        return {k: CHANGED if k in SECRET_PARAMS else v for k, v in value.items()}
    return value.isoformat() if isinstance(value, datetime) else value


def _difference(field: str, before: Any, after: Any) -> list[Any]:
    """Of a node's parameters only those that differ; a new UUID must be visible although it is not shown."""
    a, b = _plain(field, before), _plain(field, after)
    if field == "params" and before and after:
        differ = [k for k in after if before.get(k) != after[k]]
        a, b = {k: a.get(k) for k in differ}, {k: b[k] for k in differ}
    return [a, b]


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
                    fields[column.key] = _difference(column.key, before, after)
            if fields:
                found.append({"table": row.__tablename__, "name": name_of(row), "fields": fields})

    event.listen(s, "before_flush", collect)
    try:
        yield found
        s.flush()
        found += s.info.pop("audit", [])
    finally:
        event.remove(s, "before_flush", collect)


def also(s: Session, row: Any, field: str, before: Any, after: Any) -> None:
    """For changes that watch() cannot see, because they are not in a column of the row."""
    s.info.setdefault("audit", []).append({"table": row.__tablename__, "name": name_of(row), "fields": {field: [before, after]}})


# ---------- for reading ----------
ACTIONS = {
    "admin_login": "管理员登录", "admin_login_failed": "管理员登录失败", "admin_code_refused": "管理员登录验证码错误",
    "admin_password_changed": "修改管理员密码", "admin_password_refused": "管理员密码核对失败",
    "admin_password_reset": "重置管理员密码", "admin_totp_on": "启用两步验证", "admin_totp_off": "停用两步验证",
    "admin_totp_refused": "两步验证码核对失败", "admin_recovery_codes": "重新生成恢复码",
    "user_login": "用户登录", "user_login_failed": "用户登录失败", "user_password_refused": "用户密码核对失败",
    "profile_updated": "用户修改资料", "user_added": "新增用户", "user_changed": "修改用户", "user_deleted": "删除用户",
    "subscription_reset": "重置订阅链接", "usage_cleared": "清零流量", "uuid_changed": "更换 UUID",
    "quota_auto_reset": "自动清零流量", "status_auto_changed": "用户状态自动变化",
    "node_added": "新增节点", "node_changed": "修改节点", "node_deleted": "删除节点", "line_changed": "开关线路",
    "line_renamed": "修改线路名称", "lines_ordered": "调整线路顺序",
    "port_added": "新增端口", "port_changed": "修改端口", "port_deleted": "删除端口",
    "rule_added": "新增规则", "rule_changed": "修改规则", "rule_deleted": "删除规则", "rules_ordered": "调整规则顺序",
    "pool_added": "新增自动池", "pool_changed": "修改自动池", "pool_deleted": "删除自动池",
    "dns_added": "新增 DNS 服务器", "dns_changed": "修改 DNS 服务器", "dns_deleted": "删除 DNS 服务器",
    "dns_ordered": "调整 DNS 服务器顺序", "settings_changed": "修改设置",
    "tutorial_added": "新增教程", "tutorial_changed": "修改教程", "tutorial_deleted": "删除教程",
    "tutorials_ordered": "调整教程顺序", "tutorial_image_added": "上传教程图片", "tutorial_image_deleted": "删除教程图片",
    "apply_requested": "应用配置", "apply_failed": "应用配置失败", "version_restored": "恢复配置版本",
    "backup_password_set": "设置备份密码", "backup_password_changed": "更换备份密码", "backup_made": "生成备份",
    "backup_failed": "自动备份失败", "backup_downloaded": "下载备份", "backup_deleted": "删除备份",
    "backup_restored": "从备份恢复", "old_data_imported": "导入旧系统数据",
    "telegram_set": "设置 Telegram 机器人", "telegram_removed": "移除 Telegram 机器人", "telegram_tested": "发送测试通知",
}
TABLES = {"users": "用户", "grants": "授权", "nodes": "节点", "lines": "线路", "ports": "端口", "rules": "规则",
          "pools": "自动池", "dns_servers": "DNS 服务器", "settings": "设置", "tutorials": "教程",
          "admins": "管理员", "backups": "备份"}
FIELDS = {
    "username": "用户名", "display_name": "显示名称", "password_hash": "密码", "enabled": "启用", "quota_bytes": "额度",
    "expires_at": "到期时间", "reset_mode": "清零方式", "reset_value": "清零参数", "sub_token": "订阅链接", "uuid": "UUID",
    "active": "有效", "revoke_reason": "解除原因", "user_id": "用户", "node_id": "节点", "port_id": "端口",
    "name": "名称", "protocol": "协议", "address": "地址", "port": "端口号", "probe_port": "探测端口", "alias": "别名",
    "sniffing": "流量嗅探", "sniff_route_only": "嗅探只用于选路", "outlet_type": "出口类型", "outlet_node_id": "出口节点",
    "outlet_pool_id": "出口池", "outlet_ip": "出口 IP", "match_all": "匹配全部", "domains": "域名",
    "ips": "IP", "keyword": "关键词", "fallback_type": "回退方式", "fallback_node_id": "回退节点", "members": "手动加入的出口",
    "skip_fallback": "只用于匹配的域名", "title": "标题", "platform": "平台", "body": "正文", "downloads": "下载链接",
    "id": "UUID", "security": "加密方式", "network": "传输方式", "header_type": "伪装类型", "host": "伪装域名", "path": "路径",
    "tls": "TLS", "sni": "SNI", "alpn": "ALPN", "fingerprint": "浏览器指纹", "cert_sha256": "证书指纹",
    "test_url": "测试地址",
}
HIDDEN = {"kind", "line_id", "is_system", "target_name", "sort_order"}  # said by the name of the row, or of no use to anybody
WORDS = {
    "outlet_type": {"node": "节点", "pool": "自动池", "local_ip": "本机 IP", "block": "阻断"},
    "fallback_type": {"node": "节点", "block": "阻断"},
    "reset_mode": {"none": "不清零", "monthly_day": "每月固定日", "monthly_created": "按开通日每月", "weekly": "每周",
                   "every_n_days": "每隔几天"},
    "status": {"active": "正常", "disabled": "已停用", "expired": "已到期", "quota_exhausted": "额度耗尽"},
}
REFERS = {"user_id": User, "node_id": Node, "port_id": Port, "outlet_node_id": Node, "fallback_node_id": Node,
          "outlet_pool_id": Pool}


class Reader:
    """Puts entries into words. Names are looked up once."""
    def __init__(self, s: Session, zone: str):
        self.s, self.zone = s, ZoneInfo(zone)
        self._names: dict[tuple, str] = {}

    def time(self, at: datetime) -> str:
        return at.astimezone(self.zone).strftime("%Y-%m-%d %H:%M:%S")

    def _name(self, model: type, i: int) -> str:
        if (model, i) not in self._names:
            row = self.s.get(model, i)
            self._names[model, i] = (name_of(row) if row else None) or f"编号 {i}"
        return self._names[model, i]

    def _value(self, field: str, v: Any) -> str:
        if v is None or v == "" or v == []:
            return "空"
        if isinstance(v, bool):
            return "是" if v else "否"
        if field in REFERS:
            return self._name(REFERS[field], v)
        if field in WORDS:
            return WORDS[field].get(v, str(v))
        if field in ("quota_bytes", "used_bytes"):
            return f"{v / 2**30:.2f} GB"
        if field == "expires_at":
            return self.time(datetime.fromisoformat(v))
        if isinstance(v, list):
            return "、".join(map(str, v[:10])) + (f" 等 {len(v)} 项" if len(v) > 10 else "")
        return str(v)[:200]

    def _field(self, field: str, label: str, before: Any, after: Any) -> str:
        if isinstance(before, list) and isinstance(after, list) and before and after:
            gone, new = [x for x in before if x not in after], [x for x in after if x not in before]
            parts = [f"{word} {self._value(field, x)}" for word, x in (("去掉", gone), ("加入", new)) if x]
            return f"{label}：{'，'.join(parts) or '调整了顺序'}"
        if CHANGED in (before, after):
            return f"{label}{'已清除' if after is None else '已设置' if before is None else CHANGED}"
        if before is None:
            return f"{label}：{self._value(field, after)}"
        return f"{label}：{self._value(field, before)} → {self._value(field, after)}"

    def _fields(self, fields: dict[str, list]) -> list[str]:
        out = []
        for name, (before, after) in fields.items():
            if name == "params":
                a, b = before or {}, after or {}
                out += self._fields({k: [a.get(k), v] for k, v in b.items() if a or v not in ("", [], False, "none")})
            elif name not in HIDDEN and not (before is None and after in ("", [])):
                out.append(self._field(name, FIELDS.get(name, name), before, after))
        return out

    def lines(self, x: AuditLog) -> list[str]:
        d, out = x.detail, []
        if "message" in d:
            out.append(str(d["message"]))
        if "used_bytes" in d:
            out.append(f"清零前已用 {self._value('used_bytes', d['used_bytes'])}")
        if x.action == "status_auto_changed":
            out.append(self._field("status", "状态", d.get("before"), d.get("after")))
        if d.get("with") == "recovery":
            out.append("使用了一个恢复码")
        if d.get("made_at"):
            out.append(f"备份时间：{self.time(datetime.fromisoformat(d['made_at']))}")
        for c in d.get("changes", []):
            if c["table"] == "settings" and (spec := SETTINGS.get(c["name"])):
                out += [self._field("value", spec.label, *v) for v in c["fields"].values()]
            elif lines := self._fields(c["fields"]):
                same = c["table"] == x.target_type and c["name"] == x.target_name
                out.append(("" if same else f"{TABLES.get(c['table'], c['table'])}{'“' + c['name'] + '”' if c['name'] else ''} ")
                           + "；".join(lines))
        if not out and (summary := d.get("summary")) and summary != ACTIONS.get(x.action):
            out.append(summary)
        return out
