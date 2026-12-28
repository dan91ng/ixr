"""Rules, pools and the state of the nodes. No Xray needed; the way through it is in test_e2e.py."""
import json
import socket
import ssl
import threading
import uuid

import pytest
from conftest import sign_in
from ixr import manage, monitor, routing
from ixr.app import create_app
from ixr.db.models import Job, Node, NodeStatus, NodeTest, Pool, PoolMember, Port, Rule
from ixr.errors import ApiError
from ixr.manage import NodeIn, PortIn
from ixr.monitor import Monitor, note
from ixr.routing import OrderIn, PoolIn, RuleIn
from ixr.settings import store
from lab import make_cert
from sqlalchemy import select
from starlette.testclient import TestClient


# ---------- what is typed into a rule ----------
def test_domains_are_split_and_tidied():
    text = ("domain:Example.com, geosite:google\nfull:a.example.com keyword:video\nregexp:^a{1,2}, b$\n"
            "plain.example.com\ndomain:例子.com")
    assert routing.parse_domains(text + "\ndomain:example.com") == [
        "domain:example.com", "geosite:google", "full:a.example.com", "keyword:video", "regexp:^a{1,2}, b$", "plain.example.com",
        "domain:xn--fsqu00a.com"]


def test_addresses_are_split_and_tidied():
    text = ("1.1.1.1/24, 8.8.8.8\nIP-CIDR,10.1.0.0/16,no-resolve\nip-cidr6, 2001:db8::/32 , no-resolve\n"
            "IP-CIDR,9.9.9.9/32\ngeoip:telegram geoip:!cn")
    assert routing.parse_ips(text + "\next-ip:my.dat:x\n8.8.8.8") == [
        "1.1.1.0/24", "8.8.8.8", "10.1.0.0/16", "2001:db8::/32", "9.9.9.9/32", "geoip:telegram", "geoip:!cn", "ext-ip:my.dat:x"]


@pytest.mark.parametrize("parse, text, words", [
    ("domains", "*", "匹配全部"), ("ips", "1.1.1.1 *", "匹配全部"), ("domains", "*.example.com", "domain:example.com"),
    ("domains", "https://example.com/", "域名格式"), ("domains", "domain:", "域名格式"), ("domains", "geosite:", "域名格式"),
    ("domains", "domain:a_b!c", "域名格式"), ("domains", "ext:../../etc/x:y", "域名格式"), ("ips", "1.1.1.300", "IP 格式"),
    ("ips", "1.1.1.1/33", "IP 格式"), ("ips", "example.com", "IP 格式"), ("ips", "ext-ip:/etc/x:y", "IP 格式"),
    ("domains", " ".join(f"a{i}.example" for i in range(5001)), "最多")])
def test_wrong_conditions(parse, text, words):
    with pytest.raises(ApiError, match=words) as e:
        getattr(routing, f"parse_{parse}")(text)
    assert e.value.field == parse


# ---------- saving ----------
def node(s, cfg, name, **kw):
    return manage.save_node(s, cfg, NodeIn(name=name, address="node.invalid", port=443, id=str(uuid.uuid4()), **kw))


def rule(name="r", **kw):
    return RuleIn(**{"name": name, "domains": "domain:example.com", "outlet_type": "block", **kw})


