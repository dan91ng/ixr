"""Who is connecting, and the per-request access log (spec 8.5, 8.9)."""
import ipaddress
import logging
import time

from fastapi import HTTPException

from ixr.config import PanelSection

log = logging.getLogger("ixr.http")
LOOPBACK = ["127.0.0.0/8", "::1/128"]
MAX_BODY = 2 * 1024 * 1024  # nothing the panel accepts is larger; keeps strangers from filling the memory


def _ip(text: str):
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


class Gate:
    """Outermost ASGI layer: only the trusted proxy gets in; works out the real client address."""

    def __init__(self, app, panel: PanelSection):
        self.app = app
        self.panel = panel
        self.trusted = [ipaddress.ip_network(n) for n in (panel.trusted_proxies or (LOOPBACK if panel.is_local else []))]
        self._told: dict[str, float] = {}

    def _is_trusted(self, ip) -> bool:
        return ip is not None and any(ip in n for n in self.trusted)

    def client_ip(self, peer: str, headers: list[tuple[bytes, bytes]]) -> str:
        """X-Forwarded-For counts only when it comes from the proxy, and is read from the right."""
        ip = _ip(peer)
        if not self._is_trusted(ip):
            return str(ip or peer)
        hops = ",".join(v.decode("latin-1") for k, v in headers if k == b"x-forwarded-for").split(",")
        for hop in reversed(hops):
            hop_ip = _ip(hop)
            if hop_ip is None:
                break
            ip = hop_ip
            if not self._is_trusted(hop_ip):
                break
        return str(ip)

    def _refuse_note(self, peer: str) -> None:
        now = time.monotonic()
        if now - self._told.get(peer, -1e9) < 60:
            return
        if len(self._told) > 1000:
            self._told.clear()
        self._told[peer] = now
        if self.panel.discover_proxy:
            log.warning("正在识别代理：收到来自 %s 的连接，已拒绝", peer)
        else:
            log.warning("已拒绝来自 %s 的连接：不是可信代理", peer)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return
        peer = (scope.get("client") or ("unknown",))[0]
        if not self._is_trusted(_ip(peer)):
            self._refuse_note(peer)
            await send({"type": "http.response.start", "status": 403, "headers": [(b"content-length", b"0")]})
            await send({"type": "http.response.body", "body": b""})
            return
        client = self.client_ip(peer, scope["headers"])
        scope.setdefault("state", {})["client_ip"] = client
        started, status, received = time.perf_counter(), 0, 0

        async def watch(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        async def limited():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY:
                raise HTTPException(413)
            return message

        try:
            await self.app(scope, limited, watch)
        finally:
            # raw_path is still percent-encoded and has no query string, so no token and no line breaks get logged.
            path = (scope.get("raw_path") or b"").decode("ascii", "replace")[:200]
            log.info("%s %s %s %s %.0fms", client, scope["method"], path, status or "-",
                     (time.perf_counter() - started) * 1000)
