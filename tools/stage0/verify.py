"""Stage 0: check the spec's assumptions against a real Xray. Started by run.sh."""
import copy, datetime, ipaddress, json, os, pathlib, re, socket, struct, subprocess, sys, threading, time, uuid

OUT = pathlib.Path(os.environ["OUT"])
XDIR = pathlib.Path(os.environ["XRAY_DIR"])
XRAY = str(XDIR / "xray")
API = "127.0.0.1:10086"
ENV = {**os.environ, "XRAY_LOCATION_ASSET": str(XDIR), "SSL_CERT_FILE": str(OUT / "ca.pem")}
PORT_IN, IX_IN = 13161, 13162
results = []


def check(group, name, ok, detail=""):
    results.append({"group": group, "name": name, "ok": bool(ok), "detail": str(detail)})
    print(f"{'PASS' if ok else 'FAIL'}  [{group}] {name}  -- {detail}", flush=True)


def note(group, name, detail):
    results.append({"group": group, "name": name, "ok": None, "detail": str(detail)})
    print(f"INFO  [{group}] {name}  -- {detail}", flush=True)


# ---------- certificates for the fake DoH servers ----------
def make_cert():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stage0 lab")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(i)) for i in ("1.1.1.1", "8.8.8.8")]), False)
            .sign(key, hashes.SHA256()))
    (OUT / "ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (OUT / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


# ---------- processes ----------
class Proc:
    def __init__(self, name, config):
        self.name, self.path, self.log = name, OUT / f"{name}.json", OUT / f"{name}.log"
        self.path.write_text(json.dumps(config, indent=1, ensure_ascii=False))
        self.start()

    def start(self):
        self.p = subprocess.Popen([XRAY, "run", "-c", str(self.path)], stdout=open(self.log, "a"),
                                  stderr=subprocess.STDOUT, env=ENV)

    def stop(self):
        self.p.kill(); self.p.wait()

    @property
    def alive(self): return self.p.poll() is None
    def text(self): return self.log.read_text(errors="replace")


def wait_port(port, host="127.0.0.1", timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection((host, port), 1).close(); return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"port {port} never opened")


def api(cmd, *args, ok=True):
    r = subprocess.run([XRAY, "api", cmd, f"--server={API}", *args], capture_output=True, text=True, timeout=20)
    if ok and r.returncode:
        raise RuntimeError(f"api {cmd}: {r.stdout}{r.stderr}")
    return r


# ---------- identities ----------
class User:
    n = 0
    def __init__(self, tag, email, uid=None):
        self.tag, self.email, self.id = tag, email, uid or str(uuid.uuid4())
        self.socks = 20000 + User.n; self.udp = 25000 + 10 * User.n; User.n += 1
    def client(self): return {"id": self.id, "email": self.email}


NODE_ID = {n: str(uuid.uuid4()) for n in (1, 2, 3)}
U = {
    "a": User("ix", "u1.l2.g1@ixr.local"), "b": User("ix", "u2.l3.g2@ixr.local"),
    "dyn2": User("ix", "u20.l2.g200@ixr.local"), "dyn20": User("ix", "u21.l20.g201@ixr.local"),
    "dyn3": User("ix", "u22.l3.g202@ixr.local"), "dyn99": User("ix", "u23.l99.g203@ixr.local"),
    "tricky": User("ix", "u2.l20.g3@ixr.local"),
    "p": User("port-000001", "u1.p1.g4@ixr.local"), "pdyn": User("port-000001", "u30.p1.g300@ixr.local"),
}
U["swap"] = User("ix", U["dyn3"].email)
CHURN = [User("ix", f"u{100+i}.l2.g{1000+i}@ixr.local") for i in range(5)] + \
        [User("port-000001", f"u{100+i}.p1.g{2000+i}@ixr.local") for i in range(5)]


def adu(*users):
    by = {}
    for u in users: by.setdefault(u.tag, []).append(u.client())
    port = {"ix": IX_IN, "port-000001": PORT_IN}
    f = OUT / f"adu-{threading.get_ident()}.json"
    f.write_text(json.dumps({"inbounds": [{"tag": t, "listen": "0.0.0.0", "port": port[t], "protocol": "vmess",
                                           "settings": {"clients": c}} for t, c in by.items()]}))
    return api("adu", str(f))


def rmu(*users):
    for t in {u.tag for u in users}:
        api("rmu", f"-tag={t}", *[u.email for u in users if u.tag == t])


def inbound_users(tag):
    return json.loads(api("inbounduser", f"-tag={tag}").stdout or "{}").get("users") or []


def emails(tag): return sorted(x["email"] for x in inbound_users(tag))


def stats():
    out = json.loads(api("statsquery").stdout or "{}").get("stat") or []
    return {s["name"]: int(s.get("value", 0)) for s in out}


# ---------- client side ----------
class Conn:
    def __init__(self, user, host, port=8080, timeout=5):
        s = self.s = socket.create_connection(("127.0.0.1", user.socks), 5)
        s.settimeout(timeout)
        s.sendall(b"\x05\x01\x00"); assert s.recv(2) == b"\x05\x00"
        try:
            a = ipaddress.ip_address(host)
            addr = (b"\x01" if a.version == 4 else b"\x04") + a.packed
        except ValueError:
            addr = b"\x03" + bytes([len(host)]) + host.encode()
        s.sendall(b"\x05\x01\x00" + addr + struct.pack(">H", port)); s.recv(64)

    def ask(self, data=b"hi"):
        self.s.sendall(data)
        got = self.s.recv(65536)
        if not got: raise ConnectionError("closed")
        return got

    def close(self): self.s.close()


def go(user, host, port=8080, timeout=4):
    """Which way does a new connection go? node1 / node2 / node3 / direct@ip / closed / timeout"""
    c = None
    try:
        c = Conn(user, host, port, timeout)
        return c.ask().split(b"|")[0].decode()
    except TimeoutError: return "timeout"
    except (ConnectionError, OSError): return "closed"
    finally:
        if c: c.close()


def blocked(r): return r in ("closed", "timeout")


def ask_dns(user, name):
    """UDP DNS query sent by the user to a public resolver, through the relay."""
    from dnslib import DNSRecord
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(5)
    try:
        s.sendto(DNSRecord.question(name).pack(), ("127.0.0.1", user.udp))
        return [str(r.rdata) for r in DNSRecord.parse(s.recv(4096)).rr]
    except (TimeoutError, OSError): return "no answer"
    finally: s.close()


UDP_TARGETS = {1: "loop.test", 2: "lan.test", 3: "pub.test", 4: "dn42ip.test"}


def go_udp(user, slot):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)
    try:
        s.sendto(b"hi", ("127.0.0.1", user.udp + slot)); return s.recv(4096).split(b"|")[0].decode()
    except (TimeoutError, OSError): return "timeout"
    finally: s.close()


