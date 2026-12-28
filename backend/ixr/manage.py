"""What an administrator can do to nodes, lines, ports, users and grants. Every function runs inside one transaction."""
import re
import secrets
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, object_session

from ixr import auth, quota
from ixr.config import ServerConfig
from ixr.db.models import DnsServer, Grant, Line, Node, Pool, PoolMember, Port, Rule, User
from ixr.db.types import utcnow
from ixr.errors import ApiError
from ixr.settings import store
from ixr.settings.registry import host, test_address
from ixr.vmess import CIPHERS, NETWORKS
from ixr.xray.render import in_pool, user_status


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NodeIn(_In):
    name: str
    address: str
    port: int
    id: str
    security: str = "auto"
    network: str = "tcp"
    header_type: str = "none"
    host: str = ""
    path: str = ""
    tls: bool = False
    sni: str = ""
    alpn: list[str] = []
    fingerprint: str = ""
    cert_sha256: str = ""
    enabled: bool = True
    probe_port: int | None = None
    test_url: str | None = None  # left out: as it is; "": the one of the settings


class PortIn(_In):
    port: int
    alias: str
    enabled: bool = True
    outlet_type: str = "pool"
    outlet_id: int | None = None  # empty with "pool": the system pool
    sniffing: bool | None = None  # left out: as it is, on for a new port
    sniff_route_only: bool | None = None


class UserIn(_In):
    username: str
    display_name: str = ""
    enabled: bool = True
    password: str = ""  # empty: none for a new user (who then cannot sign in), unchanged for an existing one
    quota_bytes: int | None = None  # empty: no limit
    expires_at: str | None = None  # local time of the system's time zone, e.g. 2030-01-31T23:59; empty: never
    reset_mode: str = "none"
    reset_value: int | None = None
    port_ids: list[int] | None = None  # empty: leave the grants of this kind alone
    line_ids: list[int] | None = None


def bad(field: str, message: str) -> ApiError:
    return ApiError(422, "invalid_input", message, field)


def visible_name(field: str, label: str, v: str) -> str:
    v = v.strip()
    if not 1 <= len(v) <= 64 or not v.isprintable():
        raise bad(field, f"{label}：需要 1 到 64 个可见字符")
    return v


def _get(s: Session, model, i: int, label: str):
    row = s.get(model, i)
    if row is None or getattr(row, "deleted_at", None) is not None:
        raise ApiError(404, "not_found", f"{label}已不存在")
    return row


def checked_test_url(typed: str) -> str | None:
    try:
        return test_address(typed) if typed.strip() else None
    except ValueError as e:
        raise bad("test_url", f"测试地址：{e}") from None


# ---------- port numbers ----------
def listening_ports(proc: Path = Path("/proc/net")) -> set[int]:
    """TCP ports something on this machine listens on. Refuses to guess: unreadable means error (F-30)."""
    found = set()
    for name in ("tcp", "tcp6"):
        try:
            for row in (proc / name).read_text().splitlines()[1:]:
                cols = row.split()
                if cols[3] == "0A":
                    found.add(int(cols[1].rpartition(":")[2], 16))
        except FileNotFoundError:
            if name == "tcp":
                raise ApiError(409, "ports_unknown", "无法确认本机端口占用情况，已拒绝") from None
        except (OSError, ValueError, IndexError):
            raise ApiError(409, "ports_unknown", "无法确认本机端口占用情况，已拒绝") from None
    return found


def taken_ports(s: Session, cfg: ServerConfig, *, but_port: int | None = None, but_node: int | None = None,
                but_ix: bool = False) -> dict[int, str]:
    """Port numbers the configuration already uses, with who uses them. The but_... arguments leave out the row being edited."""
    conf = store.get_many(s, ["entry.ix_port", "entry.reserved_ports"])
    taken = dict.fromkeys(conf["entry.reserved_ports"], "保留端口")
    taken |= {cfg.panel.listen_port: "面板", int(cfg.xray.api.rpartition(":")[2]): "Xray 接口"}
    for p in s.scalars(select(Port).where(Port.deleted_at.is_(None), Port.id != (but_port or 0))):
        taken[p.port] = f"端口“{p.alias}”"
    for n in s.scalars(select(Node).where(Node.deleted_at.is_(None), Node.probe_port.is_not(None), Node.id != (but_node or 0))):
        taken[n.probe_port] = f"节点“{n.name}”的探测端口"
    if conf["entry.ix_port"] and not but_ix:
        taken[conf["entry.ix_port"]] = "IX 共享端口"
    return taken


