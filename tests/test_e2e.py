"""From the admin interface to a working connection, with the real Xray 26.11.9 and three fake landing nodes."""
import base64
import json
import os
import re
import socket
import subprocess
import time
from datetime import UTC, datetime

import pytest
from conftest import sign_in
from ixr.app import create_app
from ixr.db import lifecycle
from ixr.db.models import Rule, User
from ixr.settings import store
from ixr.xray.apply import Applier
from lab import XRAY, Client, Landing, XrayProcess, ask, free_port, read_link, until
from starlette.testclient import TestClient


@pytest.fixture(scope="module")
def landing(tmp_path_factory):
    assert XRAY.exists(), "needs the real Xray, see README"
    assert "26.11.9" in subprocess.run([XRAY, "version"], capture_output=True, text=True).stdout
    x = Landing(tmp_path_factory.mktemp("landing"))
    yield x
    x.close()


class Panel:
    def __init__(self, client, cfg, service, admin):
        self.http, self.cfg, self.service = client, cfg, service
        until(service.pid, 60)  # as long as the panel itself waits for Xray to check a file; it reads large lists for that
        until(lambda: not (cfg.storage.data_dir / "apply.pending").exists())
        sign_in(client, admin)

    def __call__(self, method, path, body=None, status=200, stage="done"):
        """Sends a request; if that starts a job, waits for its end."""
        r = self.http.request(method, "/api/admin" + path, json=body, params={"apply": "now"} if method != "GET" else None)
        if r.status_code != 202:
            assert r.status_code == status, r.text
            return r.json()
        answer = r.json()
        path = f"/jobs/{answer['job']}"
        answer["job"] = until(lambda: (j := self("GET", path))["state"] not in ("queued", "running") and j, 30)
        assert answer["job"]["stage"] == stage, answer
        return answer

    @property
    def overview(self):
        return self("GET", "/overview")

    def tick(self):
        self.http.app.app.app.state.applier.tick()

    def links(self, user_id):
        url = self("GET", f"/users/{user_id}")["subscriptions"]["v2ray"]
        r = self.http.get(url.removeprefix("https://panel.example.com"))
        assert r.status_code == 200, r.text
        return base64.b64decode(r.text).decode().split("\n")


# Two Xrays can listen on the same port, and the system then shares the connections out between them. So tests that run at
# the same time need probe ports of their own; not the default range, which the installation test on this machine uses.
PROBE = 23200 + 50 * int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])


@pytest.fixture
def panel(cfg, db, admin, tmp_path):
    with db.write() as s:  # plain http: the fake nodes' servers answer the latency probe themselves
        store.put(s, {"route.probe_url": "http://probe.example.com/generate_204", "health.test_url": "http://probe.example.com/204",
                      "route.probe_interval": 10,
                      "entry.probe_port_first": PROBE, "entry.probe_port_last": PROBE + 49,
                      "security.subscription_per_minute": 600}, "test")
    cfg = cfg.model_copy(update={
        "xray": cfg.xray.model_copy(update={"binary": XRAY, "api": f"127.0.0.1:{free_port()}"})})
    service = XrayProcess(cfg.xray.config, tmp_path / "relay.log")
    try:
        with TestClient(create_app(cfg, service), client=("127.0.0.1", 5), base_url="http://panel") as c:
            yield Panel(c, cfg, service, admin)
    finally:
        service.stop()


@pytest.fixture
def ready(panel, landing):
    """Three nodes, all with a line; one port; alice may use everything, bob only the line of node 2."""
    panel("PUT", "/settings", {"system.public_url": "https://panel.example.com", "entry.ixr_address": "127.0.0.1",
                               "entry.ix_port": free_port()})
    panel.nodes = {n: panel("POST", "/nodes", {"name": f"节点 {n}", **x})["id"] for n, x in landing.nodes.items()}
    for i in panel.nodes.values():
        panel("PUT", f"/nodes/{i}/line", {"enabled": True})
    panel.lines = {n: next(x["line_id"] for x in panel.overview["nodes"] if x["id"] == i) for n, i in panel.nodes.items()}
    panel.port = panel("POST", "/ports", {"port": free_port(), "alias": "main"})["id"]
    pid = panel.service.pid()
    a = panel("POST", "/users", {"username": "alice", "port_ids": [panel.port], "line_ids": list(panel.lines.values())})
    b = panel("POST", "/users", {"username": "bob", "port_ids": [], "line_ids": [panel.lines[2]]})
    assert a["applied"] == b["applied"] == "users" and panel.service.pid() == pid
    panel.alice, panel.bob = a["id"], b["id"]
    return panel