def net_events(since, **match):
    out = []
    for line in (OUT / "net.log").read_text().splitlines():
        e = json.loads(line)
        if e["t"] >= since and all(e.get(k) == v for k, v in match.items()): out.append(e)
    return out


# ---------- configs ----------
def client_config():
    ins, outs, rules = [], [], []
    for i, u in enumerate([*U.values(), *CHURN]):
        t = [f"s{i}"]
        ins.append({"tag": f"s{i}", "listen": "127.0.0.1", "port": u.socks, "protocol": "socks", "settings": {"udp": True}})
        for slot, (h, p) in {0: ("11.22.0.99", 53), **{k: (v, 8080) for k, v in UDP_TARGETS.items()}}.items():
            ins.append({"tag": f"d{i}-{slot}", "listen": "127.0.0.1", "port": u.udp + slot, "protocol": "dokodemo-door",
                        "settings": {"address": h, "port": p, "network": "udp"}})
            t.append(f"d{i}-{slot}")
        outs.append({"tag": f"o{i}", "protocol": "vmess", "settings": {
            "address": "127.0.0.1", "port": IX_IN if u.tag == "ix" else PORT_IN, "id": u.id, "security": "auto"}})
        rules.append({"inboundTag": t, "outboundTag": f"o{i}"})
    return {"log": {"loglevel": "warning"}, "inbounds": ins, "outbounds": outs, "routing": {"rules": rules}}


