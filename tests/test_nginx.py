"""deploy/nginx.example.conf in a real nginx in front of the panel. Nothing of it is installed or runs as a service."""
import os
import socket
import ssl
import subprocess
import threading
from pathlib import Path

import httpx
import pytest
import uvicorn
from conftest import PASSWORD, ROOT
from ixr.app import create_app
from ixr.db.models import AuditLog
from lab import free_port, make_cert, wait_port
from sqlalchemy import select

NGINX = Path(os.environ.get("NGINX", "/opt/nginx-dev/usr/sbin/nginx"))
TOKEN = "ab" * 32


@pytest.fixture
def proxy(cfg, db, admin, tmp_path):
    """The example as it is, apart from ports, certificate and the line for IPv6."""
    assert NGINX.exists(), "needs nginx, see README"
    make_cert(tmp_path)
    port, plain, secure = free_port(), free_port(), free_port()
    text = (ROOT / "deploy/nginx.example.conf").read_text()
    for old, new, times in (("listen 80;", f"listen 127.0.0.1:{plain};", 1),
                            ("listen 443 ssl;", f"listen 127.0.0.1:{secure} ssl;", 1),
                            ("    listen [::]:80;\n", "", 1), ("    listen [::]:443 ssl;\n", "", 1),
                            ("/etc/letsencrypt/live/panel.example.com/fullchain.pem", str(tmp_path / "cert.pem"), 1),
                            ("/etc/letsencrypt/live/panel.example.com/privkey.pem", str(tmp_path / "key.pem"), 1),
                            ("http://127.0.0.1:13198", f"http://127.0.0.1:{port}", 2)):
        assert text.count(old) == times, old
        text = text.replace(old, new)
    (tmp_path / "site.conf").write_text(text)
    temp = "".join(f"{x}_temp_path {tmp_path}/{x};\n" for x in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
    (tmp_path / "nginx.conf").write_text(
        f"daemon off;\nworker_processes 1;\npid {tmp_path}/nginx.pid;\nerror_log {tmp_path}/error.log info;\nevents {{}}\n"
        f"http {{\naccess_log {tmp_path}/access.log;\n{temp}include {tmp_path}/site.conf;\n}}\n")
    command = [NGINX, "-p", tmp_path, "-e", tmp_path / "error.log", "-c", tmp_path / "nginx.conf"]
    checked = subprocess.run([*command, "-t"], capture_output=True, text=True)
    assert checked.returncode == 0 and "[warn]" not in checked.stderr, checked.stderr
    server = uvicorn.Server(uvicorn.Config(create_app(cfg), host="127.0.0.1", port=port, log_config=None, access_log=False,
                                           proxy_headers=False))  # like "ixr serve"
    running = threading.Thread(target=server.run)
    running.start()
    p = subprocess.Popen(command)
    try:
        for x in (port, plain, secure):
            wait_port(x)

        def stop_panel():
            server.should_exit = True
            running.join(20)
        trust = ssl.create_default_context(cafile=str(tmp_path / "cert.pem"))
        trust.check_hostname = False
        with httpx.Client(verify=trust, base_url=f"https://127.0.0.1:{secure}") as c:
            c.plain, c.stop_panel, c.dir = f"http://127.0.0.1:{plain}", stop_panel, tmp_path
            yield c
    finally:
        p.terminate()
        p.wait(10)
        server.should_exit = True
        running.join(20)


def test_example_works_and_keeps_tokens_to_itself(proxy, db):
    assert proxy.get("/api/health").json() == {"status": "ok"}
    r = httpx.get(f"{proxy.plain}/subscription.php?token={TOKEN}")
    assert r.status_code == 301 and r.headers["location"].startswith("https://")
    # Uploads as large as the panel allows get through, and its own answer comes back.
    r = proxy.post("/api/auth/login", content=b"x" * 1_900_000)
    assert r.headers["content-type"].startswith("application/json"), r.text
    r = proxy.post("/api/auth/admin/login", json={"username": "boss", "password": PASSWORD},
                   headers={"X-Forwarded-For": "198.51.100.1"})
    assert r.status_code == 200 and "Secure" in r.headers["set-cookie"]
    with db.read() as s:
        assert s.scalars(select(AuditLog.ip)).all()[-1] == "198.51.100.1"
    assert proxy.get(f"/subscription.php?token={TOKEN}").status_code == 404
    proxy.stop_panel()
    assert proxy.get(f"/subscription.php?token={TOKEN}").status_code == proxy.get("/api/health").status_code == 502
    logs = {f: (proxy.dir / f).read_text() for f in ("access.log", "error.log")}
    assert "/api/health" in logs["access.log"] and "/api/health" in logs["error.log"]  # the logs themselves work
    assert not any(TOKEN in x or "subscription" in x for x in logs.values())


def test_other_machines_cannot_get_past_it(proxy):
    """The panel listens on this machine only, as the comment in the example says."""
    port = int((proxy.dir / "site.conf").read_text().split("proxy_pass http://127.0.0.1:")[1].split(";")[0])
    me = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
    for ip in (x for x in me if ":" not in x):
        with pytest.raises(OSError), socket.create_connection((ip, port), 2):
            pass
