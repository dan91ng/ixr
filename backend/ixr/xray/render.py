"""Database -> Xray configuration (spec section 4). Same content in, byte-identical configuration out."""
import copy
import ipaddress
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ixr.db.models import DnsServer, Grant, Line, Node, Pool, PoolMember, Port, Rule, User
from ixr.db.types import utcnow
from ixr.settings import store

BLOCK = "block"
DNS_OUT = "dns-out"
LINE_INBOUND = "ix"
# Renamed to "firewall" from 26.12.22 on (spec 8.3).
FINAL_RULES = "finalRules"

# Never reachable through the relay, whatever the exempt networks say (spec 5.6).
ALWAYS_BLOCKED = ["0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "224.0.0.0/3", "::/127", "fe80::/10", "ff00::/8"]
PRIVATE = ["10.0.0.0/8", "100.64.0.0/10", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "fc00::/7"]


def node_tag(i: int) -> str:
    return f"node-{i:06d}"


def probe_tag(i: int) -> str:
    return f"probe-{i:06d}"


def port_tag(i: int) -> str:
    return f"port-{i:06d}"


def pool_tag(i: int) -> str:
    return f"pool-{i:06d}"


def dns_tag(i: int) -> str:
    return f"dns-{i:06d}"


def local_tag(ip: str) -> str:
    return f"local-{ip}"


def blocked_networks(exempt: list[str]) -> list[str]:
    """Private and reserved ranges minus the exempt ones. Xray has no "except", so the ranges are cut up here."""
    parts = [ipaddress.ip_network(n) for n in PRIVATE]
    for e in map(ipaddress.ip_network, exempt):
        cut = []
        for p in parts:
            if p.version != e.version or not p.overlaps(e):
                cut.append(p)
            elif e != p and e.subnet_of(p):
                cut.extend(p.address_exclude(e))
        parts = cut
    parts += [ipaddress.ip_network(n) for n in ALWAYS_BLOCKED]
    return [str(n) for n in sorted(parts, key=lambda n: (n.version, int(n.network_address), n.prefixlen))]


def _stream(p: dict[str, Any]) -> dict[str, Any]:
    network, host, path = p["network"], p["host"], p["path"]
    s: dict[str, Any] = {"network": network}
    if network == "ws":
        s["wsSettings"] = {"path": path or "/", **({"host": host} if host else {})}
    elif network == "grpc":
        s["grpcSettings"] = {"serviceName": path}
    elif p["header_type"] == "http":
        request = {"path": [path or "/"], **({"headers": {"Host": [host]}} if host else {})}
        s["tcpSettings"] = {"header": {"type": "http", "request": request}}
    if p["tls"]:
        tls: dict[str, Any] = {}
        if name := p["sni"] or host:
            tls["serverName"] = name
        if p["alpn"]:
            tls["alpn"] = p["alpn"]
        if p["fingerprint"]:
            tls["fingerprint"] = p["fingerprint"]
        if p["cert_sha256"]:
            tls["pinnedPeerCertSha256"] = p["cert_sha256"]
        s |= {"security": "tls", "tlsSettings": tls}
    return s


def _node_outbound(n: Node) -> dict[str, Any]:
    if n.protocol != "vmess":
        raise ValueError(f"节点“{n.name}”的协议 {n.protocol} 还不支持")
    p = n.params
    return {"tag": node_tag(n.id), "protocol": "vmess",
            "settings": {"address": n.address, "port": n.port, "id": p["id"], "security": p["security"]},
            "streamSettings": _stream(p)}


def in_pool(p: Pool, n: Node, picked: set[int]) -> bool:
    """`picked`: the nodes that were put into the pool by hand."""
    word = p.keyword.strip().casefold()
    return p.is_system or n.id in picked or bool(word and word in n.name.casefold())


def user_status(u: User, now: datetime) -> str:
    """Priority: disabled > expired > quota exhausted > active (F-62)."""
    if not u.enabled:
        return "disabled"
    if u.expires_at is not None and u.expires_at <= now:
        return "expired"
    if u.quota_bytes is not None and u.period_up + u.period_down >= u.quota_bytes:
        return "quota_exhausted"
    return "active"


def render(s: Session, api: str) -> dict[str, Any]:
    conf = store.get_many(s, ["entry.ix_port", "route.hijack_dns", "route.exempt_networks", "route.dns_strategy",
                              "route.probe_url", "route.probe_interval", "route.access_log"])
    nodes = {n.id: n for n in s.scalars(select(Node).where(Node.deleted_at.is_(None), Node.enabled).order_by(Node.id))}
    ports = s.scalars(select(Port).where(Port.deleted_at.is_(None), Port.enabled).order_by(Port.id)).all()
    lines = [x for x in s.scalars(select(Line).where(Line.deleted_at.is_(None), Line.enabled).order_by(Line.id))
             if x.node_id in nodes]
    rules = s.scalars(select(Rule).where(Rule.enabled).order_by(Rule.sort_order, Rule.id)).all()
    dns = s.scalars(select(DnsServer).where(DnsServer.enabled).order_by(DnsServer.sort_order, DnsServer.id)).all()
    pools = s.scalars(select(Pool).order_by(Pool.id)).all()
    picked: dict[int, set[int]] = {}
    for m in s.scalars(select(PoolMember)):
        picked.setdefault(m.pool_id, set()).add(m.node_id)

    balancers = []
    for p in pools:
        members = [node_tag(n.id) for n in nodes.values() if in_pool(p, n, picked.get(p.id, set()))]
        if members:
            fallback = node_tag(p.fallback_node_id) if p.fallback_node_id in nodes else BLOCK
            balancers.append({"tag": pool_tag(p.id), "selector": members, "strategy": {"type": "leastPing"},
                              "fallbackTag": fallback})
    filled = {b["tag"] for b in balancers}

    def outlet(o: Rule | Port | DnsServer) -> dict[str, str]:
        """An outlet that is unavailable blocks; it never falls through to another way out (F-35)."""
        if o.outlet_type == "node" and o.outlet_node_id in nodes:
            return {"outboundTag": node_tag(o.outlet_node_id)}
        if o.outlet_type == "pool" and pool_tag(o.outlet_pool_id) in filled:
            return {"balancerTag": pool_tag(o.outlet_pool_id)}
        if o.outlet_type == "local_ip":
            return {"outboundTag": local_tag(o.outlet_ip)}
        return {"outboundTag": BLOCK}

    private = blocked_networks(conf["route.exempt_networks"])
    ix_port = conf["entry.ix_port"]
    port_tags = [port_tag(p.id) for p in ports]
    entries = port_tags + ([LINE_INBOUND] if ix_port else [])
    rules_out: list[dict[str, Any]] = []

    def add(name: str, target: dict[str, str], **match) -> None:
        # An empty inbound list would match every inbound, so such a rule is left out altogether.
        if match.get("inboundTag") != []:
            rules_out.append({"ruleTag": name, **match, **target})

    def add_data(r: Rule, inbounds: list[str]) -> None:
        match = {} if r.match_all else {k: v for k, v in (("domain", r.domains), ("ip", r.ips)) if v}
        add(f"rule-{r.id:06d}", outlet(r), inboundTag=inbounds, **match)

    # The API listens by itself (api.listen), so segment 1 of the spec needs no rule.
    for n in nodes.values():
        if n.probe_port:
            add(probe_tag(n.id), {"outboundTag": node_tag(n.id)}, inboundTag=[probe_tag(n.id)])
    for d in dns:
        add(dns_tag(d.id), outlet(d), inboundTag=[dns_tag(d.id)])
    if conf["route.hijack_dns"]:
        add("hijack-dns", {"outboundTag": DNS_OUT}, inboundTag=port_tags, port="53")
    add("no-private", {"outboundTag": BLOCK}, inboundTag=entries, ip=private)
    if ix_port:
        for x in lines:
            add(f"line-{x.id:06d}", {"outboundTag": node_tag(x.node_id)}, inboundTag=[LINE_INBOUND],
                user=[rf"regexp:^u\d+\.l{x.id}\.g\d+@"])
        add("line-rest", {"outboundTag": BLOCK}, inboundTag=[LINE_INBOUND])
    for r in rules:
        if r.port_id is None:
            add_data(r, port_tags)
    for p in ports:
        for r in rules:
            if r.port_id == p.id:
                add_data(r, [port_tag(p.id)])
    for p in ports:
        add(f"default-{port_tag(p.id)}", outlet(p), inboundTag=[port_tag(p.id)])
    add("rest", {"outboundTag": BLOCK}, network="tcp,udp")

    live_ports, live_lines = {p.id for p in ports}, {x.id for x in lines}
    now = utcnow()
    clients: dict[str, list[dict[str, str]]] = {tag: [] for tag in entries}
    for g, u in s.execute(select(Grant, User).join(User, User.id == Grant.user_id)
                          .where(Grant.active, User.deleted_at.is_(None)).order_by(Grant.id)):
        tag = LINE_INBOUND if g.kind == "line" else port_tag(g.port_id)
        if tag in clients and (g.line_id in live_lines or g.port_id in live_ports) and user_status(u, now) == "active":
            clients[tag].append({"id": g.uuid, "email": g.tag})

    def entry(tag: str, port: int, route_only: bool, sniff: bool) -> dict[str, Any]:
        out = {"tag": tag, "listen": "0.0.0.0", "port": port, "protocol": "vmess",  # noqa: S104
               "settings": {"clients": clients[tag]}, "streamSettings": {"network": "tcp"}}
        if sniff:
            out["sniffing"] = {"enabled": True, "destOverride": ["http", "tls", "quic"], "routeOnly": route_only}
        return out

    inbounds = [entry(port_tag(p.id), p.port, p.sniff_route_only, p.sniffing) for p in ports]
    if ix_port:
        inbounds.append(entry(LINE_INBOUND, ix_port, True, True))
    inbounds += [{"tag": probe_tag(n.id), "listen": "127.0.0.1", "port": n.probe_port, "protocol": "socks",
                  "settings": {"udp": False}} for n in nodes.values() if n.probe_port]

    # The first outbound receives whatever no rule matched, so it must be the blocking one.
    outbounds: list[dict[str, Any]] = [{"tag": BLOCK, "protocol": "blackhole"}]
    outbounds += [_node_outbound(n) for n in nodes.values()]
    for ip in sorted({r.outlet_ip for r in rules if r.outlet_type == "local_ip"}):
        # Second line of defence: names that resolve to private addresses. "delay" 0 closes at once instead of after 30-90 s.
        outbounds.append({"tag": local_tag(ip), "protocol": "freedom", "sendThrough": ip, "settings": {
            FINAL_RULES: [{"action": "block", "ip": private, "delay": "0"}, {"action": "allow"}]}})
    outbounds.append({"tag": DNS_OUT, "protocol": "dns"})

    config: dict[str, Any] = {
        "log": {"loglevel": "warning", "access": "" if conf["route.access_log"] else "none"},
        "api": {"tag": "api", "listen": api, "services": ["HandlerService", "StatsService"]},
        "stats": {},
        "policy": {"levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True}},
                   "system": {f"stats{side}{way}": True for side in ("Inbound", "Outbound") for way in ("Uplink", "Downlink")}},
        "dns": {"queryStrategy": conf["route.dns_strategy"], "servers": [
            {"tag": dns_tag(d.id), "address": d.address, **({"domains": d.domains} if d.domains else {}),
             **({"skipFallback": True} if d.skip_fallback else {})} for d in dns]},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "routing": {"domainStrategy": "IPIfNonMatch", "rules": rules_out, "balancers": balancers},
    }
    if balancers:
        # Without concurrency the nodes are probed one after another, a whole interval apart.
        config["observatory"] = {"subjectSelector": [node_tag(i) for i in nodes], "probeUrl": conf["route.probe_url"],
                                 "probeInterval": f"{conf['route.probe_interval']}s", "enableConcurrency": True}
    return config


def structure(config: dict[str, Any]) -> dict[str, Any]:
    """The part whose change needs a restart: everything except who may connect."""
    c = copy.deepcopy(config)
    for i in c["inbounds"]:
        i["settings"].pop("clients", None)
    return c


def users_by_inbound(config: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {i["tag"]: {c["email"]: c["id"] for c in i["settings"]["clients"]}
            for i in config["inbounds"] if i["protocol"] == "vmess"}


def dump(config: dict[str, Any]) -> bytes:
    return (json.dumps(config, ensure_ascii=False, indent=1) + "\n").encode()