@pytest.fixture
def clients(tmp_path):
    made = []

    def make(links):
        made.append(Client(tmp_path, links))
        return made[-1]
    yield make
    for c in made:
        c.close()


ALICE = {n: f"alice | IX | 节点 {n}" for n in (1, 2, 3)}
MAIN = "alice | IXR | main"


def pool_up(c, name=MAIN):
    """Right after a start the pool blocks until the first latency probe has finished."""
    return until(lambda: (r := c.go(name)) != "blocked" and r)


def test_from_node_to_connection(ready, clients):
    links = ready.links(ready.alice)
    assert [read_link(x)["ps"] for x in links] == [MAIN, *ALICE.values()]
    c = clients(links)
    assert {n: c.go(name) for n, name in ALICE.items()} == {1: "node1", 2: "node2", 3: "node3"}  # tcp, ws+tls, grpc
    assert pool_up(c) in ("node1", "node2", "node3")
    # Neither loopback nor private addresses, from either kind of entry.
    private = ("127.0.0.1", "192.168.1.1", "10.0.0.1", "169.254.169.254")
    assert set(c.go_all(*((name, h) for name in (MAIN, ALICE[1]) for h in private))) == {"blocked"}


def test_rules_pools_and_dn42(ready, clients, db):
    """Default outlet, a rule of the port, the DN42 pool, and what happens when a pool is empty."""
    c = clients(ready.links(ready.alice))
    pool_up(c)
    assert c.go(MAIN, "wiki.dn42") == c.go(MAIN, "172.20.5.5") == "blocked"  # no node in the DN42 pool yet
    node3 = ready("GET", f"/nodes/{ready.nodes[3]}") | {"name": "HK dn42", "probe_port": None}
    assert ready("PUT", f"/nodes/{ready.nodes[3]}", node3)["applied"] == "restart"  # the keyword puts it into the pool
    with db.write() as s:
        s.add(Rule(port_id=ready.port, sort_order=1, name="r", ips=["11.22.7.0/24"], outlet_type="node",
                   outlet_node_id=ready.nodes[2]))
    port = ready.overview["ports"][0]
    assert ready("PUT", f"/ports/{ready.port}", {"port": port["port"], "alias": "main", "outlet_type": "node",
                                                 "outlet_id": ready.nodes[1]})["applied"] == "restart"
    until(lambda: c.go(MAIN, "wiki.dn42") == "node3")
    assert c.go(MAIN, "172.20.5.5") == "node3" and c.go(MAIN, "11.22.7.7") == "node2" and c.go(MAIN) == "node1"


def test_rules_through_the_interface(ready, clients):
    """Order, conditions, switch, pools: what the page saves is what the traffic does."""
    def rule(name, **kw):
        return {"port_id": ready.port, "name": name, **kw}
    first = ready("POST", "/rules", rule("a", domains="domain:video.example", outlet_type="node", outlet_id=ready.nodes[2]))["id"]
    second = ready("POST", "/rules", rule("b", domains="keyword:video", outlet_type="node", outlet_id=ready.nodes[3]))["id"]
    pool = ready("POST", "/pools", {"name": "one", "member_ids": [ready.nodes[1]]})["id"]
    ready("POST", "/rules", rule("c", ips="IP-CIDR,11.22.7.0/24,no-resolve", outlet_type="pool", outlet_id=pool))
    rest = ready("POST", "/rules", rule("d", match_all=True, outlet_type="block"))["id"]
    c = clients(ready.links(ready.alice))
    until(lambda: c.go(MAIN, "11.22.7.7") == "node1")
    assert c.go_all(*((MAIN, x) for x in ("www.video.example", "video.example.net", "other.example"))) == [
        "node2", "node3", "blocked"]

    ids = [r["id"] for r in ready.overview["rules"] if r["port_id"] == ready.port]
    assert ids[:2] == [first, second]
    ready("PUT", "/rules-order", {"port_id": ready.port, "ids": [second, first, *ids[2:]]})
    assert c.go(MAIN, "www.video.example") == "node3"
    pid = ready.service.pid()
    # A new name does not disturb anybody.
    assert ready("PUT", f"/rules/{rest}", rule("all", match_all=True, outlet_type="block"))["applied"] == "none"
    assert ready.service.pid() == pid
    ready("PUT", f"/rules/{second}", rule("b", enabled=False, domains="keyword:video", outlet_type="block"))
    ready("DELETE", f"/rules/{rest}")
    assert c.go(MAIN, "www.video.example") == "node2" and pool_up(c) in ("node1", "node2", "node3")
    if ips := ready.overview["local_ips"]:
        local = rule("local", domains="domain:here.example", outlet_type="local_ip", outlet_ip=ips[0])
        assert ready("POST", "/rules", local)["job"]
    r = ready("POST", "/rules", rule("x", ips="geoip:nowhere", outlet_type="block"), status=409)
    assert "NOWHERE" in r["error"]["message"].upper()
    assert ready("DELETE", f"/pools/{pool}", status=409)["error"]["code"] == "in_use"


