"""Checks an installed panel through its public face: signing in, nodes, users, subscription, real connections.

Usage: installed_check.py <administrator's password>. Runs on the test machine only, never on a server.
"""
import base64
import json
import pathlib
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tests"))
from lab import Client, Landing, ask, free_port

PORT = 13198
cookie = csrf = ""


def http(method, path, body=None, headers=None):
    c = HTTPConnection("127.0.0.1", PORT, timeout=40)
    c.request(method, path, body, {"Cookie": cookie, "X-CSRF-Token": csrf, **(headers or {})})
    r = c.getresponse()
    return r, r.read().decode()


def api(method, path, body=None, wait=True):
    r, text = http(method, "/api/admin" + path + ("" if method == "GET" else "?apply=now"), None if body is None else json.dumps(body), {"Content-Type": "application/json"})
    assert r.status in (200, 202), (method, path, r.status, text)
    answer = json.loads(text)
    if r.status == 202 and wait:
        while (job := api("GET", f"/jobs/{answer['job']}"))["state"] in ("queued", "running"):
            time.sleep(0.1)
        assert job["stage"] == "done", job
    return answer


def main_pid(unit):
    return subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", unit], capture_output=True, text=True).stdout.strip()


def links(user):
    url = api("GET", f"/users/{user}")["subscriptions"]["v2ray"]
    _, text = http("GET", url.removeprefix("https://panel.example.com"))
    return base64.b64decode(text).decode().split("\n")


password = sys.argv[1]
assert http("GET", "/")[0].status == http("GET", "/admin")[0].status == 200 and http("GET", "/api/admin/me")[0].status == 401
r, text = http("POST", "/api/auth/admin/login", json.dumps({"username": "admin", "password": password}), {"Content-Type": "application/json"})
assert r.status == 200, text
cookie = r.headers["Set-Cookie"].split(";")[0]
csrf = api("GET", "/me")["csrf"]

d = pathlib.Path(tempfile.mkdtemp())
land = Landing(d)
clients = []
try:
    api("PUT", "/settings", {"entry.ix_port": free_port(), "entry.ixr_address": "127.0.0.1"})
    nodes = {n: api("POST", "/nodes", {"name": f"n{n}", **x})["id"] for n, x in land.nodes.items()}
    for i in nodes.values():
        assert api("PUT", f"/nodes/{i}/line", {"enabled": True})["applied"] == "restart"
    line = {x["name"]: x["line_id"] for x in api("GET", "/overview")["nodes"]}
    port = api("POST", "/ports", {"port": free_port(), "alias": "main", "outlet_type": "node", "outlet_id": nodes[3]})["id"]
    pid = main_pid("ixr-xray.service")
    alice = api("POST", "/users", {"username": "alice", "password": password + "x", "port_ids": [port], "line_ids": list(line.values())})["id"]
    c = Client(d, links(alice))
    clients.append(c)
    got = {name: c.go(name) for name in c.socks}
    print("connections:", got)
    assert list(got.values()) == ["node3", "node1", "node2", "node3"]
    assert c.go_all(("alice | IX | n1", "127.0.0.1"), ("alice | IXR | main", "192.168.1.1")) == ["blocked", "blocked"]
    with c.open("alice | IX | n1") as s:
        assert ask(s) == "node1"
        bob = api("POST", "/users", {"username": "bob", "line_ids": [line["n2"]]})["id"]
        b = Client(d, links(bob))
        clients.append(b)
        assert b.go("bob | IX | n2") == "node2"
        api("DELETE", f"/users/{bob}")
        assert b.go("bob | IX | n2") == "blocked" and ask(s) == "node1"
    assert main_pid("ixr-xray.service") == pid
    r, text = http("POST", "/api/auth/login", json.dumps({"username": "alice", "password": password + "x"}), {"Content-Type": "application/json"})
    assert r.status == 200, text
    r, text = http("GET", "/api/portal/me", headers={"Cookie": r.headers["Set-Cookie"].split(";")[0]})
    assert len(json.loads(text)["nodes"]) == 4 and len(json.loads(text)["tutorials"]) == 2
    print("users changed, Xray kept its process number", pid)

    # Kill the real panel in the middle of applying; systemd starts it again and everything has to agree afterwards.
    late = {"port": free_port(), "alias": "late", "outlet_type": "node", "outlet_id": nodes[1]}
    job = api("POST", "/ports", late, wait=False)["job"]
    subprocess.run(["systemctl", "kill", "-s", "KILL", "ixr-panel.service"], check=True)
    end = time.time() + 40
    while True:
        try:
            state = api("GET", "/overview")
            if state["waiting"] == 0 and state["job"] is None and not pathlib.Path("/var/lib/ixr/apply.pending").exists():
                break
        except OSError:
            pass
        assert time.time() < end, "the panel did not recover"
        time.sleep(0.2)
    print("killed while applying: job", api("GET", f"/jobs/{job}")["state"])
    assert state["problem"] is None and [p["alias"] for p in state["ports"] if p["id"] != port] == ["late"]
    api("PUT", f"/users/{alice}", {"username": "alice", "port_ids": [port, next(p["id"] for p in state["ports"] if p["id"] != port)]})
    c = Client(d, links(alice))
    clients.append(c)
    assert c.go("alice | IXR | late") == "node1" and c.go("alice | IXR | main") == "node3"
finally:
    for x in clients:
        x.close()
    land.close()
