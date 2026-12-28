"""The settings registry: key, type, limits, help text. The settings page is generated from it (spec 5.5).

Initial values are NOT here: they are in ixr/seed/initial.py and are used only when the database is created.
A setting added later gets its value from the database migration that introduces it (R-5).
"""
import ipaddress
import re
import string
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ixr import clients

GROUPS = {
    "system": "系统", "entry": "入口与连接地址", "route": "路由", "subscription": "订阅", "health": "健康检查",
    "stats": "统计与保留时间", "security": "安全", "backup": "备份", "ui": "界面",
    "notify": "消息通知",
}


class SettingError(ValueError):
    def __init__(self, key: str, message: str):
        super().__init__(message)
        self.key = key


def text(max_len: int = 200) -> Callable[[Any], str]:
    def check(v):
        if not isinstance(v, str) or not v.strip():
            raise ValueError("不能为空")
        v = v.strip()
        if len(v) > max_len or not v.isprintable():
            raise ValueError(f"最多 {max_len} 个可见字符")
        return v
    return check


def integer(lo: int, hi: int) -> Callable[[Any], int]:
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("必须是整数")
        if not lo <= v <= hi:
            raise ValueError(f"必须在 {lo} 到 {hi} 之间")
        return v
    check.form = {"kind": "number", "min": lo, "max": hi}
    return check


def boolean(v):
    if not isinstance(v, bool):
        raise ValueError("必须是开或关")
    return v


boolean.form = {"kind": "switch"}


def choice(*values: str):
    def check(v):
        if v not in values:
            raise ValueError("可选值：" + "、".join(values))
        return v
    check.form = {"kind": "choice", "options": list(values)}
    return check


def url(*, origin_only: bool = False):
    def check(v):
        v = text(500)(v)
        try:
            u = urlsplit(v)
            ok = u.scheme in ("http", "https") and u.hostname and not u.username and not u.password
            _ = u.port
        except ValueError:
            ok = False
        if not ok or any(c.isspace() for c in v):
            raise ValueError("必须是 http:// 或 https:// 开头的完整地址")
        if origin_only:
            if u.path not in ("", "/") or u.query or u.fragment:
                raise ValueError("只填协议和域名，例如 https://panel.example.com")
            v = v.rstrip("/")
        return v
    return check


def host(v):
    v = text(253)(v)
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        pass
    labels = v.lower().split(".")
    allowed = set(string.ascii_lowercase + string.digits + "-")
    if any(not p or len(p) > 63 or p[0] == "-" or p[-1] == "-" or not set(p) <= allowed for p in labels) \
            or labels[-1].isdigit():
        raise ValueError("必须是 IP 或域名，不带协议和端口")
    return ".".join(labels)


def networks(v):
    if not isinstance(v, list):
        raise ValueError("必须是网段列表")
    try:
        nets = [ipaddress.ip_network(str(x).strip()) for x in v]
    except ValueError as e:
        raise ValueError(f"网段格式不对：{e}") from None
    return list(dict.fromkeys(map(str, nets)))


networks.form = {"kind": "list"}


def ports(v):
    if not isinstance(v, list):
        raise ValueError("必须是端口列表")
    return sorted({integer(1, 65535)(x) for x in v})


ports.form = {"kind": "numbers"}


def test_address(v):
    """What can be opened through a node: a web address, or a DNS server to ask."""
    v = text(500)(v)
    if not v.lower().startswith("tcp://"):
        return url()(v)
    try:
        u = urlsplit(v)
        if u.username or u.password or u.path or u.query or u.fragment or not u.port:
            raise ValueError
        name = host(u.hostname or "")
    except ValueError:
        raise ValueError("DNS 服务器要写成 tcp://IP:端口") from None
    return f"tcp://{f'[{name}]' if ':' in name else name}:{u.port}"


def lines(v):
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ValueError("必须是每行一项的列表")
    v = [x.strip() for x in v if x.strip()]
    if len(v) > 2000 or any(len(x) > 500 or not x.isprintable() for x in v):
        raise ValueError("行数太多、太长，或含有不允许的字符")
    return v


lines.form = {"kind": "lines"}


def chat(v):
    v = str(v).strip()
    if not re.fullmatch(r"-?[0-9]{1,20}|@[A-Za-z0-9_]{4,64}", v):
        raise ValueError("要填数字编号，或 @ 开头的频道名称")
    return v


def zone(v):
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise ValueError("不认识这个时区") from None
    return v