def test_dns_servers_through_the_interface(ready, clients):
    """Users' DNS queries are answered by the first server of the list, asked through its own outlet."""
    names = iter(range(1000))

    def resolve(c):
        """A new name each time, because Xray remembers answers. Returns the last part of the address: the node."""
        name = b"".join(bytes([len(x)]) + x for x in (b"q%d" % next(names), b"example", b"org")) + b"\0"
        query = b"\x12\x34\1\0\0\1" + bytes(6) + name + b"\0\1\0\1"
        try:
            with c.open(MAIN, port=53, timeout=3) as s:
                s.sendall(len(query).to_bytes(2) + query)
                answer = s.recv(4096)
            return answer[-1] if answer[-4:-1] == bytes([203, 0, 113]) else None
        except OSError:
            return None
    ids = {n: ready("POST", "/dns", {"address": f"tcp://11.22.8.{n}:53", "outlet_type": "node",
                                     "outlet_id": ready.nodes[n]})["id"] for n in (2, 3)}
    rest = [d["id"] for d in ready.overview["dns"] if d["id"] not in ids.values()]
    assert ready("PUT", "/dns-order", {"ids": [ids[2], ids[3], *rest]})["applied"] == "restart"
    c = clients(ready.links(ready.alice))
    assert until(lambda: resolve(c)) == 2
    ready("PUT", "/dns-order", {"ids": [ids[3], ids[2], *rest]})
    assert until(lambda: resolve(c)) == 3
    # All kinds of addresses are accepted by the real Xray, and a server for certain names only is not asked for others.
    ready("PUT", f"/dns/{ids[3]}", {"address": "https://dns.example.com:8443/q?a=1", "domains": "domain:dn42",
                                    "skip_fallback": True, "outlet_type": "node", "outlet_id": ready.nodes[3]})
    ready("POST", "/dns", {"address": "2001:db8::1", "outlet_id": 1})
    assert until(lambda: resolve(c)) == 2
    ready("DELETE", f"/dns/{ids[3]}")
    assert ids[3] not in [d["id"] for d in ready.overview["dns"]]


