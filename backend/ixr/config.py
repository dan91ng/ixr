"""server.toml: start-up and environment parameters only (spec R-3). Business data lives in the database."""
import ipaddress
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

DEFAULT_PATH = Path("/etc/ixr/server.toml")


class ConfigError(Exception):
    """The server configuration cannot be used. The message is meant to be read by the operator."""


def _absolute(p: Path) -> Path:
    if not p.is_absolute():
        raise ValueError("必须是绝对路径")
    return p


AbsPath = Annotated[Path, AfterValidator(_absolute)]
PortNumber = Annotated[int, Field(ge=1, le=65535)]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PanelSection(_Section):
    listen_host: str
    listen_port: PortNumber
    trusted_proxies: list[str] = []
    # First deployment only: refuse every request and just log who connected, to learn the proxy's address (spec 8.9).
    discover_proxy: bool = False
    # Not used any more. Accepted because installations from before there was a sign-in still have it.
    access_password_file: AbsPath | None = None

    @field_validator("listen_host")
    @classmethod
    def _host(cls, v):
        return str(ipaddress.ip_address(v))

    @field_validator("trusted_proxies")
    @classmethod
    def _proxies(cls, v):
        nets = [ipaddress.ip_network(x) for x in v]
        if any(n.prefixlen == 0 for n in nets):
            raise ValueError("不能信任所有地址")
        return [str(n) for n in nets]

    @model_validator(mode="after")
    def _public_needs_proxy(self):
        if self.discover_proxy and self.trusted_proxies:
            raise ValueError("discover_proxy 只用于还不知道代理 IP 的时候，不能与 trusted_proxies 同时设置")
        if not self.is_local and not self.trusted_proxies and not self.discover_proxy:
            raise ValueError("监听非本机地址时必须设置 trusted_proxies")
        return self

    @property
    def is_local(self) -> bool:
        return ipaddress.ip_address(self.listen_host).is_loopback


class StorageSection(_Section):
    data_dir: AbsPath
    backup_dir: AbsPath
    secret_key_file: AbsPath


class LogSection(_Section):
    level: Literal["debug", "info", "warning", "error"] = "info"


class XraySection(_Section):
    binary: AbsPath
    config: AbsPath
    service: str = Field(pattern=r"^[A-Za-z0-9@_.-]+\.service$")
    api: str

    @field_validator("api")
    @classmethod
    def _loopback_only(cls, v):
        host, sep, port = v.rpartition(":")
        if not sep or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError("格式应为 127.0.0.1:端口")
        if not ipaddress.ip_address(host.strip("[]")).is_loopback:
            raise ValueError("Xray API 只能使用回环地址")
        return v


class ServerConfig(_Section):
    panel: PanelSection
    storage: StorageSection
    log: LogSection = LogSection()
    xray: XraySection

    @property
    def db_path(self) -> Path:
        return self.storage.data_dir / "ixr.db"

    @property
    def lock_path(self) -> Path:
        return self.storage.data_dir / "ixr.lock"


def load(path: Path) -> ServerConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"找不到配置文件 {path}") from None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"无法读取配置文件 {path}：{e}") from e
    try:
        return ServerConfig.model_validate(raw)
    except ValidationError as e:
        lines = [f"  {'.'.join(map(str, x['loc'])) or '整体'}：{x['msg']}" for x in e.errors()]
        raise ConfigError(f"配置文件 {path} 有错误：\n" + "\n".join(lines)) from None