def check_port(field: str, port: int, taken: dict[int, str], *, in_use_already: bool) -> None:
    if not 1 <= port <= 65535:
        raise bad(field, "端口必须在 1 到 65535 之间")
    if port in taken:
        raise ApiError(409, "port_conflict", f"端口 {port} 已被占用：{taken[port]}", field)
    if not in_use_already and port in listening_ports():
        raise ApiError(409, "port_conflict", f"端口 {port} 已被本机其他程序占用", field)


# ---------- nodes ----------
def _node_params(d: NodeIn) -> dict[str, Any]:
    try:
        uid = str(uuid.UUID(d.id.strip()))
    except ValueError:
        raise bad("id", "UUID 格式不对") from None
    if d.security not in CIPHERS:
        raise bad("security", "加密方式只能是 " + "、".join(CIPHERS))
    if d.network not in NETWORKS:
        raise bad("network", "传输方式只能是 " + "、".join(NETWORKS))
    if d.header_type not in ("none", "http") or (d.header_type == "http" and d.network != "tcp"):
        raise bad("header_type", "伪装类型只能是 none，或用于 tcp 的 http")
    for f in ("host", "path", "sni"):
        v = getattr(d, f)
        if len(v) > 500 or not v.isprintable() or (f != "path" and re.search(r"\s", v)):
            raise bad(f, "内容含有不允许的字符或太长")
    if not re.fullmatch(r"[a-z0-9_]{0,40}", d.fingerprint):
        raise bad("fingerprint", "TLS 指纹格式不对，例如 chrome")
    if any(not re.fullmatch(r"[A-Za-z0-9./-]{1,20}", x) for x in d.alpn):
        raise bad("alpn", "ALPN 格式不对，例如 h2")
    hashes = [x for x in re.sub(r"[:\s]", "", d.cert_sha256).lower().split(",") if x]
    if any(not re.fullmatch(r"[0-9a-f]{64}", x) for x in hashes):
        raise bad("cert_sha256", "证书指纹必须是 SHA256，即 64 位十六进制")
    if not d.tls and (hashes or d.sni or d.alpn or d.fingerprint):
        raise bad("tls", "填写了 TLS 参数，但没有开启 TLS")
    return {"id": uid, "security": d.security, "network": d.network, "header_type": d.header_type, "host": d.host.strip(),
            "path": d.path.strip(), "tls": d.tls, "sni": d.sni.strip(), "alpn": d.alpn, "fingerprint": d.fingerprint,
            "cert_sha256": ",".join(hashes)}


def save_node(s: Session, cfg: ServerConfig, d: NodeIn, node_id: int | None = None) -> Node:
    n = _get(s, Node, node_id, "节点") if node_id else None
    name = visible_name("name", "名称", d.name)
    if s.scalar(select(Node.id).where(Node.deleted_at.is_(None), Node.name == name, Node.id != (node_id or 0))):
        raise ApiError(409, "name_taken", f"已经有名为“{name}”的节点", "name")
    try:
        address = host(d.address)
    except ValueError as e:
        raise bad("address", f"地址：{e}") from None
    if not 1 <= d.port <= 65535:
        raise bad("port", "端口必须在 1 到 65535 之间")
    params = _node_params(d)
    test_url = (n.test_url if n else None) if d.test_url is None else checked_test_url(d.test_url)
    taken = taken_ports(s, cfg, but_node=node_id)
    if d.probe_port is not None:
        check_port("probe_port", d.probe_port, taken, in_use_already=bool(n and n.enabled and n.probe_port == d.probe_port))
        probe = d.probe_port
    elif n and n.probe_port:
        probe = n.probe_port
    else:
        span = store.get_many(s, ["entry.probe_port_first", "entry.probe_port_last"])
        busy = taken.keys() | listening_ports()
        free = (p for p in range(span["entry.probe_port_first"], span["entry.probe_port_last"] + 1) if p not in busy)
        probe = next(free, None)
        if probe is None:
            raise ApiError(409, "no_probe_port", "探测端口用完了，请在设置里扩大范围", "probe_port")
    if n is None:
        n = Node()
        s.add(n)
    n.name, n.address, n.port, n.params, n.enabled, n.probe_port = name, address, d.port, params, d.enabled, probe
    n.test_url = test_url
    s.flush()
    return n