def test_measuring_through_the_nodes(ready, landing):
    def nodes():
        return {n: next(x["status"] for x in ready.overview["nodes"] if x["id"] == i) for n, i in ready.nodes.items()}
    monitor = ready.http.app.app.app.state.monitor
    ready("PUT", "/settings", {"health.ip_check_url": "http://ip.example.com/ip"})
    job = ready("POST", "/probe", {})["job"]
    assert job["message"] == "测速完成，3 个节点都能正常访问"
    for n, st in nodes().items():
        assert (st["state"], st["resolved_ip"], st["exit_ip"]) == ("ok", "127.0.0.1", f"203.0.113.{n}")
        assert st["latency_ms"] >= 1 and st["exit_ms"] >= 1 and st["checked_at"] and st["exit_checked_at"]
    tests = {n: ready("GET", f"/nodes/{i}/tests") for n, i in ready.nodes.items()}
    assert all(t["tests"][0]["ok"] and t["tests"][0]["ms"] >= 1 and t["tests"][0]["pool"] is None for t in tests.values())
    first = next(x for x in ready.overview["nodes"] if x["id"] == ready.nodes[1])["test"]
    assert first["ok"] and first["rate"] == 100 and first["count"] >= 1
    assert len(first["hours"]) == 24 and {x for x in first["hours"] if x is not None} == {1}
    # The DN42 pool has an address of its own: a DNS server, asked through each of its nodes. Neither needs a restart.
    pool = next(p for p in ready.overview["pools"] if p["name"] == "DN42")
    assert ready("PUT", f"/pools/{pool['id']}", {"name": "DN42", "keyword": "节点 3"})["job"]
    pid = ready.service.pid()
    dn42 = {"name": "DN42", "keyword": "节点 3", "test_url": "tcp://11.22.8.3:53"}
    assert ready("PUT", f"/pools/{pool['id']}", dn42)["applied"] == "none"
    node1 = ready("GET", f"/nodes/{ready.nodes[1]}")
    assert ready("PUT", f"/nodes/{ready.nodes[1]}", node1 | {"test_url": "http://other.example.com/"})["applied"] == "none"
    assert ready.service.pid() == pid
    ready("POST", "/probe", {})
    got = ready("GET", f"/nodes/{ready.nodes[3]}/tests")["tests"][:2]
    assert {(t["pool"], t["ok"]) for t in got} == {(None, True), ("DN42", True)}
    assert ready("GET", f"/nodes/{ready.nodes[1]}/tests")["url"] == "http://other.example.com/"
    try:
        landing.procs[2].stop()
        assert "1 个不通：节点 2" in ready("POST", "/probe", {"node_id": ready.nodes[2]})["job"]["message"]
        assert nodes()[2]["state"] == "watching" and nodes()[2]["exit_ip"] is None and nodes()[1]["exit_ip"]
        pid = ready.service.pid()
        monitor.check()
        monitor.check()
        assert nodes()[2]["state"] == "offline" and nodes()[3]["state"] == "ok" and ready.service.pid() == pid
    finally:
        landing.procs[2].restart()
    until(lambda: monitor.check() or nodes()[2]["state"] == "ok")
    ready.http.post("/api/admin/ports", json={"port": free_port(), "alias": "later"}, params={"apply": "later"})
    assert "还没有生效" in ready("POST", "/probe", {}, stage="failed")["job"]["message"]


def test_all_nodes_down_blocks(ready, clients, landing):
    c = clients(ready.links(ready.alice))
    pool_up(c)
    try:
        for p in landing.procs.values():
            p.stop()
        assert c.go(MAIN) == c.go(ALICE[1]) == "blocked"
    finally:
        for p in landing.procs.values():
            p.restart()


def test_users_change_without_disturbing_anyone(ready, clients):
    """Spec 8.7: the process number stays the same and other people's connections stay open."""
    pid, starts = ready.service.pid(), ready.service.starts
    alice, bob = clients(ready.links(ready.alice)), clients(old_links := ready.links(ready.bob))
    with alice.open(ALICE[1]) as long:
        assert ask(long) == "node1" and bob.go("bob | IX | 节点 2") == "node2"

        def bob_can(c):
            return c.go("bob | IX | 节点 2") == "node2"
        grant = ready("GET", f"/users/{ready.bob}")["grants"][0]["id"]
        ready("POST", f"/grants/{grant}/uuid", {})
        fresh = clients(ready.links(ready.bob))
        assert bob_can(fresh) and not bob_can(bob)
        ready("PUT", f"/users/{ready.bob}", {"username": "bob", "enabled": False})
        assert not bob_can(fresh)
        ready("PUT", f"/users/{ready.bob}", {"username": "bob", "enabled": True})
        assert bob_can(fresh)
        carol = ready("POST", "/users", {"username": "carol", "line_ids": [ready.lines[3]]})["id"]
        assert clients(ready.links(carol)).go("carol | IX | 节点 3") == "node3"
        ready("DELETE", f"/users/{ready.bob}")
        assert not bob_can(fresh)
        # Renaming touches neither Xray nor the connection; the new name shows up in the subscription.
        node = ready("GET", f"/nodes/{ready.nodes[1]}") | {"name": "Tokyo"}
        parsed = ready("POST", "/nodes/parse", {"link": ready("GET", f"/nodes/{ready.nodes[1]}/link")["link"]})["node"]
        assert parsed.items() <= (node | {"name": parsed["name"]}).items()
        assert ready("PUT", f"/nodes/{ready.nodes[1]}", node)["applied"] == "none"
        assert read_link(ready.links(ready.alice)[1])["ps"] == "alice | IX | Tokyo"
        assert ask(long) == "node1"
    assert (ready.service.pid(), ready.service.starts) == (pid, starts) and len(old_links) == 1


def test_expired_users_are_removed_by_the_regular_check(ready, clients, db):
    c = clients(ready.links(ready.bob))
    assert c.go("bob | IX | 节点 2") == "node2"
    with db.write() as s:
        s.get_one(User, ready.bob).expires_at = datetime.now(UTC)
    ready.tick()
    assert c.go("bob | IX | 节点 2") == "blocked"