def template(*fields: str):
    def check(v):
        v = text(200)(v)
        try:
            used = {name for _, name, spec, conv in string.Formatter().parse(v) if name is not None and not spec and not conv}
            v.format(**dict.fromkeys(fields, "x"))
        except (ValueError, KeyError, IndexError, AttributeError):
            used = None
        if used is None or not used <= set(fields):
            raise ValueError("只能使用这些占位符：" + "、".join("{" + f + "}" for f in fields))
        return v
    return check


@dataclass(frozen=True)
class Spec:
    key: str
    group: str
    label: str
    check: Callable[[Any], Any]
    help: str = ""
    optional: bool = False  # None is a legal value and means "not set"
    xray: bool = False  # ★: changes the generated Xray configuration, so it is versioned and rolled back

    @property
    def form(self) -> dict[str, Any]:
        return getattr(self.check, "form", {"kind": "text"})

    def clean(self, value: Any) -> Any:
        if value is None or (self.optional and value == ""):
            if self.optional:
                return None
            raise SettingError(self.key, f"{self.label}：不能为空")
        try:
            return self.check(value)
        except ValueError as e:
            raise SettingError(self.key, f"{self.label}：{e}") from None


_ALL = [
    Spec("system.panel_name", "system", "面板名称", text(40)),
    Spec("system.public_url", "system", "面板公网地址", url(origin_only=True), "订阅链接用它生成", optional=True),
    Spec("system.monitor_url", "system", "监控跳转地址", url(), "留空则不显示监控按钮", optional=True),
    Spec("system.timezone", "system", "时区", zone, "用于显示时间和计算额度重置"),

    Spec("entry.ixr_address", "entry", "IXR 端口连接地址", host, "客户端连接用的 IP 或域名", optional=True),
    Spec("entry.ix_address", "entry", "IX 入口连接地址", host, "留空时使用 IXR 端口的连接地址", optional=True),
    Spec("entry.ix_port", "entry", "IX 共享端口", integer(1, 65535), "未填写时不启用 IX 入口", optional=True, xray=True),
    Spec("entry.reserved_ports", "entry", "额外保留端口", ports, "这些端口不会被分配"),
    Spec("entry.probe_port_first", "entry", "探测端口起始", integer(1024, 65535)),
    Spec("entry.probe_port_last", "entry", "探测端口结束", integer(1024, 65535)),

    Spec("route.hijack_dns", "route", "接管 DNS", boolean, "IXR 端口上发往 53 端口的查询由本机 DNS 处理", xray=True),
    Spec("route.exempt_networks", "route", "例外网段", networks, "用户可以访问的私有网段，其余私网一律阻断", xray=True),
    Spec("route.dns_strategy", "route", "DNS 查询策略", choice("UseIP", "UseIPv4", "UseIPv6"), xray=True),
    Spec("route.probe_url", "route", "自动选路探测地址", url(), xray=True),
    Spec("route.probe_interval", "route", "自动选路探测间隔（秒）", integer(10, 3600), xray=True),
    Spec("route.access_log", "route", "Xray 访问日志", boolean, "会记录用户访问的目标，只在排查问题时开启", xray=True),

    Spec("subscription.port_name", "subscription", "端口节点名格式", template("username", "alias"),
         "占位符：{username} 用户名，{alias} 端口别名"),
    Spec("subscription.line_name", "subscription", "线路节点名格式", template("username", "line"),
         "占位符：{username} 用户名，{line} 线路名"),
    Spec("subscription.surge_interval", "subscription", "更新间隔（秒）", integer(300, 2592000), "用于 Surge、Clash 和 sing-box"),
    Spec("subscription.groups", "subscription", "Clash 和 sing-box 的分组", lines,
         "每行一个：名称 = select, 成员…；或 url-test（自动选最快的）。成员可以是 {nodes}（用户的全部节点）、DIRECT 或其他分组"),
    Spec("subscription.rules", "subscription", "Clash 和 sing-box 的规则", lines,
         "每行一条，从上往下匹配，最后一行是 MATCH,去向。去向可以是分组、DIRECT 或 REJECT。sing-box 会跳过 GEOIP（LAN 除外）"),

    Spec("health.interval", "health", "检查间隔（秒）", integer(10, 3600)),
    Spec("health.timeout", "health", "连接超时（秒）", integer(1, 30)),
    Spec("health.concurrency", "health", "同时检查数", integer(1, 32)),
    Spec("health.fail_threshold", "health", "连续失败几次算离线", integer(1, 20)),
    Spec("health.recover_threshold", "health", "连续成功几次算恢复", integer(1, 20)),
    Spec("health.test_url", "health", "可用性测试地址", test_address, "定时经过每个节点打开它；节点可以另外指定"),
    Spec("health.test_interval", "health", "可用性测试间隔（秒）", integer(60, 86400)),
    Spec("health.ip_check_url", "health", "出口 IP 检测地址", url()),
    Spec("health.ip_cache_seconds", "health", "出口 IP 结果有效时间（秒）", integer(30, 86400)),

    Spec("stats.interval", "stats", "流量采集间隔（秒）", integer(10, 600)),
    Spec("stats.hourly_days", "stats", "小时数据保留天数", integer(1, 730)),
    Spec("stats.daily_days", "stats", "日数据保留天数", integer(30, 3650)),
    Spec("stats.test_days", "stats", "可用性测试记录保留天数", integer(1, 90)),
    Spec("stats.job_days", "stats", "任务记录保留天数", integer(1, 365)),
    Spec("stats.audit_days", "stats", "审计日志保留天数", integer(90, 3650)),

    Spec("security.password_min", "security", "密码最短长度", integer(8, 64)),
    Spec("security.password_max", "security", "密码最长长度", integer(64, 200)),
    Spec("security.login_window", "security", "登录失败统计时间（秒）", integer(300, 86400)),
    Spec("security.login_account_limit", "security", "同一账号失败几次后暂停", integer(3, 10)),
    Spec("security.login_ip_limit", "security", "同一 IP 失败几次后暂停", integer(5, 100)),
    Spec("security.login_lock", "security", "暂停登录多久（秒）", integer(300, 86400)),
    Spec("security.admin_session_hours", "security", "管理员登录有效时间（小时）", integer(1, 168)),
    Spec("security.user_session_hours", "security", "用户登录有效时间（小时）", integer(1, 720)),
    Spec("security.subscription_per_minute", "security", "每个 IP 每分钟订阅请求上限", integer(5, 600)),

    Spec("backup.hour", "backup", "每天自动备份的时间（点）", integer(0, 23), "0 到 23，按系统时区"),
    Spec("backup.keep", "backup", "保留最近几份自动备份", integer(1, 90), "手动生成的备份不会自动删除"),

    Spec("ui.page_size", "ui", "每页条数", integer(10, 200)),

    Spec("notify.telegram_chat", "notify", "接收会话", chat, "你和机器人的会话编号，或群组、频道的编号", optional=True),
    Spec("notify.telegram_api", "notify", "Telegram 接口地址", url(origin_only=True), "只有使用自建的转发时才需要修改"),
    Spec("notify.nodes", "notify", "节点离线或恢复", boolean, "包括可用性测试连续失败"),
    Spec("notify.apply", "notify", "应用配置失败", boolean),
    Spec("notify.xray", "notify", "Xray 停止运行", boolean),
    Spec("notify.expiry", "notify", "用户快到期", boolean),
    Spec("notify.quota", "notify", "用户流量快用完或已用完", boolean),
    Spec("notify.backup", "notify", "自动备份失败", boolean),
    Spec("notify.login", "notify", "管理员登录失败过多", boolean),
    Spec("notify.expiry_days", "notify", "到期前几天提醒", integer(1, 30)),
    Spec("notify.quota_percent", "notify", "用量达到百分之几提醒", integer(1, 99), "用完时总会再提醒一次"),
    Spec("notify.cooldown", "notify", "同一件事至少隔几分钟再提醒", integer(1, 1440)),
]
SETTINGS: dict[str, Spec] = {s.key: s for s in _ALL}


def check_together(values: dict[str, Any]) -> None:
    """Limits that involve more than one setting."""
    if values["entry.probe_port_first"] > values["entry.probe_port_last"]:
        raise SettingError("entry.probe_port_last", "探测端口：结束不能小于起始")
    try:
        clients.parse_groups(values["subscription.groups"])
    except ValueError as e:
        raise SettingError("subscription.groups", f"{SETTINGS['subscription.groups'].label}：{e}") from None
    try:
        clients.parse(values["subscription.groups"], values["subscription.rules"])
    except ValueError as e:
        raise SettingError("subscription.rules", f"{SETTINGS['subscription.rules'].label}：{e}") from None