def test_rules_are_saved_ordered_and_deleted(cfg, db, monkeypatch):
    monkeypatch.setattr(routing, "local_ips", lambda: ["198.51.100.4"])
    with db.write() as s:
        n = node(s, cfg, "n")
        p = manage.save_port(s, cfg, PortIn(port=20001, alias="p"))
        fast = s.scalars(select(Pool.id).where(Pool.is_system)).one()
        a = routing.save_rule(s, rule("a", port_id=p.id, outlet_type="node", outlet_id=n.id))
        b = routing.save_rule(s, rule("b", port_id=p.id, outlet_type="local_ip", outlet_ip="198.51.100.4", ips="8.8.8.8"))
        c = routing.save_rule(s, rule("c", port_id=p.id, outlet_type="pool", domains="", match_all=True))
        assert (a.sort_order, b.sort_order, c.sort_order) == (10, 20, 30) and c.outlet_pool_id == fast and b.domains and b.ips
        everywhere = routing.save_rule(s, rule("global"))
        assert everywhere.sort_order == 30  # after the two that came with the database
        routing.order_rules(s, OrderIn(port_id=p.id, ids=[c.id, a.id, b.id]))
        assert c.sort_order < a.sort_order < b.sort_order
        for ids in ([a.id, b.id], [a.id, b.id, c.id, everywhere.id], [a.id, a.id, b.id, c.id]):
            with pytest.raises(ApiError, match="刷新"):
                routing.order_rules(s, OrderIn(port_id=p.id, ids=ids))
        # The machine lost that address: the rule can still be switched off, but no other rule can take it.
        monkeypatch.setattr(routing, "local_ips", list)
        gone = {"outlet_type": "local_ip", "outlet_ip": "198.51.100.4"}
        assert routing.save_rule(s, rule("b", enabled=False, **gone), b.id).enabled is False
        with pytest.raises(ApiError, match="没有这个 IP"):
            routing.save_rule(s, rule("other", **gone))
        # Changing the outlet clears the columns of the previous one, otherwise the database would refuse.
        routing.save_rule(s, rule("b2", outlet_type="node", outlet_id=n.id), b.id)
        assert (b.name, b.outlet_ip, b.outlet_node_id, b.ips, b.port_id) == ("b2", None, n.id, [], p.id)
        with pytest.raises(ApiError, match="规则“a”"):
            manage.delete_node(s, n.id, True)
        routing.delete_rule(s, a.id)
        with pytest.raises(ApiError, match="已不存在"):
            routing.delete_rule(s, a.id)


@pytest.mark.parametrize("kw, field", [
    ({"domains": ""}, "domains"), ({"match_all": True}, "match_all"), ({"name": " "}, "name"),
    ({"outlet_type": "node"}, None), ({"outlet_type": "node", "outlet_id": 99}, None),
    ({"outlet_type": "pool", "outlet_id": 99}, None),
    ({"outlet_type": "local_ip", "outlet_ip": "203.0.113.99"}, "outlet_ip"), ({"outlet_type": "local_ip"}, "outlet_ip"),
    ({"outlet_type": "direct"}, "outlet_type"), ({"port_id": 99}, None)])
def test_wrong_rules(cfg, db, kw, field):
    with db.write() as s, pytest.raises(ApiError) as e:
        routing.save_rule(s, rule(**kw))
    assert e.value.field == field


def test_local_addresses_are_found():
    assert all(socket.inet_aton(ip) and not ip.startswith("127.") for ip in routing.local_ips())


def test_pools(cfg, db):
    def members(p):
        return set(s.scalars(select(PoolMember.node_id).where(PoolMember.pool_id == p.id)))
    with db.write() as s:
        a, b, c = (node(s, cfg, x) for x in "abc")
        p = routing.save_pool(s, PoolIn(name=" 欧洲 ", keyword=" EU ", member_ids=[a.id, b.id, a.id], fallback_node_id=c.id))
        assert (p.name, p.keyword, p.fallback_type, p.fallback_node_id, members(p)) == ("欧洲", "EU", "node", c.id, {a.id, b.id})
        routing.save_pool(s, PoolIn(name="欧洲", member_ids=[b.id, c.id]), p.id)
        assert (p.keyword, p.fallback_type, p.fallback_node_id, members(p)) == ("", "block", None, {b.id, c.id})
        with pytest.raises(ApiError, match="欧洲"):
            routing.save_pool(s, PoolIn(name="欧洲"))
        with pytest.raises(ApiError, match="节点"):
            routing.save_pool(s, PoolIn(name="x", member_ids=[99]))

        fast = s.scalars(select(Pool).where(Pool.is_system)).one()
        routing.save_pool(s, PoolIn(name=fast.name, fallback_node_id=a.id), fast.id)
        assert fast.fallback_node_id == a.id
        for change in ({"name": "other"}, {"name": fast.name, "keyword": "x"}, {"name": fast.name, "member_ids": [a.id]}):
            with pytest.raises(ApiError, match="总是包含"):
                routing.save_pool(s, PoolIn(**change), fast.id)
        with pytest.raises(ApiError, match="系统自带"):
            routing.delete_pool(s, fast.id)


