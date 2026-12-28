"""A small lab around the real Xray: landing nodes that say who they are, and a client that uses users' own links.

Every landing node sends all traffic to its own echo server, so the answer proves which way a connection went.
"""
import base64
import hashlib
import json
import os
import random
import signal
import socket
import socketserver
import ssl
import struct
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

XRAY_DIR = Path(os.environ.get("XRAY_DIR", "/opt/xray-dev"))
XRAY = XRAY_DIR / "xray"
ENV = {"PATH": "/usr/bin:/bin", "XRAY_LOCATION_ASSET": str(XRAY_DIR)}
OUTSIDE = "11.22.9.9"  # any public address: the landing nodes redirect it


_claims = []


def free_port() -> int:
    """A port that stays ours even while nothing listens on it, as during a restart of Xray.

    It is outside the range the system uses for outgoing connections, and outside the probe ports. The claim, a socket
    name that ends with this process, keeps tests that run at the same time apart.
    """
    while True:
        port, claim = random.randrange(24000, 32000), socket.socket(socket.AF_UNIX)
        try:
            claim.bind(f"\0ixr-test-port-{port}")
            with socket.socket() as s:
                s.bind(("0.0.0.0", port))
        except OSError:
            claim.close()
            continue
        _claims.append(claim)
        return port


def wait_port(port: int, timeout: float = 10) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            time.sleep(0.03)
    raise RuntimeError(f"port {port} never opened")


class XrayProcess:
    """Stands in for ixr-xray.service."""

    def __init__(self, config: Path, log: Path):
        self.config, self.log, self.p, self.starts = config, log, None, 0

    def restart(self) -> None:
        self.stop()
        with self.log.open("a") as f:
            self.p = subprocess.Popen([XRAY, "run", "-c", self.config], stdout=f, stderr=subprocess.STDOUT, env=ENV)
        self.starts += 1

    def stop(self) -> None:
        if self.p:
            self.p.kill()
            self.p.wait()
            self.p = None

    def pid(self) -> int:
        return self.p.pid if self.p and self.p.poll() is None else 0


class PidFileService:
    """An Xray that outlives the panel, like the one systemd runs. Its process number is kept in a file."""

    def __init__(self, config: Path, file: Path):
        self.config, self.file, self.starts = config, file, 0

    def restart(self) -> None:
        self.stop()
        self.start()

    def start(self) -> None:
        # Through a shell that exits at once, so the process belongs to nobody here and leaves no zombie.
        out = subprocess.run(["/bin/sh", "-c", 'setsid "$0" run -c "$1" >>"$2" 2>&1 & echo $!', XRAY, self.config,
                              self.file.with_suffix(".log")],
                             env=ENV, capture_output=True, text=True, check=True).stdout
        self.file.write_text(out)
        self.starts += 1

    def said(self) -> str:
        log = self.file.with_suffix(".log")
        return log.read_text()[-1500:] if log.exists() else ""

    def stop(self) -> None:
        if pid := self.pid():
            os.kill(pid, signal.SIGKILL)
            until(lambda: not self.pid(), 5, 0.01)

    def pid(self) -> int:
        try:
            pid = int(self.file.read_text())
            line = Path(f"/proc/{pid}/cmdline").read_bytes()
            state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
        except (OSError, ValueError):
            return 0
        return pid if state != "Z" and str(self.config).encode() in line else 0