def test_quota_from_traffic_to_block_and_back(ready, clients, landing):
    """Spec 8.7: used up, cleared, Xray restarted: billed exactly once, the process number changes only for the restart."""
    pid, name, path = ready.service.pid(), "bob | IX | 节点 2", f"/users/{ready.bob}"
    c = clients(ready.links(ready.bob))

    def talk(n, size=50_000):
        with c.open(name, timeout=5) as s:
            for _ in range(n):
                s.sendall(b"x" * size)
                left = size
                while left > 0:
                    left -= len(s.recv(65536))

    def used():
        return ready("GET", path)["used_bytes"]
    ready("PUT", path, {"username": "bob", "quota_bytes": 1_000_000})
    talk(3)
    ready.tick()
    first = used()
    assert 300_000 <= first < 310_000 and ready("GET", path)["status"] == "active"
    ready.tick()
    assert used() == first
    talk(8)
    ready.tick()
    r = ready("GET", path)
    assert r["used_bytes"] > 1_000_000 and r["status"] == "quota_exhausted" and c.go(name) == "blocked"
    info = ready.http.get(ready("GET", f"/users/{ready.alice}")["subscriptions"]["surge"].removeprefix("https://panel.example.com"))
    assert info.status_code == 200
    # Clearing settles first, so nothing used before it is billed to the new period.
    assert ready("POST", path + "/clear-usage")["applied"] == "users"
    r = ready("GET", path)
    assert r["used_bytes"] == 0 and r["status"] == "active" and r["total_bytes"] > 1_000_000
    talk(1)
    assert ready.service.pid() == pid
    # A restart in between: what was used right before it is not lost, what comes after it is not billed twice.
    ready("POST", "/ports", {"port": free_port(), "alias": "second"})
    assert ready.service.pid() != pid and 100_000 <= used() < 105_000
    before = used()
    talk(1)
    ready.tick()
    assert 100_000 <= used() - before < 105_000
    u = ready("GET", "/usage")
    bob = next(x for x in u["users"] if x["username"] == "bob")
    assert bob["up"] + bob["down"] == ready("GET", path)["total_bytes"] == sum(
        g["up"] + g["down"] for g in ready("GET", f"/usage/users/{ready.bob}")["grants"])
    node = next(x for x in u["nodes"] if x["name"] == "节点 2")
    ix = next(x for x in u["ports"] if x["id"] == 0)
    # Xray itself leaves out part of the large writes here, see docs/xray-findings.md.
    assert min(node["up"] + node["down"], ix["up"] + ix["down"]) > 800_000 and u["updated_at"] and u["since"]

def test_refused_change_leaves_everything_as_it_was(ready, clients, db):
    """A configuration Xray rejects, and one that passes the check but cannot start because a port is taken."""
    c = clients(ready.links(ready.alice))
    pid, before = ready.service.pid(), ready.cfg.xray.config.read_bytes()
    node = ready("GET", f"/nodes/{ready.nodes[1]}")
    r = ready("PUT", f"/nodes/{ready.nodes[1]}", node | {"tls": True, "fingerprint": "nonsense"}, status=409)
    assert "nonsense" in r["error"]["message"] and ready.service.pid() == pid
    assert ready("GET", f"/nodes/{ready.nodes[1]}") == node and ready.cfg.xray.config.read_bytes() == before

    with socket.socket() as thief:  # takes the port between the check and the start
        thief.bind(("0.0.0.0", 0))
        wanted = thief.getsockname()[1]
        started = time.monotonic()
        r = ready("POST", "/ports", {"port": wanted, "alias": "late"}, stage="rolled_back")
        assert time.monotonic() - started < 8  # everybody is offline meanwhile
    assert r["job"]["state"] == "failed" and "已恢复到上一个版本" in r["job"]["message"]
    assert len(ready.overview["ports"]) == 1 and ready.cfg.xray.config.read_bytes() == before
    assert not (ready.cfg.storage.data_dir / "apply.pending").exists()
    assert c.go(ALICE[1]) == "node1" and ready.overview["problem"] is None