def test_a_pool_in_use_cannot_be_deleted(cfg, db):
    with db.write() as s:
        dn42 = s.scalars(select(Pool).where(Pool.name == "DN42")).one()
        with pytest.raises(ApiError, match="全局规则“DN42 域名”.*DNS 服务器"):
            routing.delete_pool(s, dn42.id)
        p = routing.save_pool(s, PoolIn(name="p"))
        port = manage.save_port(s, cfg, PortIn(port=20001, alias="main", outlet_id=p.id))
        r = routing.save_rule(s, rule("video", port_id=port.id, outlet_type="pool", outlet_id=p.id))
        with pytest.raises(ApiError, match="端口“main”的规则“video”、端口“main”的默认出口"):
            routing.delete_pool(s, p.id)
        manage.delete_port(s, port.id, True)
        routing.delete_pool(s, p.id)  # only the deleted port still names it
    with db.read() as s:
        assert s.get(Pool, p.id) is None and s.get(Rule, r.id) is None and s.get_one(Port, port.id).outlet_type == "block"


# ---------- the state of a node ----------
def test_offline_after_three_failures_and_back_after_two_successes():
    st = NodeStatus(state="unknown", ok_count=0, fail_count=0)
    seen = []
    for reached in (True, False, False, True, False, False, False, False, True, False, True, True):
        note(st, reached, 3, 2)
        seen.append(st.state)
    assert seen == ["ok", "watching", "watching", "ok", "watching", "watching", *["offline"] * 5, "ok"]
    assert st.state_since


class FakeApplier:
    now = 1, "x"

    def running(self):
        return self.now


@pytest.fixture
def watch(cfg, db):
    with db.write() as s:
        a, b = node(s, cfg, "a"), node(s, cfg, "b", enabled=False)
    m = Monitor(db, FakeApplier())
    m.a, m.b = a.id, b.id

    def status(i):
        with db.read() as s:
            return s.get(NodeStatus, i)
    m.status = status
    return m


def test_results_belong_to_the_settings_they_were_measured_with(cfg, db, watch, monkeypatch):
    monkeypatch.setattr(monitor, "reach", lambda *_: ("192.0.2.1", 12))
    monkeypatch.setattr(monitor, "through", lambda *_: ("192.0.2.9", 80))
    watch.check()
    assert "1 个节点都能" in watch.measure()
    st = watch.status(watch.a)
    assert (st.state, st.latency_ms, st.resolved_ip, st.exit_ip, st.exit_ms) == ("ok", 12, "192.0.2.1", "192.0.2.9", 80)
    assert watch.status(watch.b) is None

    def edit(**kw):
        with db.write() as s:
            n = s.get_one(Node, watch.a)
            for k, v in kw.items():
                setattr(n, k, v)
    edit(name="renamed")
    watch.check()
    assert watch.status(watch.a).exit_ip == "192.0.2.9"
    edit(port=444)
    watch.check()
    assert watch.status(watch.a).exit_ip is None and watch.status(watch.a).ok_count == 1

    # Changed or switched off while the check was running: the result is thrown away.
    def slow(*_):
        edit(port=445)
        return "192.0.2.77", 5
    monkeypatch.setattr(monitor, "reach", slow)
    watch.check()
    assert watch.status(watch.a).resolved_ip != "192.0.2.77"
    edit(enabled=False)
    watch.check()
    assert watch.status(watch.a) is None


def test_measuring_needs_a_settled_configuration(db, watch, monkeypatch):
    monkeypatch.setattr(monitor, "through", lambda *_: ("192.0.2.9", 80))
    watch.applier.now = None
    with pytest.raises(ApiError, match="还没有生效"):
        watch.measure()
    watch.applier.now = 1, "x"

    def restart(*_):
        watch.applier.now = 2, "x"
        return "192.0.2.9", 80
    monkeypatch.setattr(monitor, "through", restart)
    with pytest.raises(ApiError, match="丢弃"):
        watch.measure()
    assert watch.status(watch.a) is None


