"""Talking to the Xray program: checking a configuration, restarting the service, listing and changing users."""
import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

from ixr import traffic
from ixr.config import XraySection


class XrayError(Exception):
    """The message is shown to the administrator."""


class Service(Protocol):
    def restart(self) -> None: ...
    def stop(self) -> None: ...
    def pid(self) -> int:
        """0 when it is not running."""


class SystemdService:
    """ixr-xray.service. A polkit rule lets the panel's user start, stop and restart exactly this unit (spec 8.2)."""

    def __init__(self, unit: str):
        self.unit = unit

    def _run(self, *args: str) -> str:
        try:
            r = subprocess.run(["/usr/bin/systemctl", "--no-ask-password", *args], capture_output=True, text=True,  # noqa: S603
                               timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise XrayError(f"无法操作 {self.unit}：{e}") from e
        if r.returncode:
            raise XrayError(f"无法操作 {self.unit}：{r.stderr.strip()[-300:]}")
        return r.stdout

    def restart(self) -> None:
        self._run("restart", self.unit)

    def stop(self) -> None:
        self._run("stop", self.unit)

    def pid(self) -> int:
        out = dict(x.split("=", 1) for x in self._run("show", "-p", "MainPID,ActiveState", self.unit).splitlines() if "=" in x)
        return int(out.get("MainPID", 0)) if out.get("ActiveState") == "active" else 0


def process_identity(pid: int, proc: Path = Path("/proc")) -> int:
    """A number that is different for every process, also across reboots. 0: there is no such process, or it cannot be told."""
    try:
        boot = (proc / "sys/kernel/random/boot_id").read_text().strip()
        started = (proc / str(pid) / "stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return 0
    return int.from_bytes(hashlib.sha256(f"{boot} {pid} {started}".encode()).digest()[:7]) or 1


class Xray:
    def __init__(self, cfg: XraySection, work_dir: Path):
        self.cfg, self.work_dir = cfg, work_dir
        self.env = {"PATH": "/usr/bin:/bin", "XRAY_LOCATION_ASSET": str(cfg.binary.parent)}

    def _run(self, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([str(self.cfg.binary), *args], capture_output=True, text=True, timeout=timeout,  # noqa: S603
                                  env=self.env)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise XrayError(f"无法运行 Xray：{e}") from e

    def _temp(self, content: bytes) -> Path:
        # Holds UUIDs: 0600, in the panel's own directory, and never on a command line.
        fd, name = tempfile.mkstemp(suffix=".json", prefix="xray-", dir=self.work_dir)
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        return Path(name)

    def test(self, content: bytes) -> None:
        f = self._temp(content)
        try:
            r = self._run("run", "-test", "-c", str(f), timeout=60)
        finally:
            f.unlink(missing_ok=True)
        if r.returncode:
            raise XrayError("Xray 不接受这份配置：" + self.reason(r.stdout + r.stderr))

    @staticmethod
    def reason(output: str) -> str:
        """The last links of Xray's error chain say what is wrong; the rest is file names and package names."""
        lines = [x for x in output.strip().splitlines() if x.strip()]
        parts = [re.sub(r"^[\w/]+: ", "", p.strip()) for p in (lines[-1] if lines else "没有说明原因").split(" > ")]
        return "；".join(parts[-2:])[:400]

    def _api(self, command: str, *args: str) -> subprocess.CompletedProcess:
        return self._run("api", command, f"--server={self.cfg.api}", "-timeout=5", *args, timeout=15)

    def ready(self) -> bool:
        # Look at the port first: asked too early, Xray's own command waits a whole second before it tries again.
        host, _, port = self.cfg.api.rpartition(":")
        try:
            socket.create_connection((host.strip("[]"), int(port)), 2).close()
        except OSError:
            return False
        return self._api("statssys").returncode == 0

    def users(self, tag: str) -> dict[str, str]:
        r = self._api("inbounduser", f"-tag={tag}")
        if r.returncode:
            raise XrayError("读取 Xray 用户列表失败：" + self.reason(r.stderr))
        try:
            return {u["email"]: u["account"]["id"] for u in json.loads(r.stdout or "{}").get("users") or []}
        except (ValueError, KeyError, TypeError) as e:
            raise XrayError("看不懂 Xray 返回的用户列表") from e

    def sample(self, pid: int) -> traffic.Sample | None:
        """The traffic counters. None: Xray was replaced meanwhile, so nobody can say whose numbers these are."""
        process = process_identity(pid)
        r = self._api("statsquery")
        if r.returncode:
            raise XrayError("读取流量统计失败：" + self.reason(r.stderr))
        try:
            found = traffic.parse(json.loads(r.stdout or "{}"), process)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise XrayError("看不懂 Xray 返回的流量统计") from e
        return found if process_identity(pid) == process else None

    # adu and rmu report success even when they did nothing, so callers must look at users() afterwards.
    def remove(self, tag: str, emails: list[str]) -> None:
        for i in range(0, len(emails), 200):
            self._api("rmu", f"-tag={tag}", *emails[i:i + 200])

    def add(self, inbound: dict, clients: list[dict[str, str]]) -> None:
        body = {"inbounds": [{"tag": inbound["tag"], "listen": inbound["listen"], "port": inbound["port"],
                              "protocol": inbound["protocol"], "settings": {"clients": clients}}]}
        f = self._temp(json.dumps(body).encode())
        try:
            self._api("adu", str(f))
        finally:
            f.unlink(missing_ok=True)
