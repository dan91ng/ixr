"""vmess:// links: reading them for import (F-12) and writing them for users."""
import base64
import binascii
import json
from typing import Any

NETWORKS = ("tcp", "ws", "grpc")
CIPHERS = ("auto", "aes-128-gcm", "chacha20-poly1305")


def build(name: str, address: str, port: int, uid: str) -> str:
    """The relay's own entries are always plain VMess over TCP."""
    return _encode({"v": "2", "ps": name, "add": address, "port": str(port), "id": uid, "aid": "0", "scy": "auto", "net": "tcp",
                    "type": "none", "host": "", "path": "", "tls": ""})


def node_link(name: str, address: str, port: int, p: dict[str, Any]) -> str:
    """The landing node itself, for the administrator only. "pcs" is Xray's own short name for the pinned certificate."""
    return _encode({"v": "2", "ps": name, "add": address, "port": str(port), "id": p["id"], "aid": "0", "scy": p["security"],
                    "net": p["network"], "type": p["header_type"], "host": p["host"], "path": p["path"],
                    "tls": "tls" if p["tls"] else "", "sni": p["sni"], "alpn": ",".join(p["alpn"]), "fp": p["fingerprint"],
                    **({"pcs": p["cert_sha256"]} if p["cert_sha256"] else {})})


def _encode(body: dict[str, str]) -> str:
    return "vmess://" + base64.b64encode(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()).decode()


def surge_line(name: str, address: str, port: int, uid: str) -> str:
    name = name.replace(",", "-").replace("=", "-")
    return f"{name} = vmess, {address}, {port}, username={uid}, vmess-aead=true, tls=false"


def _decode(link: str) -> dict[str, Any]:
    link = "".join(link.split())
    if link[:8].lower() != "vmess://":
        raise ValueError("链接必须以 vmess:// 开头")
    data = link[8:].replace("-", "+").replace("_", "/").rstrip("=")
    try:
        obj = json.loads(base64.b64decode(data + "=" * (-len(data) % 4), validate=True).decode("utf-8"))
    except (binascii.Error, ValueError):
        raise ValueError("链接内容无法解码，请检查是否复制完整") from None
    if not isinstance(obj, dict):
        raise ValueError("链接内容不是节点信息")
    return obj


def parse(link: str) -> tuple[dict[str, Any], list[str]]:
    """Fields for the node form, plus notes about anything that was changed. Unsupported options are errors, never dropped."""
    obj = _decode(link)
    notes = []

    def get(key: str, default: str = "") -> str:
        v = obj.get(key)
        return default if v is None else str(v).strip()

    network = get("net", "tcp").lower() or "tcp"
    if network not in NETWORKS:
        raise ValueError(f"不支持传输方式 {network}，只支持 {'、'.join(NETWORKS)}")
    tls = get("tls").lower()
    if tls not in ("", "none", "tls"):
        raise ValueError(f"不支持安全方式 {tls}，只支持 tls 或不加密")
    if get("aid", "0") not in ("", "0"):
        raise ValueError("不支持 alterId 不为 0 的旧式节点")
    for key in ("insecure", "allowInsecure", "allow_insecure", "skip-cert-verify"):
        if get(key).lower() in ("1", "true", "yes"):
            raise ValueError("节点要求跳过证书验证，新版 Xray 已不支持。请改用有效证书，或手动添加并填写证书指纹")
    cipher = get("scy", "auto").lower() or "auto"
    if cipher in ("none", "zero"):
        notes.append(f"加密方式 {cipher} 不安全，已改为 auto")
        cipher = "auto"
    if cipher not in CIPHERS:
        raise ValueError(f"不支持加密方式 {cipher}")
    kind = get("type", "none").lower() or "none"
    if network == "tcp" and kind not in ("none", "http"):
        raise ValueError(f"不支持伪装类型 {kind}")
    if network == "grpc" and kind == "multi":
        notes.append("gRPC 的 multi 模式已改为普通模式")
    try:
        port = int(get("port"))
    except ValueError:
        raise ValueError("链接里没有正确的端口") from None
    address = get("add")
    return {
        "name": get("ps") or f"{address}:{port}", "address": address, "port": port, "id": get("id"), "security": cipher,
        "network": network, "header_type": kind if network == "tcp" else "none", "host": get("host"), "path": get("path"),
        "tls": tls == "tls", "sni": get("sni"), "alpn": [x.strip() for x in get("alpn").split(",") if x.strip()],
        "fingerprint": get("fp"), "cert_sha256": get("pcs"),
    }, notes