def test_requests_are_queued_once(db, watch, monkeypatch):
    monkeypatch.setattr(monitor, "reach", lambda *_: (None, None))

    def fail(*_):
        raise ConnectionError
    monkeypatch.setattr(monitor, "through", fail)
    monkeypatch.setattr(monitor, "attempt", lambda *_: (None, "超时"))
    first = watch.request("admin")
    assert watch.request("admin") == first and watch.request("admin", watch.a) != first
    for i, words in ((watch.b, "停用"), (99, "不存在")):
        with pytest.raises(ApiError, match=words):
            watch.request("admin", i)
    watch.run_jobs()
    with db.read() as s:
        j = s.get_one(Job, first)
        assert (j.queue, j.state, j.stage) == ("probe", "succeeded", "done")
        assert j.message.endswith("1 个不通：a；打不开测试地址：a")
    st = watch.status(watch.a)
    assert st.state == "watching" and st.exit_ip is None and st.exit_checked_at


def test_opening_the_test_addresses(cfg, db, watch, monkeypatch):
    """The ordinary address, a node's own, that of a pool; and what is not the node's fault (N-04)."""
    with db.write() as s:
        store.put(s, {"health.test_url": "http://t.example.com/204"}, "test")
        c = node(s, cfg, "c dn42", test_url="https://own.example.com/")
        s.flush()
        s.get_one(Node, watch.b).enabled = True
        pool = s.scalars(select(Pool).where(Pool.name == "DN42")).one()
        pool.test_url = "tcp://192.0.2.53:53"
        ports = {n.probe_port: n.name for n in s.scalars(select(Node))}
        ids = {"a": watch.a, "b": watch.b, "c dn42": c.id}
        dn42 = pool.id
    asked, bad = [], set()

    def attempt(port, url):
        asked.append((ports[port], url))
        return (None, "超时") if ports[port] in bad else (30, None)
    monkeypatch.setattr(monitor, "attempt", attempt)

    def last(n):
        with db.read() as s:
            rows = s.scalars(select(NodeTest).order_by(NodeTest.id.desc()).limit(n)).all()
            return sorted((next(k for k, v in ids.items() if v == t.node_id), t.pool_id == dn42, t.ok, t.doubtful) for t in rows)
    assert watch.test() == ""
    assert sorted(asked) == [("a", "http://t.example.com/204"), ("b", "http://t.example.com/204"),
                             ("c dn42", "https://own.example.com/"), ("c dn42", "tcp://192.0.2.53:53")]
    bad.add("a")
    assert watch.test() == "打不开测试地址：a"
    assert last(4) == [("a", False, False, False), ("b", False, True, False), ("c dn42", False, True, False),
                       ("c dn42", True, True, False)]
    bad |= set(ids)
    assert "本机网络" in watch.test()
    assert last(4) == [("a", False, False, True), ("b", False, False, True), ("c dn42", False, False, True),
                       ("c dn42", True, False, False)]
    asked.clear()
    watch.test(watch.a)
    assert asked == [("a", "http://t.example.com/204")] and last(1) == [("a", False, False, False)]
    with db.write() as s:
        assert "测试地址" in str(pytest.raises(ApiError, node, s, cfg, "d", test_url="ftp://x").value)
        n = manage.save_node(s, cfg, NodeIn(name="c dn42", address="node.invalid", port=443, id=str(uuid.uuid4())), c.id)
        assert n.test_url == "https://own.example.com/"  # not mentioned: stays
        fast = s.scalars(select(Pool).where(Pool.name == "DN42")).one()
        assert routing.save_pool(s, PoolIn(name="DN42", keyword="DN42"), dn42).test_url == "tcp://192.0.2.53:53"
        assert routing.save_pool(s, PoolIn(name="DN42", keyword="DN42", test_url=" "), dn42).test_url is None and fast


@pytest.mark.parametrize("right", [True, False])
def test_asking_a_dns_server_through_a_node(right):
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = listener.accept()
        with c:
            c.recv(3)
            c.sendall(b"\x05\x00")
            c.recv(300)
            c.sendall(b"\x05\x00\x00\x01" + bytes(6))
            query = c.recv(600)
            c.sendall(b"\0\x0c" + (query[2:4] if right else bytes([query[2] ^ 1, query[3]])) + b"\x81\x80" + bytes(8))
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    ms, why = monitor.attempt(listener.getsockname()[1], "tcp://192.0.2.53:53")
    t.join(5)
    listener.close()
    assert (ms is not None, why) == (right, None if right else "连接失败")