class _Echo(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            while data := self.request.recv(65536):
                if data.startswith(b"GET /ip"):  # tells the visitor's address; every node has its own
                    ip = "203.0.113." + self.server.who[-1]
                    self.request.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(ip)}\r\n\r\n{ip}".encode())
                elif len(data) > 14 and int.from_bytes(data[:2]) == len(data) - 2:  # a DNS query over TCP
                    ip = bytes([203, 0, 113, int(self.server.who[-1])]) if data[-4:] == b"\0\1\0\1" else b""
                    end = data.index(b"\0", 14) + 5
                    answer = b"\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4" + ip if ip else b""
                    reply = data[2:4] + b"\x81\x80\0\1" + bytes([0, bool(ip)]) + bytes(4) + data[14:end] + answer
                    self.request.sendall(len(reply).to_bytes(2) + reply)
                elif data.startswith(b"GET "):  # Xray's own latency probe
                    self.request.sendall(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
                else:
                    self.request.sendall(self.server.who.encode() + b"|" + data)
        except OSError:
            pass


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = allow_reuse_address = True


def make_cert(d: Path) -> str:
    """Self-signed certificate for the TLS node; returns its SHA256, which the relay pins."""
    out = json.loads(subprocess.run([XRAY, "tls", "cert", "-domain=node.example.com"], capture_output=True, text=True,
                                    check=True).stdout)
    cert, key = "\n".join(out["certificate"]) + "\n", "\n".join(out["key"]) + "\n"
    key = key.replace("RSA PRIVATE KEY", "PRIVATE KEY")  # Xray's heading does not fit the content; only Go overlooks that
    (d / "cert.pem").write_text(cert)
    (d / "key.pem").write_text(key)
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest()


class Landing:
    """Three nodes: plain TCP, WebSocket with TLS and a pinned certificate, gRPC."""

    def __init__(self, d: Path):
        self.dir, pin = d, make_cert(d)
        self.nodes, self.procs, self.echo = {}, {}, []
        streams = {
            1: ({"network": "tcp"}, {}),
            2: ({"network": "ws", "wsSettings": {"path": "/x"}, "security": "tls", "tlsSettings": {
                "certificates": [{"certificateFile": str(d / "cert.pem"), "keyFile": str(d / "key.pem")}]}},
                {"network": "ws", "path": "/x", "tls": True, "sni": "node.example.com", "cert_sha256": pin}),
            3: ({"network": "grpc", "grpcSettings": {"serviceName": "svc"}}, {"network": "grpc", "path": "svc"}),
        }
        for n, (stream, fields) in streams.items():
            echo = _Server(("127.0.0.1", 0), _Echo)
            echo.who = f"node{n}"
            threading.Thread(target=echo.serve_forever, daemon=True).start()
            self.echo.append(echo)
            port, uid = free_port(), str(uuid.uuid4())
            f = d / f"landing{n}.json"
            f.write_text(json.dumps({
                "log": {"loglevel": "warning"},
                "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "vmess", "streamSettings": stream,
                              "settings": {"clients": [{"id": uid}]}}],
                "outbounds": [{"protocol": "freedom", "settings": {"redirect": f"127.0.0.1:{echo.server_address[1]}",
                                                                   "finalRules": [{"action": "allow"}]}}]}))
            self.procs[n] = XrayProcess(f, d / f"landing{n}.log")
            self.procs[n].restart()
            self.nodes[n] = {"address": "127.0.0.1", "port": port, "id": uid, **fields}
        for node in self.nodes.values():
            wait_port(node["port"])

    def close(self):
        for p in self.procs.values():
            p.stop()
        for e in self.echo:
            e.shutdown()
            e.server_close()


def read_link(link: str) -> dict:
    return json.loads(base64.b64decode(link.removeprefix("vmess://")))


class Client:
    """What a user's program does with the links from the subscription. One local SOCKS port per link name."""

    def __init__(self, d: Path, links: list[str]):
        self.socks = {}
        ins, outs, rules = [], [], []
        for i, link in enumerate(links):
            x = read_link(link)
            self.socks[x["ps"]] = port = free_port()
            ins.append({"tag": f"s{i}", "listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {}})
            outs.append({"tag": f"o{i}", "protocol": "vmess", "settings": {
                "address": x["add"], "port": int(x["port"]), "id": x["id"], "security": x["scy"]}})
            rules.append({"inboundTag": [f"s{i}"], "outboundTag": f"o{i}"})
        f = d / f"client-{uuid.uuid4().hex[:8]}.json"
        f.write_text(json.dumps({"log": {"loglevel": "warning"}, "inbounds": ins, "outbounds": outs,
                                 "routing": {"rules": rules}}))
        self.p = XrayProcess(f, f.with_suffix(".log"))
        self.p.restart()
        for port in self.socks.values():
            wait_port(port)

    def open(self, name: str, host: str = OUTSIDE, port: int = 8080, timeout: float = 1.5) -> socket.socket:
        s = socket.create_connection(("127.0.0.1", self.socks[name]), 5)
        s.settimeout(timeout)
        s.sendall(b"\x05\x01\x00")
        assert s.recv(2) == b"\x05\x00"
        try:
            addr = b"\x01" + socket.inet_aton(host)
        except OSError:
            addr = b"\x03" + bytes([len(host)]) + host.encode()
        s.sendall(b"\x05\x01\x00" + addr + struct.pack(">H", port))
        s.recv(64)
        return s

    def go(self, name: str, host: str = OUTSIDE, port: int = 8080) -> str:
        """Which landing node a new connection comes out of, or "blocked"."""
        try:
            with self.open(name, host, port) as s:
                return ask(s) or "blocked"
        except OSError:
            return "blocked"

    def go_all(self, *targets: tuple[str, str]) -> list[str]:
        """Several (name, host) at once: a refused connection takes until the timeout."""
        with ThreadPoolExecutor(len(targets)) as pool:
            return list(pool.map(lambda t: self.go(*t), targets))

    def close(self):
        self.p.stop()


def ask(s: socket.socket) -> str:
    s.sendall(b"hi")
    return s.recv(65536).split(b"|")[0].decode()


def until(check, timeout: float = 15, pause: float = 0.1):
    end = time.time() + timeout
    while not (got := check()):
        assert time.time() < end, "timed out"
        time.sleep(pause)
    return got