def landing_config(n):
    to = lambda p: {"redirect": f"127.0.0.1:{p + n}", "finalRules": [{"action": "allow"}]}
    return {"log": {"loglevel": "warning", "access": str(OUT / f"landing{n}.access.log")},
            "inbounds": [{"tag": "in", "listen": "127.0.0.1", "port": 9000 + n, "protocol": "vmess",
                          "settings": {"clients": [{"id": NODE_ID[n], "email": f"relay{n}"}]}}],
            "outbounds": [{"tag": "echo", "protocol": "freedom", "settings": to(9100)},
                          {"tag": "dns", "protocol": "freedom", "settings": to(5300)},
                          {"tag": "doh", "protocol": "freedom", "settings": to(4430)}],
            "routing": {"rules": [{"port": "53", "outboundTag": "dns"}, {"port": "443", "outboundTag": "doh"}]}}


EXCEPTIONS = [ipaddress.ip_network(x) for x in ("172.20.0.0/14", "fd00::/8")]
RESERVED = ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
            "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/3",
            "::/127", "fc00::/7", "fe80::/10", "ff00::/8"]


def private_minus_exceptions():
    out = []
    for r in map(ipaddress.ip_network, RESERVED):
        parts = [r]
        for e in EXCEPTIONS:
            if e.version == r.version and e.subnet_of(r):
                parts = [q for p in parts for q in (p.address_exclude(e) if e.subnet_of(p) else [p])]
        out += parts
    return [str(x) for x in sorted(out, key=lambda n: (n.version, int(n.network_address)))]


PRIVATE = private_minus_exceptions()
LOCAL_RULES = [{"action": "block", "ip": PRIVATE, "delay": "0"}, {"action": "allow"}]


def relay_config(dns_out=None, final_rules=LOCAL_RULES, fallback="block", tail=True, first="block", interval="3s",
                 ix_users=("a", "b")):
    dns_out = dns_out or {"dns-000001": "node-000003", "dns-000002": "node-000002", "dns-000003": "node-000001"}
    local = {"tag": "local-11.22.0.1", "protocol": "freedom", "sendThrough": "11.22.0.1", "settings": {}}
    if final_rules is not None: local["settings"]["finalRules"] = final_rules
    outs = [{"tag": "block", "protocol": "blackhole"}] + [
        {"tag": f"node-{n:06d}", "protocol": "vmess", "settings": {
            "address": "node2.test" if n == 2 else "127.0.0.1", "port": 9000 + n, "id": NODE_ID[n], "security": "auto"}}
        for n in (1, 2, 3)] + [local, {"tag": "dns-out", "protocol": "dns"}]
    outs.sort(key=lambda o: o["tag"] != first)
    P, IX = ["port-000001"], ["ix"]
    rules = [
        *[{"ruleTag": f"sys-dns-{t}", "inboundTag": [t], "outboundTag": o} for t, o in dns_out.items()],
        {"ruleTag": "dns-hijack", "inboundTag": P, "port": "53", "outboundTag": "dns-out"},
        {"ruleTag": "no-private", "inboundTag": P + IX, "ip": PRIVATE, "outboundTag": "block"},
        *[{"ruleTag": f"line-{l}", "inboundTag": IX, "user": [rf"regexp:^u\d+\.l{l}\.g\d+@"], "outboundTag": f"node-{n:06d}"}
          for l, n in ((2, 2), (3, 3), (20, 1))],
        {"ruleTag": "ix-rest", "inboundTag": IX, "outboundTag": "block"},
        {"ruleTag": "g-dn42-domain", "inboundTag": P, "domain": ["domain:dn42"], "balancerTag": "pool-000002"},
        {"ruleTag": "g-dn42-ip", "inboundTag": P, "ip": [str(x) for x in EXCEPTIONS], "balancerTag": "pool-000002"},
        {"ruleTag": "r-local", "inboundTag": P, "domain": ["domain:test", "domain:localhost"], "outboundTag": "local-11.22.0.1"},
        {"ruleTag": "r-local-ip", "inboundTag": P, "ip": ["11.22.33.0/24"], "outboundTag": "local-11.22.0.1"},
    ]
    if tail:
        rules += [{"ruleTag": "p-default", "inboundTag": P, "balancerTag": "pool-000001"},
                  {"ruleTag": "rest", "network": "tcp,udp", "outboundTag": "block"}]
    sniff = {"enabled": True, "destOverride": ["http", "tls", "quic"], "routeOnly": True}
    inb = lambda tag, port, us: {"tag": tag, "listen": "0.0.0.0", "port": port, "protocol": "vmess",
                                 "settings": {"clients": [U[k].client() for k in us]}, "sniffing": sniff}
    return {
        "log": {"loglevel": "info", "access": "none"},
        "api": {"tag": "api", "listen": API, "services": ["HandlerService", "StatsService", "RoutingService", "ObservatoryService"]},
        "stats": {}, "policy": {"levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True}},
                                "system": {"statsInboundUplink": True, "statsInboundDownlink": True,
                                           "statsOutboundUplink": True, "statsOutboundDownlink": True}},
        "dns": {"queryStrategy": "UseIPv4", "servers": [
            {"tag": "dns-000001", "address": "tcp://172.20.0.53:53", "domains": ["domain:dn42"], "skipFallback": True},
            {"tag": "dns-000002", "address": "https://1.1.1.1/dns-query", "domains": ["domain:two.example"]},
            {"tag": "dns-000003", "address": "https://8.8.8.8/dns-query"}]},
        "inbounds": [inb("port-000001", PORT_IN, ["p"]), inb("ix", IX_IN, ix_users)],
        "outbounds": outs,
        "routing": {"domainStrategy": "IPIfNonMatch", "rules": rules, "balancers": [
            {"tag": "pool-000001", "selector": ["node-000001", "node-000002", "node-000003"],
             "strategy": {"type": "leastPing"}, "fallbackTag": fallback},
            {"tag": "pool-000002", "selector": ["node-000003"], "strategy": {"type": "leastPing"}, "fallbackTag": fallback}]},
        "observatory": {"subjectSelector": ["node-"], "probeUrl": "http://probe.test/generate_204",
                        "probeInterval": interval, "enableConcurrency": True},
    }


