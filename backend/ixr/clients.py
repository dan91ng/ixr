"""Complete configurations for Clash/Mihomo and sing-box (N-06).

Both are written from the same entries and the same groups and rules, which the administrator edits as lines of text:

    name = select, member, member        (or url-test; members: {nodes}, DIRECT, other groups)
    DOMAIN-SUFFIX,example.com,target     (also DOMAIN, DOMAIN-KEYWORD, IP-CIDR, IP-CIDR6, GEOIP; the last one is MATCH,target)
"""
import ipaddress
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Protocol

NODES, DIRECT, REJECT = "{nodes}", "DIRECT", "REJECT"
KINDS = ("select", "url-test")
RESERVED = {DIRECT, REJECT, "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL", NODES}
MATCH = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "GEOIP")
TEST_SECONDS = 300
LOCAL_PORT = 7890  # where these programs usually listen on the user's own device


class Entry(Protocol):
    name: str
    address: str
    port: int
    uuid: str


@dataclass(frozen=True)
class Group:
    name: str
    kind: str
    members: tuple[str, ...]


@dataclass(frozen=True)
class Rule:
    kind: str  # one of MATCH
    value: str
    target: str
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Template:
    groups: list[Group]
    rules: list[Rule]
    rest: str  # where everything else goes


# ---------- reading and checking ----------
def _group(line: str) -> Group:
    name, equals, rest = (x.strip() for x in line.partition("="))
    kind, *members = (x.strip() for x in rest.split(","))
    if not equals or not name or not members or "" in members:
        raise ValueError(f"格式不对：{line[:60]}。例如：节点选择 = select, {NODES}")
    if "," in name or len(name) > 64 or name.upper() in RESERVED or name == NODES:
        raise ValueError(f"不能用这个分组名称：{name[:60]}")
    if kind not in KINDS:
        raise ValueError(f"分组“{name}”的类型只能是 {' 或 '.join(KINDS)}")
    if len(set(members)) != len(members):
        raise ValueError(f"分组“{name}”里有重复的成员")
    return Group(name, kind, tuple(members))


def parse_groups(lines: Iterable[str]) -> list[Group]:
    groups = [_group(x) for x in lines]
    by_name = {g.name: g for g in groups}
    if len(by_name) != len(groups):
        raise ValueError("有两个分组用了同一个名称")
    if not any(NODES in g.members for g in groups):
        raise ValueError(f"至少要有一个分组包含 {NODES}，它代表用户的全部节点")
    for g in groups:
        if wrong := next((m for m in g.members if m not in by_name and m not in (NODES, DIRECT)), None):
            raise ValueError(f"分组“{g.name}”的成员“{wrong}”不存在。可以填 {NODES}、{DIRECT} 或其他分组")

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in path:
            raise ValueError("分组互相包含，形成了循环：" + " → ".join((*path[path.index(name):], name)))
        for m in by_name[name].members:
            if m in by_name:
                visit(m, (*path, name))
    if len(groups) > 50:
        raise ValueError("最多 50 个分组")
    for g in groups:
        visit(g.name, ())
    return groups


def _rule(line: str, targets: set[str]) -> Rule:
    parts = [x.strip() for x in line.split(",")]
    kind = parts[0].upper()
    if kind not in MATCH or len(parts) not in (3, 4) or (len(parts) == 4 and parts[3].lower() != "no-resolve"):
        raise ValueError(f"格式不对：{line[:80]}。例如：DOMAIN-SUFFIX,example.com,{DIRECT}。"
                         f"支持 {'、'.join(MATCH)} 和最后一行的 MATCH")
    value, target = parts[1], parts[2]
    if target not in targets:
        raise ValueError(f"“{line[:80]}”的去向“{target[:60]}”不存在")
    if kind.startswith("IP-"):
        try:
            net = ipaddress.ip_network(value, strict=False)
        except ValueError:
            raise ValueError(f"网段格式不对：{value[:60]}") from None
        kind, value = "IP-CIDR" if net.version == 4 else "IP-CIDR6", str(net)
    elif kind == "GEOIP":
        value = value.upper()
        if not re.fullmatch(r"[A-Z]{2,3}", value):
            raise ValueError(f"GEOIP 后面要填国家代码或 LAN，例如 GEOIP,CN,{DIRECT}")
    else:
        value = value.lower().removeprefix("*.").strip(".")
        if not re.fullmatch(r"[\w.-]{1,253}", value):
            raise ValueError(f"域名格式不对：{parts[1][:60]}")
    if len(parts) == 4 and kind not in ("IP-CIDR", "IP-CIDR6", "GEOIP"):
        raise ValueError(f"no-resolve 只能用在 IP 规则里：{line[:80]}")
    return Rule(kind, value, target, ("no-resolve",) if len(parts) == 4 else ())


def parse(group_lines: Iterable[str], rule_lines: Iterable[str]) -> Template:
    groups, lines = parse_groups(group_lines), list(rule_lines)
    names = {g.name for g in groups}
    last = [x.strip() for x in lines[-1].split(",")] if lines else []
    if len(last) != 2 or last[0].upper() != "MATCH":
        raise ValueError(f"最后一行必须是 MATCH,去向，例如 MATCH,{groups[0].name}")
    if last[1] not in names | {DIRECT}:
        raise ValueError(f"MATCH 的去向“{last[1][:60]}”不存在，可以填分组或 {DIRECT}")
    return Template(groups, [_rule(x, names | {DIRECT, REJECT}) for x in lines[:-1]], last[1])