def test_reach():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        ip, ms = monitor.reach("localhost", s.getsockname()[1], 2)
        assert ip == "127.0.0.1" and ms >= 1
        closed = s.getsockname()[1]
    assert monitor.reach("127.0.0.1", closed, 2) == ("127.0.0.1", None)
    assert monitor.reach("no-such-name.invalid", 80, 2) == (None, None)


@pytest.mark.parametrize("answer, want", [
    (b"HTTP/1.1 200 OK\r\nContent-Length: 13\r\n\r\n203.0.113.7\r\n", "203.0.113.7"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\n<html>", ValueError), (b"HTTP/1.1 502 Bad\r\n\r\n", OSError), (b"", OSError)])
@pytest.mark.parametrize("secure", [False, True])
def test_through_a_proxy(tmp_path, monkeypatch, secure, answer, want):
    """A SOCKS server that plays the web server too."""
    seen = {}
    if secure:
        make_cert(tmp_path)
        context = ssl.create_default_context(cafile=tmp_path / "cert.pem")
        monkeypatch.setattr(ssl, "create_default_context", lambda: context)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = listener.accept()
        with c:
            c.recv(3)
            c.sendall(b"\x05\x00")
            seen["target"] = c.recv(300)
            c.sendall(b"\x05\x00\x00\x01\0\0\0\0\0\0")
            if secure:
                c = server.wrap_socket(c, server_side=True)
            seen["request"] = c.recv(2000)
            c.sendall(answer)
            c.close()
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    url = ("https" if secure else "http") + "://node.example.com/ip?x=1"
    try:
        if isinstance(want, str):
            ip, ms = monitor.through(listener.getsockname()[1], url, 5)
            assert ip == want and ms >= 1
        else:
            with pytest.raises(want):
                monitor.through(listener.getsockname()[1], url, 5)
    finally:
        t.join(5)
        listener.close()
    assert seen["target"][4:] == bytes([16]) + b"node.example.com" + (443 if secure else 80).to_bytes(2)
    assert seen["request"].startswith(b"GET /ip?x=1 HTTP/1.1\r\n") and b"Host: node.example.com\r\n" in seen["request"]


# ---------- through the interface ----------
def test_interface(cfg, db, admin):
    with TestClient(create_app(cfg), client=("127.0.0.1", 5), base_url="http://panel") as c:
        for path in ("/rules", "/pools", "/probe"):
            assert c.post("/api/admin" + path, json={}).status_code == 401
        sign_in(c, admin)
        o = c.get("/api/admin/overview").json()
        assert [r["name"] for r in o["rules"]] == ["DN42 域名", "DN42 网段"] and isinstance(o["local_ips"], list)
        assert [(p["name"], p["is_system"], p["keyword"]) for p in o["pools"]] == [
            ("auto-fast", True, ""), ("DN42", False, "DN42")]
        kinds = {x["key"]: x for x in o["settings"]}
        assert kinds["route.dns_strategy"]["options"] == ["UseIP", "UseIPv4", "UseIPv6"]
        assert kinds["route.hijack_dns"]["kind"] == "switch"
        assert kinds["entry.ix_port"]["kind"] == "number" and kinds["route.exempt_networks"]["kind"] == "list"
        assert kinds["backup.hour"]["value"] == 4 and json.dumps(o)
        assert o["backup"] == {"ready": False, "last_at": None, "problem": None}
        assert [(d["address"], d["skip_fallback"]) for d in o["dns"]][1:] == [
            ("https://1.1.1.1/dns-query", False), ("https://8.8.8.8/dns-query", False)]
        r = c.post("/api/admin/probe", json={})
        assert r.status_code == 409 and r.json()["error"]["message"] == "没有启用的节点"
        r = c.post("/api/admin/rules", json={"name": "x", "outlet_type": "block"})
        assert r.status_code == 422 and r.json()["error"]["field"] == "domains"
        assert c.put("/api/admin/settings", json={"backup.hour": 24}).status_code == 422
    with db.write() as s:
        assert store.get(s, "health.interval") == 60