def relay(warm=True, **kw):
    r = Proc("relay", relay_config(**kw)); wait_port(PORT_IN); wait_port(IX_IN); wait_port(10086)
    if warm:
        end = time.time() + 15
        while go(U["p"], "11.22.9.9") not in ("node1", "node2", "node3"):
            assert time.time() < end, "pool never came up"; time.sleep(0.2)
    return r


# ---------- the checks ----------
def t1_regex():
    G = "1 正则线路规则"
    r = relay(); pid = r.p.pid
    check(G, "启动时已有的用户按标记走对线路", (go(U["a"], "11.22.9.9"), go(U["b"], "11.22.9.9")) == ("node2", "node3"),
          "l2→%s l3→%s" % (go(U["a"], "11.22.9.9"), go(U["b"], "11.22.9.9")))
    check(G, "未添加的用户连不上", blocked(go(U["dyn2"], "11.22.9.9")), go(U["dyn2"], "11.22.9.9"))
    adu(U["dyn2"], U["dyn20"], U["dyn3"], U["dyn99"], U["tricky"], U["pdyn"])
    want = {"dyn2": "node2", "dyn20": "node1", "dyn3": "node3", "tricky": "node1"}
    got = {k: go(U[k], "11.22.9.9") for k in want}
    check(G, "动态新增的用户立即按正则走对线路（l2 与 l20 不混）", got == want, got)
    check(G, "没有对应线路的标记被阻断", blocked(go(U["dyn99"], "11.22.9.9")), go(U["dyn99"], "11.22.9.9"))
    x = go(U["pdyn"], "11.22.9.9"); check(G, "动态新增的端口用户可用", x.startswith("node"), x)
    rmu(U["dyn3"]); a = go(U["dyn3"], "11.22.9.9"); adu(U["swap"]); b, c = go(U["swap"], "11.22.9.9"), go(U["dyn3"], "11.22.9.9")
    check(G, "同一标记换 UUID：旧的失效，新的生效", blocked(a) and b == "node3" and blocked(c), f"删后 {a}，新 {b}，旧 {c}")
    check(G, "Xray 进程号不变", r.alive and r.p.pid == pid, pid)
    before = emails("ix")
    d = api("adu", str(OUT / f"adu-{threading.get_ident()}.json"), ok=False)
    after = emails("ix")
    note(G, "重复添加同一标记的后果", f"返回码 {d.returncode}，该标记的条目数 {before.count(U['swap'].email)}→{after.count(U['swap'].email)}")
    fake = User.__new__(User); fake.__dict__ = {**U["swap"].__dict__, "id": U["dyn3"].id}
    d = adu(fake); o, nw = go(U["swap"], "11.22.9.9"), go(U["dyn3"], "11.22.9.9")
    note(G, "不先删除、直接用同一标记添加新 UUID", f"返回码 {d.returncode}；原 UUID {o}，新 UUID {nw}；输出 {(d.stdout + d.stderr).strip()[-120:]}")
    rmu(U["swap"]); left = emails("ix").count(U["swap"].email); y = go(U["swap"], "11.22.9.9")
    note(G, "重复添加后只删一次", f"剩余条目 {left}，连接结果 {y}")
    e = api("rmu", "-tag=ix", "u999.l1.g999@ixr.local", ok=False)
    note(G, "删除不存在的标记", f"返回码 {e.returncode}: {(e.stdout + e.stderr).strip()[:160]}")
    note(G, "inbounduser 返回内容示例的字段", sorted(inbound_users("ix")[0]))
    r.stop()
    r = relay(ix_users=()); adu(U["dyn2"]); z = go(U["dyn2"], "11.22.9.9")
    check(G, "入口初始没有任何用户时也能动态添加", z == "node2", z); r.stop()