def test_start_up_repairs_a_wrong_or_missing_file(ready, clients, tmp_path):
    c = clients(ready.links(ready.alice))
    good = ready.cfg.xray.config.read_bytes()
    db = lifecycle.open_database(ready.cfg)
    a = Applier(ready.cfg, db, ready.service)
    for damage in (lambda f: f.write_text("{}"), lambda f: f.unlink(), lambda f: ready.service.stop(),
                   lambda f: a.marker.touch()):
        damage(ready.cfg.xray.config)
        starts = ready.service.starts
        a.align()
        assert a.problem is None and not a.marker.exists() and ready.service.starts == starts + 1
        assert ready.cfg.xray.config.read_bytes() == good and c.go(ALICE[1]) == "node1"
    a.align()
    assert ready.service.starts == starts + 1  # nothing wrong: no restart
    db.close()


def test_versions_through_the_interface(ready, clients):
    """Ask, save for later, apply, look at the versions, go back."""
    def raw(method, path, body=None, **params):
        return ready.http.request(method, "/api/admin" + path, json=body, params=params)
    pid = ready.service.pid()
    port = {"port": free_port(), "alias": "second", "outlet_type": "block"}
    r = raw("POST", "/ports", port)
    assert r.status_code == 409 and r.json()["error"]["code"] == "restart_needed" and len(ready.overview["ports"]) == 1
    second = raw("POST", "/ports", port, apply="later").json()
    assert second["applied"] == "saved" and ready.overview["waiting"] == 1 and ready.service.pid() == pid
    ready("POST", "/apply")
    assert ready.overview["waiting"] == 0 and ready.overview["job"] is None and ready.service.pid() != pid
    ready("PUT", f"/users/{ready.bob}", {"username": "bob", "port_ids": [second["id"]]})

    versions = ready("GET", "/revisions")
    top, before = versions["revisions"][:2]
    assert versions["current"] == top["id"] and top["summary"] == "新增端口“second”" and top["state"] == "applied"
    assert "snapshot" not in top
    r = raw("POST", f"/revisions/{before['id']}/restore", apply="now")
    assert r.status_code == 409 and "端口“second”" in r.json()["error"]["message"]
    r = raw("POST", f"/revisions/{before['id']}/restore", apply="now", confirm="true")
    until(lambda: ready("GET", f"/jobs/{r.json()['job']}")["state"] == "succeeded")
    assert len(ready.overview["ports"]) == 1 and [g["kind"] for g in ready("GET", f"/users/{ready.bob}")["grants"]] == ["line"]
    assert clients(ready.links(ready.bob)).go("bob | IX | 节点 2") == "node2"
    ready("POST", "/revisions/9999/restore", status=404)
    ready("GET", "/jobs/9999", status=404)
    assert ready("POST", "/apply", status=409)["error"]["code"] == "nothing_to_apply"


def test_subscription_formats(ready):
    user = ready("GET", f"/users/{ready.alice}")
    path = {f: u.removeprefix("https://panel.example.com") for f, u in user["subscriptions"].items()}
    r = ready.http.get(path["surge"])
    lines = r.text.splitlines()
    assert lines[0] == f"#!MANAGED-CONFIG {user['subscriptions']['surge']} interval=86400 strict=false"
    assert lines[2] == "[Proxy]" and len(lines) == 7
    assert re.fullmatch(r"alice \| IXR \| main = vmess, 127\.0\.0\.1, \d+, username=[0-9a-f-]{36}, vmess-aead=true, tls=false",
                        lines[3])
    assert r.headers["subscription-userinfo"] == "upload=0; download=0"
    assert base64.b64decode(r.headers["profile-title"].removeprefix("base64:")).decode() == "IXR - alice"
    assert ready.http.get(path["v2ray"].replace("format=v2ray", "format=base64")).text == ready.http.get(path["v2ray"]).text
    assert set(path) == {"v2ray", "surge", "clash", "sing-box"}
    boxes = [x for x in json.loads(ready.http.get(path["sing-box"]).text)["outbounds"] if x["type"] == "vmess"]
    links = [read_link(x) for x in ready.links(ready.alice)]
    assert [(x["tag"], x["server"], x["server_port"], x["uuid"]) for x in boxes] == [
        (x["ps"], x["add"], int(x["port"]), x["id"]) for x in links]
    assert ready.http.get(path["clash"]).text.count('"type": "vmess"') == 4
    ready("POST", f"/users/{ready.alice}/token")
    assert ready.http.get(path["v2ray"]).status_code == 404


def test_generated_file_is_readable_by_xrays_group_only(ready):
    assert ready.cfg.xray.config.stat().st_mode & 0o777 == 0o640
    assert json.loads(ready.cfg.xray.config.read_bytes())["api"]["listen"] == ready.cfg.xray.api
