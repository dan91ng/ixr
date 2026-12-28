"""The parts of the restore test in install_test.sh that go through the panel. Test machine only.

Usage: restore_check.py make|after|add <administrator's password> <backup password>
  make   sets the backup password, makes a backup (its path is the last line), then adds a user and checks that he gets through
  after  he does not get through any more, alice does
  add    adds the user again
"""
import base64
import json
import pathlib
import sys
import tempfile
import time
from http.client import HTTPConnection

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tests"))
from lab import Client, Landing

what, password, word = sys.argv[1:]
KEPT = pathlib.Path("/run/ixr-restore-check.json")  # links and nodes, between two calls
cookie = csrf = ""


def http(method, path, body=None):
    c = HTTPConnection("127.0.0.1", 13198, timeout=40)
    c.request(method, path, None if body is None else json.dumps(body),
              {"Cookie": cookie, "X-CSRF-Token": csrf, "Content-Type": "application/json"})
    r = c.getresponse()
    return r, r.read().decode()


def api(method, path, body=None):
    r, text = http(method, "/api/admin" + path + ("" if method == "GET" else "?apply=now"), body)
    assert r.status in (200, 202), (method, path, r.status, text)
    answer = json.loads(text)
    if r.status == 202:
        while (job := api("GET", f"/jobs/{answer['job']}"))["state"] in ("queued", "running"):
            time.sleep(0.1)
        assert job["stage"] == "done", job
    return answer


def links(user):
    url = api("GET", f"/users/{user}")["subscriptions"]["v2ray"]
    return base64.b64decode(http("GET", url.removeprefix("https://panel.example.com"))[1]).decode().split("\n")


r, text = http("POST", "/api/auth/admin/login", {"username": "admin", "password": password})
assert r.status == 200, text
cookie = r.headers["Set-Cookie"].split(";")[0]
csrf = api("GET", "/me")["csrf"]
d = pathlib.Path(tempfile.mkdtemp())
if what == "add":
    api("POST", "/users", {"username": "extra"})
    sys.exit()

# The landing nodes of installed_check.py are gone, so there is a new one for each call.
land = Landing(d)
clients = []
try:
    overview = api("GET", "/overview")
    if what == "make":
        node = api("POST", "/nodes", {"name": "restore", **land.nodes[1]})["id"]
        api("PUT", f"/nodes/{node}/line", {"enabled": True})
        line = next(x["line_id"] for x in api("GET", "/overview")["nodes"] if x["id"] == node)
        old = api("POST", "/users", {"username": "old", "line_ids": [line]})["id"]
        api("POST", "/backups/password", {"current_password": password, "new_password": word, "confirm_password": word})
        made = api("POST", "/backups")["id"]
        extra = api("POST", "/users", {"username": "extra", "line_ids": [line]})["id"]
        kept = {"node": node, "old": links(old), "extra": links(extra)}
        KEPT.write_text(json.dumps(kept))
    else:
        kept = json.loads(KEPT.read_text())
        KEPT.unlink()
        api("PUT", f"/nodes/{kept['node']}", {"name": "restore", **land.nodes[1]})
        assert "backup_restored" in [a["value"] for a in api("GET", "/audit")["actions"]]
        state = api("GET", "/overview")
        assert state["problem"] is None and state["waiting"] == 0, state["problem"]
    got = {}
    for name in ("old", "extra"):
        c = Client(d, kept[name])
        clients.append(c)
        got[name] = c.go(f"{name} | IX | restore")
    print("connections:", got)
    assert got == {"old": "node1", "extra": "node1" if what == "make" else "blocked"}
    if what == "make":
        name = next(b["filename"] for b in api("GET", "/backups")["backups"] if b["id"] == made)
        print(f"/var/lib/ixr/backups/{name}")
finally:
    for x in clients:
        x.close()
    land.close()