def t2_no_disturb():
    G = "2 增删不影响他人"
    r = relay(); pid = r.p.pid
    stop = threading.Event(); stat = {}
    def hold(key, user, size, pause):
        n = bad = 0; gap = 0.0; err = ""
        try:
            c = Conn(user, "11.22.9.9", timeout=10); payload = os.urandom(size)
            while not stop.is_set():
                t = time.time(); c.s.sendall(payload); need = size; got = b""
                while len(got) < need: 
                    d = c.s.recv(65536)
                    if not d: raise ConnectionError("closed")
                    got += d
                if payload[-8:] not in got: bad += 1
                gap = max(gap, time.time() - t); n += 1; time.sleep(pause)
            c.close()
        except Exception as e: err = repr(e)
        stat[key] = dict(n=n, bad=bad, gap=round(gap, 3), err=err)
    ts = [threading.Thread(target=hold, args=a) for a in
          (("线路用户", U["a"], 1000, .02), ("端口用户", U["p"], 1000, .02), ("线路用户大流量", U["b"], 8000, 0))]
    [t.start() for t in ts]; time.sleep(1)
    rounds = 60; t0 = time.time()
    for _ in range(rounds): adu(*CHURN); rmu(*CHURN)
    took = time.time() - t0; stop.set(); [t.join() for t in ts]
    ok = all(not s["err"] and not s["bad"] and s["n"] > 50 for s in stat.values())
    check(G, f"{rounds} 轮、每轮增删 {len(CHURN)} 个用户，他人的长连接不断", ok, stat)
    check(G, "Xray 进程号不变", r.alive and r.p.pid == pid, pid)
    check(G, "增删后用户列表回到原样", emails("ix") == sorted([U["a"].email, U["b"].email]), len(emails("ix")))
    note(G, "每轮耗时（adu + 2 次 rmu 命令）", f"{took / rounds * 1000:.0f} ms"); r.stop()