def _where_node_is_used(s: Session, n: Node) -> list[str]:
    used = []
    for r, p in s.execute(select(Rule, Port).outerjoin(Port, Port.id == Rule.port_id).where(Rule.outlet_node_id == n.id)):
        used.append(f"{'端口“' + p.alias + '”的' if p else '全局'}规则“{r.name}”")
    used += [f"端口“{p.alias}”的默认出口" for p in
             s.scalars(select(Port).where(Port.deleted_at.is_(None), Port.outlet_node_id == n.id))]
    used += [f"DNS 服务器 {d.address}" for d in s.scalars(select(DnsServer).where(DnsServer.outlet_node_id == n.id))]
    used += [f"池“{p.name}”的回退出口" for p in s.scalars(select(Pool).where(Pool.fallback_node_id == n.id))]
    return used


def _confirm(confirmed: bool, grants: int, what: str) -> None:
    if grants and not confirmed:
        raise ApiError(409, "confirm_needed", f"{what}会解除 {grants} 条授权，相关用户将不能再使用它")


def _active(s: Session, **target) -> list[Grant]:
    return list(s.scalars(select(Grant).filter_by(active=True, **target)))


def target_name(s: Session, g: Grant) -> str:
    """What the port or line is called now; for a grant that has ended, what it was called then."""
    if g.active and g.port_id and (p := s.get(Port, g.port_id)):
        return p.alias
    if g.active and g.line_id and (ln := s.get(Line, g.line_id)):
        return ln.display_name or s.get_one(Node, ln.node_id).name
    return g.target_name


def revoke(grants: list[Grant], reason: str) -> None:
    for g in grants:
        g.target_name = target_name(object_session(g), g)  # from now on only this says what it was for
        g.active, g.revoked_at, g.revoke_reason, g.quiet_rounds = False, utcnow(), reason, 0
        object_session(g).info.setdefault("revoked", []).append(g)  # noted on the version, so a rollback can undo it


def _pools_of(s: Session, n: Node) -> tuple[list[str], list[str]]:
    """The pools the node is in, and those of them that would be empty without it."""
    picked: dict[int, set[int]] = {}
    for m in s.scalars(select(PoolMember)):
        picked.setdefault(m.pool_id, set()).add(m.node_id)
    others = s.scalars(select(Node).where(Node.deleted_at.is_(None), Node.enabled, Node.id != n.id)).all()
    found, emptied = [], []
    for p in s.scalars(select(Pool).order_by(Pool.id)):
        mine = picked.get(p.id, set())
        if n.id in mine or (n.enabled and in_pool(p, n, mine)):
            found.append(p.name)
            if n.enabled and not any(in_pool(p, x, mine) for x in others):
                emptied.append(p.name)
    return found, emptied


def _effects_of_deleting(s: Session, n: Node, line: Line | None, grants: int) -> str:
    effects = []
    if line and line.enabled:
        effects.append("关闭它的 IX 线路" + (f"，解除 {grants} 条授权，相关用户将不能再使用它" if grants else ""))
    pools, emptied = _pools_of(s, n)
    if pools:
        effects.append(f"把它从自动池 {'、'.join(pools)} 里移除")
    if emptied:
        effects.append(f"让自动池 {'、'.join(emptied)} 变空，走它的流量会被阻断")
    return f"删除节点“{n.name}”会" + "；".join(effects) if effects else f"确定删除节点“{n.name}”吗？没有别的设置在使用它"


def delete_node(s: Session, node_id: int, confirmed: bool) -> Node:
    n = _get(s, Node, node_id, "节点")
    if used := _where_node_is_used(s, n):
        raise ApiError(409, "in_use", "节点正在被使用，请先修改：" + "、".join(used))
    line = s.scalar(select(Line).where(Line.node_id == n.id, Line.deleted_at.is_(None)))
    grants = _active(s, line_id=line.id) if line else []
    if not confirmed:
        raise ApiError(409, "confirm_needed", _effects_of_deleting(s, n, line, len(grants)))
    if line:
        revoke(grants, f"节点“{n.name}”已删除")
        line.deleted_at = utcnow()
    s.execute(delete(PoolMember).where(PoolMember.node_id == n.id))
    n.deleted_at = utcnow()
    return n


