"""Rules, pools and DNS servers: what an administrator can do to them (F-30 to F-44).

Every function runs inside one transaction.
"""
import ipaddress
import json
import re
import subprocess
import time
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ixr import audit
from ixr.db.models import DnsServer, Node, Pool, PoolMember, Port, Rule
from ixr.errors import ApiError
from ixr.manage import _get, _In, bad, checked_test_url, visible_name
from ixr.settings.registry import host

MAX_ITEMS = 5000
FILE = r"[A-Za-z0-9_.-]+"


class RuleIn(_In):
    port_id: int | None = None  # empty: for all ports
    name: str
    enabled: bool = True
    match_all: bool = False
    domains: str = ""  # as typed, one per line or separated by commas and spaces
    ips: str = ""
    outlet_type: str
    outlet_id: int | None = None
    outlet_ip: str | None = None


class PoolIn(_In):
    name: str
    keyword: str = ""
    member_ids: list[int] = []
    fallback_node_id: int | None = None  # empty: block
    test_url: str | None = None  # left out: as it is; "": none


class DnsIn(_In):
    address: str
    domains: str = ""  # as typed; empty: for every name
    skip_fallback: bool = False  # only for those domains
    enabled: bool = True
    outlet_type: str = "pool"
    outlet_id: int | None = None


class OrderIn(_In):
    port_id: int | None = None
    ids: list[int]


# ---------- what a rule matches ----------
def _items(text: str, whole_line: str) -> list[str]:
    """Lines that start with `whole_line` stay in one piece, because they may contain commas themselves."""
    out = []
    for line in map(str.strip, text.splitlines()):
        out += [line] if re.match(whole_line, line, re.I) else [x for x in re.split(r"[,\s]+", line) if x]
    return list(dict.fromkeys(out))


def _check_items(field: str, items: list[str]) -> None:
    if "*" in items:
        raise bad(field, "要匹配全部流量，请打开“匹配全部”开关，不要填 *")
    if len(items) > MAX_ITEMS:
        raise bad(field, f"一条规则最多 {MAX_ITEMS} 项")
    if long := next((x for x in items if len(x) > 500 or not x.isprintable()), None):
        raise bad(field, f"内容太长或含有不允许的字符：{long[:40]}")


def parse_domains(text: str) -> list[str]:
    items = _items(text, "regexp:")
    _check_items("domains", items)
    out = []
    for x in items:
        kind, colon, rest = x.partition(":")
        kind = kind.lower() if colon else ""
        if kind == "regexp" and rest:
            ok = True
        elif kind == "geosite":
            ok = re.fullmatch(r"!?[A-Za-z0-9_.@!-]+", rest)
        elif kind in ("ext", "ext-domain"):
            ok = re.fullmatch(FILE + r":[A-Za-z0-9_.@!-]+", rest)
        elif kind in ("domain", "full", "keyword", "dotless", ""):
            name = (rest if kind else x).lower()
            if name.startswith("*."):
                raise bad("domains", f"域名格式不对：{x}。包含所有子域名请写 domain:{name[2:]}")
            try:
                rest = name.encode("idna").decode() if not name.isascii() else name
            except UnicodeError:
                rest = ""
            ok = re.fullmatch(r"[a-z0-9_.-]+", rest)
        else:
            ok = False
        if not ok:
            raise bad("domains", f"域名格式不对：{x}。例如 domain:example.com 或 geosite:google")
        out.append(f"{kind}:{rest}" if kind else rest)
    return list(dict.fromkeys(out))


def parse_ips(text: str) -> list[str]:
    text = re.sub(r"(?im)^\s*IP-CIDR6?\s*,\s*([^,\s]+)\s*(?:,\s*no-resolve)?\s*$", r"\1", text)
    items = _items(text, r"$^")
    _check_items("ips", items)
    out = []
    for x in items:
        if m := re.fullmatch(rf"(geoip:!?[A-Za-z0-9_-]+|(?:ext|ext-ip):{FILE}:!?[A-Za-z0-9_-]+)", x, re.I):
            out.append(m[1])
            continue
        try:
            out.append(str(ipaddress.ip_network(x, strict=False)) if "/" in x else str(ipaddress.ip_address(x)))
        except ValueError:
            raise bad("ips", f"IP 格式不对：{x}。请填写 IP、网段、geoip:名称，或每行 IP-CIDR,网段") from None
    return list(dict.fromkeys(out))


# ---------- where it goes ----------
_seen: tuple[float, list[str]] = (-1e9, [])