def t3_removed():
    G = "3 移除用户后的旧连接"
    r = relay(); u = U["b"]; key = f"user>>>{u.email}>>>traffic>>>uplink"
    c = Conn(u, "11.22.9.9"); c.ask(b"x" * 1000); time.sleep(.3); s0 = stats().get(key)
    rmu(u); new = go(u, "11.22.9.9"); n = 0; err = ""
    t0 = time.time()
    try:
        while time.time() - t0 < 30: c.ask(b"x" * 1000); n += 1; time.sleep(.1)
    except Exception as e: err = repr(e)
    s1 = stats().get(key)
    check(G, "移除后新连接被拒绝", blocked(new), new)
    note(G, "已建立的连接在移除后 30 秒内", f"成功往返 {n} 次，错误 {err or '无'}")
    note(G, "移除后流量是否仍计入原标记", f"上行 {s0} → {s1}")
    adu(u); again = go(u, "11.22.9.9"); s2 = stats().get(key)
    check(G, "重新添加后可用，计数器延续不清零", again == "node3" and s2 >= (s1 or 0), f"{again}，{s1} → {s2}")
    c.close(); r.stop()


def t4_dns():
    G = "4 DNS 出口"
    for label, m in (("设置一", None), ("设置二（出口对调）", {"dns-000001": "node-000001", "dns-000002": "node-000003", "dns-000003": "node-000002"})):
        r = relay(dns_out=m); m = m or {"dns-000001": "node-000003", "dns-000002": "node-000002", "dns-000003": "node-000001"}
        logs = {n: OUT / f"landing{n}.access.log" for n in (1, 2, 3)}
        seek = {n: f.stat().st_size for n, f in logs.items()}
        ans = [ask_dns(U["p"], q) for q in ("svc.dn42", "a.two.example", "other.example", "nothing.example")]
        time.sleep(.5); got = {}
        # The landing nodes' own access logs say which DNS server address was reached through which node.
        for srv, ip in (("dns-000001", "172.20.0.53:53"), ("dns-000002", "1.1.1.1:443"), ("dns-000003", "8.8.8.8:443")):
            got[srv] = [f"node-{n:06d}" for n, f in logs.items() if f"accepted tcp:{ip} " in f.read_text()[seek[n]:]]
        check(G, f"{label}：每个 DNS 服务器只走指定出口", got == {k: [v] for k, v in m.items()}, got)
        check(G, f"{label}：答案正确", ans[:3] == [["172.20.5.5"], ["11.22.2.2"], ["11.22.3.3"]], ans); r.stop()
    r = relay(); a = ask_dns(U["p"], "svc.dn42"); check(G, "用户的 53 端口查询被接管并得到答案", a == ["172.20.5.5"], a)
    r.stop()
    r = relay(dns_out={"dns-000001": "node-000003"}); t = time.time(); a = ask_dns(U["p"], "third.example")
    ev = net_events(t, kind="dns", name="third.example")
    check(G, "没有为 DNS 服务器写规则时，查询被末尾规则阻断而不泄漏", not ev, f"到达任何 DNS 的次数 {len(ev)}，结果 {a}"); r.stop()