def set_line(s: Session, node_id: int, enabled: bool, confirmed: bool) -> Node:
    n = _get(s, Node, node_id, "节点")
    line = s.scalar(select(Line).where(Line.node_id == n.id, Line.deleted_at.is_(None)))
    if enabled:
        if store.get(s, "entry.ix_port") is None:
            raise ApiError(409, "ix_port_missing", "请先在设置里填写 IX 共享端口")
        if line:
            line.enabled = True
        else:
            order = s.scalar(select(func.max(Line.sort_order)).where(Line.deleted_at.is_(None))) or 0
            s.add(Line(node_id=n.id, sort_order=order + 10))
    elif line and line.enabled:
        grants = _active(s, line_id=line.id)
        _confirm(confirmed, len(grants), "关闭这条线路")
        revoke(grants, f"线路“{line.display_name or n.name}”已关闭")
        line.enabled = False
    return n


def rename_line(s: Session, line_id: int, name: str) -> Node:
    """What users see instead of the node's name. Empty: the node's name again."""
    line = _get(s, Line, line_id, "线路")
    line.display_name = visible_name("name", "线路名称", name) if name.strip() else None
    return s.get_one(Node, line.node_id)


def order_lines(s: Session, ids: list[int]) -> None:
    lines = {x.id: x for x in s.scalars(select(Line).where(Line.deleted_at.is_(None), Line.enabled))}
    if sorted(ids) != sorted(lines):
        raise ApiError(409, "changed_meanwhile", "线路已经有变化，请刷新后再调整顺序")
    for n, i in enumerate(ids, 1):
        lines[i].sort_order = n * 10


# ---------- ports ----------
def save_port(s: Session, cfg: ServerConfig, d: PortIn, port_id: int | None = None) -> Port:
    p = _get(s, Port, port_id, "端口") if port_id else None
    alias = visible_name("alias", "别名", d.alias)
    check_port("port", d.port, taken_ports(s, cfg, but_port=port_id), in_use_already=bool(p and p.enabled and p.port == d.port))
    from ixr.routing import outlet  # it builds on this module
    to = outlet(s, d.outlet_type, d.outlet_id, local=False)
    if p is None:
        p = Port()
        s.add(p)
    p.port, p.alias, p.enabled = d.port, alias, d.enabled
    if d.sniffing is not None:
        p.sniffing = d.sniffing
    if d.sniff_route_only is not None:
        p.sniff_route_only = d.sniff_route_only
    for k, v in to.items():
        setattr(p, k, v)
    s.flush()
    return p


def delete_port(s: Session, port_id: int, confirmed: bool) -> Port:
    p = _get(s, Port, port_id, "端口")
    grants = _active(s, port_id=p.id)
    _confirm(confirmed, len(grants), "删除这个端口")
    revoke(grants, f"端口“{p.alias}”已删除")
    s.execute(delete(Rule).where(Rule.port_id == p.id))
    p.deleted_at = utcnow()
    return p


# ---------- users and grants ----------
def _expiry(s: Session, text: str | None) -> datetime | None:
    if not (text or "").strip():
        return None
    try:
        t = datetime.fromisoformat(text.strip())
        if not 2000 <= t.year < 2200:
            raise ValueError
    except ValueError:
        raise bad("expires_at", "到期时间格式不对") from None
    return t if t.tzinfo else t.replace(tzinfo=ZoneInfo(store.get(s, "system.timezone")))


def _limits(s: Session, u: User, d: UserIn, given: set[str]) -> None:
    """Quota, expiry and reset rhythm; what was left out of the request stays as it is."""
    now = utcnow()
    if "quota_bytes" in given:
        if d.quota_bytes is not None and not 0 < d.quota_bytes < 2 ** 60:
            raise bad("quota_bytes", "流量额度必须大于 0，不限额请留空")
        u.quota_bytes = d.quota_bytes
    if "expires_at" in given:
        u.expires_at = _expiry(s, d.expires_at)
    if given & {"reset_mode", "reset_value"}:
        if d.reset_mode not in quota.MODES:
            raise bad("reset_mode", "不认识这种重置方式")
        need, value = quota.MODES[d.reset_mode], d.reset_value
        if need is None:
            value = None
        elif value is None or not need[1] <= value <= need[2]:
            raise bad("reset_value", f"{need[0]}：必须在 {need[1]} 到 {need[2]} 之间")
        if (u.reset_mode, u.reset_value) != (d.reset_mode, value):
            u.reset_mode, u.reset_value, u.next_reset_at = d.reset_mode, value, None
            u.next_reset_at = quota.next_reset(u, now, store.get(s, "system.timezone"))
    u.status = user_status(u, now)


