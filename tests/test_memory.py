"""Does the panel keep more and more memory? Many rounds of everything it does all day, in a process of its own.

This takes the place of waiting for a day while developing; on the server the panel writes its memory into the log every hour.
"""
import re
import subprocess
import sys
import urllib.request

import httpx
from conftest import ROOT, sign_in
from lab import free_port, until

ROUNDS = 40  # in each of the parts


def memory(pid: int) -> float:
    return int(re.search(r"VmRSS:\s+(\d+)", open(f"/proc/{pid}/status").read())[1]) / 1024


def test_memory_stays_level(tmp_path):
    port = free_port()
    with (tmp_path / "panel.log").open("w") as log:
        p = subprocess.Popen([sys.executable, ROOT / "tests/demo_panel.py", tmp_path, str(port), "23900"], stdout=log, stderr=log)

    def answers():
        assert p.poll() is None, (tmp_path / "panel.log").read_text()[-2000:]
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2).status == 200
        except OSError:
            return False
    try:
        until(answers, 60)
        until(lambda: (tmp_path / "relay.log").exists(), 60)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30) as c:
            sign_in(c, "boss")
            user = c.get("/api/admin/users").json()["users"][0]["id"]
            detail = c.get(f"/api/admin/users/{user}").json()
            links = [detail["subscriptions"][f].removeprefix("https://panel.example.com") 
                     for f in ("v2ray", "surge", "clash", "sing-box")]
            grant = detail["grants"][0]["id"]

            def one_round(n):
                for path in ("/admin", "/api/admin/overview", "/api/admin/users", f"/api/admin/users/{user}", "/api/admin/usage",
                             "/api/admin/audit", "/api/admin/tutorials", "/api/admin/server", *links[: 1 + n % 2]):
                    r = c.get(path)
                    assert r.status_code == 200, (path, r.text)
                r = c.put(f"/api/admin/users/{user}", json={"username": detail["username"], "display_name": f"n{n}"})
                assert r.status_code == 200, r.text
                r = c.post(f"/api/admin/grants/{grant}/uuid", json={})  # this one also goes to the running Xray
                assert r.status_code == 200, r.text

            found = []
            for part in range(4):
                for n in range(ROUNDS):
                    one_round(part * ROUNDS + n)
                found.append(memory(p.pid))
        print("MB after each part:", *(f"{x:.1f}" for x in found))
        # The first part fills caches that have a limit. What matters is that it does not go on like that.
        assert found[-1] < 200 and found[-1] - found[0] < 12, found
        text = (tmp_path / "panel.log").read_text()
        assert "Traceback" not in text and re.search(r"面板内存 \d+ MB，最高 \d+ MB", text), text[-2000:]
    finally:
        p.terminate()
        p.wait(20)