def local_ips() -> list[str]:
    """This machine's own IPv4 addresses, for going out directly (F-34). Asked at most every half minute."""
    global _seen
    if time.monotonic() - _seen[0] > 30:
        try:
            r = subprocess.run(["ip", "-j", "-4", "addr", "show", "scope", "global"], capture_output=True, text=True,  # noqa: S607
                               timeout=5, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
            found = {a["local"] for i in json.loads(r.stdout or "[]") for a in i.get("addr_info", []) if "local" in a}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            found = set()
        _seen = time.monotonic(), sorted(found, key=ipaddress.ip_address)
    return _seen[1]


def outlet(s: Session, kind: str, i: int | None, ip: str | None = None, *, local: bool = True,
           before: str | None = None) -> dict[str, Any]:
    """The columns for an outlet that really exists. `before`: an address that was chosen earlier may stay."""
    out: dict[str, Any] = {"outlet_type": kind, "outlet_node_id": None, "outlet_pool_id": None}
    if kind == "node":
        out["outlet_node_id"] = _get(s, Node, i or 0, "所选出口节点").id
    elif kind == "pool":
        out["outlet_pool_id"] = _get(s, Pool, i, "所选池").id if i else s.scalar(select(Pool.id).where(Pool.is_system))
    elif kind == "local_ip" and local:
        if not ip or ip not in (before, *local_ips()):
            raise bad("outlet_ip", "本机没有这个 IP，请重新选择出口")
    elif kind != "block":
        raise bad("outlet_type", "不认识这种出口")
    if local:
        out["outlet_ip"] = ip if kind == "local_ip" else None
    return out


# ---------- rules ----------
def _scope(port_id: int | None):
    return Rule.port_id.is_(None) if port_id is None else Rule.port_id == port_id


def save_rule(s: Session, d: RuleIn, rule_id: int | None = None) -> Rule:
    r = _get(s, Rule, rule_id, "规则") if rule_id else None
    if r is None and d.port_id is not None:
        _get(s, Port, d.port_id, "端口")
    name = visible_name("name", "规则名称", d.name)
    domains, ips = parse_domains(d.domains), parse_ips(d.ips)
    if d.match_all and (domains or ips):
        raise bad("match_all", "已打开“匹配全部”，请清空域名和 IP")
    if not (d.match_all or domains or ips):
        raise bad("domains", "请填写域名或 IP；要匹配全部流量，请打开“匹配全部”开关")
    to = outlet(s, d.outlet_type, d.outlet_id, d.outlet_ip, before=r.outlet_ip if r else None)
    if r is None:
        last = s.scalar(select(func.max(Rule.sort_order)).where(_scope(d.port_id))) or 0
        r = Rule(port_id=d.port_id, sort_order=last + 10)
        s.add(r)
    r.name, r.enabled, r.match_all, r.domains, r.ips = name, d.enabled, d.match_all, domains, ips
    for k, v in to.items():
        setattr(r, k, v)
    s.flush()
    return r


def delete_rule(s: Session, rule_id: int) -> Rule:
    r = _get(s, Rule, rule_id, "规则")
    s.delete(r)
    s.flush()
    return r


def order_rules(s: Session, d: OrderIn) -> None:
    rules = {r.id: r for r in s.scalars(select(Rule).where(_scope(d.port_id)))}
    if sorted(d.ids) != sorted(rules):
        raise ApiError(409, "changed_meanwhile", "规则已经有变化，请刷新后再调整顺序")
    for n, i in enumerate(d.ids, 1):
        rules[i].sort_order = n * 10


# ---------- pools ----------
def save_pool(s: Session, d: PoolIn, pool_id: int | None = None) -> Pool:
    p = _get(s, Pool, pool_id, "自动池") if pool_id else None
    name = visible_name("name", "池名称", d.name)
    keyword = d.keyword.strip()
    if keyword:
        visible_name("keyword", "关键词", keyword)
    if s.scalar(select(Pool.id).where(Pool.name == name, Pool.id != (pool_id or 0))):
        raise ApiError(409, "name_taken", f"已经有名为“{name}”的自动池", "name")
    if p and p.is_system and (name != p.name or keyword or d.member_ids):
        raise ApiError(409, "system_pool", f"“{p.name}”总是包含全部启用的节点，只能修改回退出口")
    fallback = _get(s, Node, d.fallback_node_id, "所选回退节点").id if d.fallback_node_id else None
    members = {_get(s, Node, i, "所选节点").id for i in d.member_ids}
    test_url = (p.test_url if p else None) if d.test_url is None else checked_test_url(d.test_url)
    if p is None:
        p = Pool()
        s.add(p)
    p.test_url = test_url
    p.name, p.keyword, p.fallback_type, p.fallback_node_id = name, keyword, "node" if fallback else "block", fallback
    s.flush()
    have = set(s.scalars(select(PoolMember.node_id).where(PoolMember.pool_id == p.id)))
    s.execute(delete(PoolMember).where(PoolMember.pool_id == p.id, PoolMember.node_id.in_(have - members)))
    s.add_all(PoolMember(pool_id=p.id, node_id=i) for i in sorted(members - have))
    if members != have:
        names = {n.id: n.name for n in s.scalars(select(Node).where(Node.id.in_(have | members)))}
        audit.also(s, p, "members", *([names[i] for i in sorted(x)] for x in (have, members)))
    s.flush()
    return p


def delete_pool(s: Session, pool_id: int) -> Pool:
    p = _get(s, Pool, pool_id, "自动池")
    if p.is_system:
        raise ApiError(409, "system_pool", f"“{p.name}”是系统自带的，不能删除")
    used = [f"{'端口“' + port.alias + '”的' if port else '全局'}规则“{r.name}”" for r, port in s.execute(
        select(Rule, Port).outerjoin(Port, Port.id == Rule.port_id).where(Rule.outlet_pool_id == p.id))]
    used += [f"端口“{x.alias}”的默认出口" for x in
             s.scalars(select(Port).where(Port.deleted_at.is_(None), Port.outlet_pool_id == p.id))]
    used += [f"DNS 服务器 {x.address}" for x in s.scalars(select(DnsServer).where(DnsServer.outlet_pool_id == p.id))]
    if used:
        raise ApiError(409, "in_use", "自动池正在被使用，请先修改：" + "、".join(used))
    # Deleted ports are kept for their history and may still name this pool.
    s.execute(update(Port).where(Port.outlet_pool_id == p.id).values(outlet_type="block", outlet_pool_id=None))
    s.delete(p)
    s.flush()
    return p


# ---------- DNS servers ----------
def dns_address(text: str) -> str:
    """Only kinds whose queries Xray sends through its routing: "localhost" and "https+local" would go out directly."""
    text = text.strip()
    wrong = bad("address", "地址格式不对。可以填 IP、tcp://IP:端口 或 https://域名/dns-query")
    try:
        if "://" not in text:
            return str(ipaddress.ip_address(text))
        u = urlsplit(text)
        scheme, name, port = u.scheme.lower(), host(u.hostname or ""), u.port
        if scheme not in ("tcp", "https") or u.username or u.password or u.fragment or port == 0 or not text.isprintable() \
                or any(c.isspace() for c in text) or len(text) > 500 or (scheme == "tcp" and (u.path or u.query)):
            raise wrong
        where = (f"[{name}]" if ":" in name else name) + (f":{port}" if port else "")
        return f"{scheme}://{where}" + ("" if scheme == "tcp" else (u.path or "/dns-query") + (f"?{u.query}" if u.query else ""))
    except ValueError:
        raise wrong from None


def _enough_dns(s: Session) -> None:
    """Without a server Xray would ask the system's resolver, which goes out directly instead of through a node."""
    s.flush()
    if s.scalar(select(DnsServer.id).where(DnsServer.enabled, DnsServer.skip_fallback.is_(False)).limit(1)) is None:
        raise ApiError(409, "last_dns", "至少要保留一个启用的、对所有域名都可用的 DNS 服务器")


def save_dns(s: Session, d: DnsIn, dns_id: int | None = None) -> DnsServer:
    x = _get(s, DnsServer, dns_id, "DNS 服务器") if dns_id else None
    if d.outlet_type not in ("node", "pool"):
        raise bad("outlet_type", "DNS 服务器的出口只能是节点或自动池")
    address, domains = dns_address(d.address), parse_domains(d.domains)
    if d.skip_fallback and not domains:
        raise bad("domains", "选择“只用于这些域名”时，请填写域名")
    to = outlet(s, d.outlet_type, d.outlet_id, local=False)
    if x is None:
        x = DnsServer(sort_order=(s.scalar(select(func.max(DnsServer.sort_order))) or 0) + 10)
        s.add(x)
    x.address, x.domains, x.skip_fallback, x.enabled = address, domains, d.skip_fallback, d.enabled
    for k, v in to.items():
        setattr(x, k, v)
    _enough_dns(s)
    return x


def delete_dns(s: Session, dns_id: int) -> DnsServer:
    x = _get(s, DnsServer, dns_id, "DNS 服务器")
    s.delete(x)
    _enough_dns(s)
    return x


def order_dns(s: Session, d: OrderIn) -> None:
    servers = {x.id: x for x in s.scalars(select(DnsServer))}
    if sorted(d.ids) != sorted(servers):
        raise ApiError(409, "changed_meanwhile", "DNS 服务器已经有变化，请刷新后再调整顺序")
    for n, i in enumerate(d.ids, 1):
        servers[i].sort_order = n * 10