def t5_final():
    G = "5 直出二次防护"
    bad = ["loop.test", "localhost", "lan.test", "ten.test", "meta.test", "cgnat.test", "loop6.test", "ula.test"]
    r = relay(); t0 = time.time(); got = {h: go(U["p"], h) for h in bad}; took = time.time() - t0
    check(G, "解析到回环/私网的域名全部被拦", all(map(blocked, got.values())), got)
    note(G, "delay=0 时拦截的平均耗时", f"{took / len(bad) * 1000:.0f} ms")
    hit = [a for a in ("[::1]", "[fc00::1]") if f"finalrule: tcp:{a}:8080" in r.text()]
    check(G, "IPv6 回环和私网：日志显示由 finalRules 拦下", len(hit) == 2, hit)
    g = go(U["p"], "pub.test"); check(G, "解析到公网的域名正常直出", g.startswith("direct@"), g)
    g = go(U["p"], "dn42ip.test"); check(G, "解析到例外网段的域名放行", g.startswith("direct@172.20"), g)
    reb = [go(U["p"], "rebind.test") for _ in range(4)]
    check(G, "先公网后回环的域名（DNS 重绑定）拿不到数据", not any("127." in x for x in reb), reb)
    lit = {h: go(U["p"], h) for h in ("127.0.0.1", "192.168.1.1", "10.1.2.3", "169.254.169.254", "::1", "::ffff:127.0.0.1")}
    check(G, "端口入口直接访问私网 IP 被路由规则拦", all(map(blocked, lit.values())), lit)
    lix = {h: go(U["a"], h) for h in ("127.0.0.1", "192.168.1.1", "::1")}
    check(G, "IX 入口直接访问私网 IP 被拦", all(map(blocked, lix.values())), lix)
    g = go(U["p"], "172.20.5.5"); check(G, "例外网段的 IP 走 DN42 池", g == "node3", g)
    udp = {UDP_TARGETS[i]: go_udp(U["p"], i) for i in UDP_TARGETS}
    check(G, "UDP 同样：私网被拦，公网和例外网段放行", (udp["loop.test"], udp["lan.test"]) == ("timeout", "timeout")
          and udp["pub.test"].startswith("direct") and udp["dn42ip.test"].startswith("direct"), udp)
    r.stop()
    r = relay(final_rules=[{"action": "allow"}]); got = {h: go(U["p"], h) for h in bad if "6" not in h and h != "ula.test"}
    got["loop.test/udp"] = go_udp(U["p"], 1) + "@"
    check(G, "对照：规则改成全部放行后能访问到，证明拦截来自 finalRules", all(v.startswith("direct@") for v in got.values()), got); r.stop()
    r = relay(final_rules=None); got = {h: go(U["p"], h) for h in ("loop.test", "lan.test", "dn42ip.test", "pub.test")}
    note(G, "不写 finalRules 时 26.11.9 的默认行为", got); r.stop()
    r = relay(final_rules=[{"action": "block", "ip": PRIVATE}, {"action": "allow"}])
    t0 = time.time(); g = go(U["p"], "loop.test", timeout=100)
    note(G, "不写 delay 时，被拦连接占用多久才关闭", f"{time.time() - t0:.0f} 秒，{g}"); r.stop()


def t6_all_down(land):
    G = "6 全挂阻断"
    r = relay(warm=False); t0 = time.time(); first = go(U["p"], "11.22.9.9"); 
    while not go(U["p"], "11.22.9.9").startswith("node"): time.sleep(.05)
    note(G, "刚启动时第一次连接", f"{first}；{time.time() - t0:.2f} 秒后池可用（本机假节点，真实环境会更久）")
    land[1].stop(); land[2].stop(); time.sleep(12); g = [go(U["p"], "11.22.9.9") for _ in range(3)]
    check(G, "部分节点离线后切到存活节点", set(g) == {"node3"}, g)
    land[3].stop(); time.sleep(12); mark = len(r.text())
    g = [go(U["p"], h) for h in ("11.22.9.9", "free.example", "x.dn42", "172.20.5.5")]
    fb = len(re.findall(r"fallback to \[ ?block ?\]", r.text()[mark:]))
    check(G, "全部离线时流量被阻断，没有直连", all(map(blocked, g)) and fb > 0, f"{g}，日志中走回退 {fb} 次")
    x = go(U["a"], "11.22.9.9"); check(G, "线路节点离线时也不会直连", blocked(x), x)
    [p.start() for p in land.values()]; t0 = time.time()
    while not go(U["p"], "11.22.9.9").startswith("node") and time.time() - t0 < 40: time.sleep(.2)
    check(G, "节点恢复后自动恢复，无需重启", time.time() - t0 < 40, f"{time.time() - t0:.1f} 秒（探测间隔 3 秒）")
    r.stop(); [p.stop() for p in land.values()]
    r = relay(warm=False, fallback="local-11.22.0.1"); time.sleep(8); g = go(U["p"], "11.22.9.9")
    check(G, "对照：回退改成直出时确实会直连，证明由回退出口决定", g.startswith("direct@"), g); r.stop()
    [p.start() for p in land.values()]; [wait_port(9000 + n) for n in land]