def save_user(s: Session, d: UserIn, user_id: int | None = None) -> User:
    u = _get(s, User, user_id, "用户") if user_id else None
    name = d.username.strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,64}", name):
        raise bad("username", "用户名需要 3 到 64 位字母、数字、下划线、点或短横线")
    if s.scalar(select(User.id).where(User.deleted_at.is_(None), User.username == name, User.id != (user_id or 0))):
        raise ApiError(409, "name_taken", f"用户名“{name}”已被使用", "username")
    display = visible_name("display_name", "显示名", d.display_name or name)
    if u is None:
        u = User(sub_token=secrets.token_hex(32))
        s.add(u)
    u.username, u.display_name, u.enabled = name, display, d.enabled
    s.flush()
    if d.password:
        auth.set_password(s, u, auth.new_password(s, "password", d.password))
    _limits(s, u, d, d.model_fields_set)
    _set_grants(s, u, d)
    return u


def _set_grants(s: Session, u: User, d: UserIn) -> None:
    """By difference: grants that stay keep their UUID (F-61)."""
    have = _active(s, user_id=u.id)
    for kind, column, ids in (("port", "port_id", d.port_ids), ("line", "line_id", d.line_ids)):
        if ids is None:
            continue
        wanted = set(ids)
        current = {getattr(g, column): g for g in have if g.kind == kind}
        revoke([g for i, g in current.items() if i not in wanted], "管理员取消授权")
        for i in sorted(wanted - current.keys()):
            if kind == "port":
                name = _get(s, Port, i, "所选端口").alias
            else:
                line = _get(s, Line, i, "所选线路")
                if not line.enabled:
                    raise bad("line_ids", "所选线路没有开通")
                name = line.display_name or s.get_one(Node, line.node_id).name
            s.add(Grant(user_id=u.id, kind=kind, target_name=name, uuid=str(uuid.uuid4()), **{column: i}))
    s.flush()


def delete_user(s: Session, user_id: int) -> User:
    u = _get(s, User, user_id, "用户")
    revoke(_active(s, user_id=u.id), "用户已删除")
    u.deleted_at = utcnow()
    auth.set_password(s, u, None)  # ends the sessions
    return u


def clear_usage(s: Session, user_id: int) -> User:
    u = _get(s, User, user_id, "用户")
    quota.clear(u, utcnow())
    return u


def reset_token(s: Session, user_id: int) -> User:
    u = _get(s, User, user_id, "用户")
    u.sub_token = secrets.token_hex(32)
    return u


def new_uuid(s: Session, grant_id: int, value: str | None) -> Grant:
    g = s.get(Grant, grant_id)
    if g is None or not g.active:
        raise ApiError(404, "not_found", "授权已不存在")
    try:
        uid = str(uuid.UUID(value.strip())) if value else str(uuid.uuid4())
    except ValueError:
        raise bad("uuid", "UUID 格式不对") from None
    if s.scalar(select(Grant.id).where(Grant.uuid == uid, Grant.id != g.id)):
        raise ApiError(409, "uuid_taken", "这个 UUID 已被使用", "uuid")
    g.uuid = uid
    return g


# ---------- settings ----------
def save_settings(s: Session, cfg: ServerConfig, changes: dict[str, Any], actor: str = "admin") -> None:
    old_ix = store.get(s, "entry.ix_port")
    if "system.timezone" in store.put(s, changes, actor):
        zone, now = store.get(s, "system.timezone"), utcnow()
        for u in s.scalars(select(User).where(User.next_reset_at.is_not(None), User.reset_mode != "every_n_days")):
            u.next_reset_at = quota.next_reset(u, now, zone)
    ix = store.get(s, "entry.ix_port")
    if ix is not None and ix != old_ix:
        check_port("entry.ix_port", ix, taken_ports(s, cfg, but_ix=True), in_use_already=False)
    if ix is None and old_ix is not None and s.scalar(
            select(func.count()).select_from(Line).where(Line.deleted_at.is_(None), Line.enabled)):
        raise ApiError(409, "in_use", "还有开通的线路，不能清空 IX 共享端口", "entry.ix_port")


def like(column, typed: str):
    """Contains what was typed; % and _ are ordinary characters."""
    word = re.sub(r"([!%_])", r"!\1", typed.strip())
    return column.like(f"%{word}%", escape="!")


def search(q: str):
    """Filter for the user list."""
    return or_(like(User.username, q), like(User.display_name, q))
