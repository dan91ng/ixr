import logging
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request

import pytest
from ixr.app import create_app
from ixr.net import Gate
from starlette.testclient import TestClient


def client(cfg, peer="127.0.0.1"):
    return TestClient(create_app(cfg), client=(peer, 5555))


def test_health_and_error_format(cfg):
    with client(cfg) as c:
        assert c.get("/api/health").json() == {"status": "ok"}
        r = c.get("/api/none")
        assert r.status_code == 404 and set(r.json()["error"]) == {"code", "message", "field"}
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path).status_code == 404


def test_only_the_proxy_gets_in(cfg, make_config, caplog):
    c2 = make_config(host="0.0.0.0", proxies='["203.0.113.7"]')
    with client(c2, "203.0.113.7") as c:
        assert c.get("/api/health").status_code == 200
    with client(c2, "198.51.100.9") as c, caplog.at_level(logging.WARNING):
        r = c.get("/api/health", headers={"X-Forwarded-For": "203.0.113.7"})
        assert r.status_code == 403 and r.content == b"" and "198.51.100.9" in caplog.text


def test_discovery_mode_refuses_everyone_and_names_them(cfg, make_config, caplog):
    c2 = make_config(host="0.0.0.0", discover="true")
    for peer in ("203.0.113.7", "127.0.0.1"):
        with client(c2, peer) as c, caplog.at_level(logging.WARNING):
            assert c.get("/").status_code == 403 and peer in caplog.text


@pytest.mark.parametrize("peer, xff, want", [
    ("203.0.113.7", ["198.51.100.1"], "198.51.100.1"),
    ("203.0.113.7", ["1.2.3.4, 198.51.100.1"], "198.51.100.1"),  # the left part is whatever the client claims
    ("203.0.113.7", ["1.2.3.4", "198.51.100.1, 203.0.113.7"], "198.51.100.1"),
    ("203.0.113.7", ["198.51.100.1, junk"], "203.0.113.7"),
    ("203.0.113.7", [], "203.0.113.7"),
    ("::ffff:203.0.113.7", ["198.51.100.1"], "198.51.100.1"),
    ("192.0.2.1", ["198.51.100.1"], "192.0.2.1"),
])
def test_client_address(make_config, peer, xff, want):
    gate = Gate(None, make_config(host="0.0.0.0", proxies='["203.0.113.7"]').panel)
    assert gate.client_ip(peer, [(b"x-forwarded-for", x.encode()) for x in xff]) == want


def test_access_log_has_no_query(cfg, caplog):
    with client(cfg) as c, caplog.at_level(logging.INFO):
        c.get("/subscription.php?token=" + "ab" * 32)
    assert "/subscription.php 404" in caplog.text and "abab" not in caplog.text.split("HTTP Request")[0]


def ixr(cfg, *args, **kw):
    f = cfg.storage.data_dir.parent / "server.toml"
    return subprocess.run([sys.executable, "-m", "ixr", "--config", str(f), *args], capture_output=True, text=True, **kw)


def test_real_process(make_config):
    """Install, start, refuse to be disturbed, stop, start again."""
    cfg = make_config(port=18931)
    assert "ixr init" in ixr(cfg, "serve").stderr or "主密钥" in ixr(cfg, "serve").stderr
    r = ixr(cfg, "init", "--public-url", "https://panel.example.com")
    assert r.returncode == 0, r.stderr
    again = ixr(cfg, "init")
    assert again.returncode == 1 and "已存在" in again.stderr and "Traceback" not in again.stderr
    assert ixr(cfg, "check").returncode == 0
    f = cfg.storage.data_dir.parent / "server.toml"
    for _ in range(2):
        p = subprocess.Popen([sys.executable, "-m", "ixr", "--config", str(f), "serve"], stderr=subprocess.PIPE, text=True)
        try:
            began, body = time.monotonic(), None
            while p.poll() is None and time.monotonic() < began + 30:  # other tests may be keeping the machine busy
                try:
                    body = urllib.request.urlopen("http://127.0.0.1:18931/api/health", timeout=2).read()
                    break
                except OSError:
                    time.sleep(0.1)
            print(f"answered after {time.monotonic() - began:.1f} s")
            assert body == b'{"status":"ok"}'
            busy = ixr(cfg, "upgrade")
            assert busy.returncode == 1 and "停止面板" in busy.stderr
            rss = int(re.search(r"VmRSS:\s+(\d+)", open(f"/proc/{p.pid}/status").read())[1]) // 1024
            assert rss < 200, rss
            print(f"RSS {rss} MB")
        finally:
            p.send_signal(signal.SIGTERM)
            err = p.communicate(timeout=20)[1]
        assert "Traceback" not in err, err
    assert ixr(cfg, "upgrade").returncode == 0
    assert {oct(os.stat(x).st_mode & 0o777) for x in cfg.storage.data_dir.iterdir()} == {"0o600"}