def t7_unmatched():
    G = "7 其他假设"
    r = relay(warm=False, tail=False); time.sleep(2); g = go(U["p"], "11.22.9.9"); r.stop()
    check(G, "没命中任何规则的流量进第一个出站（block）", blocked(g), g)
    r = relay(warm=False, tail=False, first="node-000001"); time.sleep(2); g = go(U["p"], "11.22.9.9"); r.stop()
    check(G, "对照：第一个出站是节点时会悄悄走它", g == "node1", g)
    t = time.time(); r = relay(); go(U["a"], "11.22.9.9")
    os_q = net_events(t, kind="dns", name="node2.test", via="os")
    all_q = net_events(t, kind="dns", name="node2.test")
    check(G, "节点地址是域名时由操作系统 DNS 解析，不经过 Xray 的 DNS 规则", os_q and len(os_q) == len(all_q),
          f"系统解析 {len(os_q)} 次，其他途径 {len(all_q) - len(os_q)} 次")
    rss = int(re.search(r"VmRSS:\s+(\d+)", pathlib.Path(f"/proc/{r.p.pid}/status").read_text())[1]) // 1024
    r.stop(); note(G, "测试中的 Xray 常驻内存（不含 geo 规则）", f"{rss} MB")
    c = relay_config(); c["routing"]["rules"][3:3] = [
        {"inboundTag": ["port-000001"], "domain": ["geosite:geolocation-!cn", "geosite:cn"], "outboundTag": "node-000001"},
        {"inboundTag": ["port-000001"], "ip": ["geoip:cn", "geoip:google"], "outboundTag": "node-000001"}]
    for name, cfg in (("不含 geo", relay_config()), ("含较大的 geo 规则", c)):
        f = OUT / "test.json"; f.write_text(json.dumps(cfg))
        q = subprocess.run(["/usr/bin/time", "-f", "%M %e", XRAY, "run", "-test", "-c", str(f)], capture_output=True, text=True, env=ENV)
        kb, sec = q.stderr.strip().splitlines()[-1].split()
        check(G, f"配置校验通过（{name}）", q.returncode == 0, f"峰值内存 {int(kb) // 1024} MB，{sec} 秒")
    p = subprocess.Popen([XRAY, "run", "-c", str(f)], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, env=ENV)
    wait_port(10086); time.sleep(2)
    rss = int(re.search(r"VmRSS:\s+(\d+)", pathlib.Path(f"/proc/{p.pid}/status").read_text())[1]) // 1024
    p.kill(); p.wait(); note(G, "含较大 geo 规则时运行中的常驻内存", f"{rss} MB")
    for key, v in (("domain", "geosite:no-such-list"), ("ip", "geoip:us")):
        b = relay_config(); b["routing"]["rules"].insert(0, {"inboundTag": ["port-000001"], key: [v], "outboundTag": "block"})
        f.write_text(json.dumps(b)); q = subprocess.run([XRAY, "run", "-test", "-c", str(f)], capture_output=True, text=True, env=ENV)
        check(G, f"随包数据里没有的分类 {v} 会被校验拦下", q.returncode != 0, (q.stdout + q.stderr).strip().splitlines()[-1][-110:])
    warn = sorted({re.sub(r"^\S+ \S+ ", "", l) for l in (OUT / "relay.log").read_text().splitlines() if "deprecated" in l.lower()})
    note(G, "弃用警告", warn or "无")


def main():
    make_cert()
    net = subprocess.Popen([sys.executable, str(pathlib.Path(__file__).with_name("fakenet.py")),
                            str(OUT / "net.log"), str(OUT / "ca.pem"), str(OUT / "key.pem")],
                           stdout=open(OUT / "fakenet.log", "w"), stderr=subprocess.STDOUT)
    wait_port(4433); wait_port(8080)
    land = {n: Proc(f"landing{n}", landing_config(n)) for n in (1, 2, 3)}
    [wait_port(9000 + n) for n in land]
    Proc("client", client_config()); wait_port(20000)
    only = os.environ.get("ONLY", "1234567")
    for k, f in (("1", t1_regex), ("2", t2_no_disturb), ("3", t3_removed), ("4", t4_dns), ("5", t5_final),
                 ("6", lambda: t6_all_down(land)), ("7", t7_unmatched)):
        if k in only:
            try: f()
            except Exception as e:
                import traceback; traceback.print_exc(); check(k, "测试脚本异常", False, repr(e))
                subprocess.run(["pkill", "-f", str(OUT / "relay.json")])
    (OUT / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    bad = [r for r in results if r["ok"] is False]
    print(f"\n{sum(r['ok'] is True for r in results)} passed, {len(bad)} failed"); sys.exit(bool(bad))

main()