# ---------- writing ----------
def _distinct[E: Entry](entries: Iterable[E], taken: Iterable[str]) -> list[E]:
    """Names of nodes and of groups share one space in these programs."""
    seen, out = {x.casefold() for x in taken}, []
    for e in entries:
        name, n = e.name, 1
        while name.casefold() in seen:
            n += 1
            name = f"{e.name} ({n})"
        seen.add(name.casefold())
        out.append(replace(e, name=name))
    return out


def _members(g: Group, nodes: list[str], words: dict[str, str]) -> list[str]:
    out = []
    for m in g.members:
        out += nodes if m == NODES else [words.get(m, m)]
    return out


def clash(entries: Iterable[Entry], t: Template, test_url: str) -> str:
    """YAML whose values are written like JSON, which is a part of YAML: no name can break out of its place."""
    def text(v: Any) -> str:
        return json.dumps(v, ensure_ascii=False)
    nodes = _distinct(entries, [g.name for g in t.groups] + sorted(RESERVED))
    out = [f"mixed-port: {LOCAL_PORT}", "allow-lan: false", "mode: rule", "log-level: warning", "", "proxies:"]
    out += ["  - " + text({"name": e.name, "type": "vmess", "server": e.address, "port": e.port, "uuid": e.uuid, "alterId": 0,
                           "cipher": "auto", "udp": True, "tls": False, "network": "tcp"}) for e in nodes]
    out += ["", "proxy-groups:"]
    for g in t.groups:
        test = {"url": test_url, "interval": TEST_SECONDS} if g.kind == "url-test" else {}
        out.append("  - " + text({"name": g.name, "type": g.kind, **test, "proxies": _members(g, [e.name for e in nodes], {})}))
    out += ["", "rules:"]
    out += ["  - " + text(",".join((r.kind, r.value, r.target, *r.options))) for r in t.rules]
    out.append("  - " + text(f"MATCH,{t.rest}"))
    return "\n".join(out) + "\n"


SING_BOX = {"DOMAIN": "domain", "DOMAIN-SUFFIX": "domain_suffix", "DOMAIN-KEYWORD": "domain_keyword", "IP-CIDR": "ip_cidr",
            "IP-CIDR6": "ip_cidr"}


def sing_box(entries: Iterable[Entry], t: Template, test_url: str) -> str:
    """For sing-box 1.12 and later. Names are not resolved on the user's device: the relay does that, as for other programs.

    GEOIP rules are left out, except LAN: here they would need a file from the internet before the first connection.
    """
    direct = "direct"
    nodes = _distinct(entries, [*(g.name for g in t.groups), direct])
    groups = []
    for g in t.groups:
        test = {"url": test_url, "interval": f"{TEST_SECONDS}s"} if g.kind == "url-test" else {}
        groups.append({"type": "selector" if g.kind == "select" else "urltest", "tag": g.name,
                       "outbounds": _members(g, [e.name for e in nodes], {DIRECT: direct}), **test})
    rules: list[dict[str, Any]] = [{"action": "sniff"}, {"protocol": "dns", "action": "hijack-dns"}]
    for r in t.rules:
        to = {"action": "reject"} if r.target == REJECT else {"outbound": direct if r.target == DIRECT else r.target}
        if r.kind == "GEOIP":
            if r.value == "LAN":
                rules.append({"ip_is_private": True, **to})
            continue
        key, last = SING_BOX[r.kind], rules[-1]
        if last.keys() == {key, *to} and last.items() >= to.items():
            last[key].append(r.value)
        else:
            rules.append({key: [r.value], **to})
    return json.dumps({
        "log": {"level": "warn"},
        "dns": {
            "servers": [{"type": "local", "tag": "local"},
                        {"type": "fakeip", "tag": "fake", "inet4_range": "198.18.0.0/15", "inet6_range": "fc00::/18"}],
            "rules": [{"query_type": ["A", "AAAA"], "server": "fake"}], "final": "local"},
        "inbounds": [{"type": "tun", "tag": "tun", "address": ["172.18.0.1/30", "fdfe:dcba:9876::1/126"], "auto_route": True,
                      "strict_route": True},
                     {"type": "mixed", "tag": "mixed", "listen": "127.0.0.1", "listen_port": LOCAL_PORT}],
        "outbounds": [*groups, *({"type": "vmess", "tag": e.name, "server": e.address, "server_port": e.port, "uuid": e.uuid,
                                  "security": "auto", "alter_id": 0} for e in nodes), {"type": "direct", "tag": direct}],
        "route": {"rules": rules, "final": direct if t.rest == DIRECT else t.rest, "auto_detect_interface": True,
                  "default_domain_resolver": "local"},
        "experimental": {"cache_file": {"enabled": True, "store_fakeip": True}},
    }, ensure_ascii=False, indent=1) + "\n"
