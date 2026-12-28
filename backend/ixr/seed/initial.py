"""Initial data, written once when the database is created (R-4, spec 5.5). Never read again afterwards, except by the
migration that adds a setting to databases made before.

This is the only place in the program that may contain business values.
"""
from importlib.resources import files

from sqlalchemy.orm import Session

from ixr.db.models import DnsServer, Pool, Rule, Setting, Tutorial, TutorialImage
from ixr.settings.registry import SETTINGS, check_together

DN42_NETWORKS = ["172.20.0.0/14", "fd00::/8"]
DN42_DNS = "tcp://172.20.0.53:53"

INITIAL_SETTINGS = {
    "system.panel_name": "IXR",
    "system.public_url": None,
    "system.monitor_url": None,
    "system.timezone": "Asia/Shanghai",
    "entry.ixr_address": None,
    "entry.ix_address": None,
    "entry.ix_port": None,
    "entry.reserved_ports": [],
    "entry.probe_port_first": 32200,
    "entry.probe_port_last": 32999,
    "route.hijack_dns": True,
    "route.exempt_networks": DN42_NETWORKS,
    "route.dns_strategy": "UseIPv4",
    "route.probe_url": "https://www.gstatic.com/generate_204",
    "route.probe_interval": 60,
    "route.access_log": False,
    "subscription.port_name": "{username} | IXR | {alias}",
    "subscription.line_name": "{username} | IX | {line}",
    "subscription.surge_interval": 86400,
    "subscription.groups": ["节点选择 = select, 自动选择, {nodes}", "自动选择 = url-test, {nodes}"],
    "subscription.rules": [
        "DOMAIN-SUFFIX,dn42,节点选择",
        *(f"{'IP-CIDR6' if ':' in n else 'IP-CIDR'},{n},节点选择,no-resolve" for n in DN42_NETWORKS),
        "GEOIP,LAN,DIRECT,no-resolve", "GEOIP,CN,DIRECT", "MATCH,节点选择"],
    "health.interval": 60,
    "health.timeout": 2,
    "health.concurrency": 8,
    "health.fail_threshold": 3,
    "health.recover_threshold": 2,
    "health.test_url": "https://www.gstatic.com/generate_204",
    "health.test_interval": 600,
    "health.ip_check_url": "http://api.ipify.org",
    "health.ip_cache_seconds": 300,
    "stats.interval": 60,
    "stats.hourly_days": 90,
    "stats.daily_days": 730,
    "stats.test_days": 7,
    "stats.job_days": 30,
    "stats.audit_days": 365,
    "security.password_min": 8,
    "security.password_max": 200,
    "security.login_window": 900,
    "security.login_account_limit": 5,
    "security.login_ip_limit": 30,
    "security.login_lock": 900,
    "security.admin_session_hours": 12,
    "security.user_session_hours": 168,
    "security.subscription_per_minute": 30,
    "backup.hour": 4,
    "backup.keep": 14,
    "ui.page_size": 50,
    "notify.telegram_chat": None,
    "notify.telegram_api": "https://api.telegram.org",
    "notify.nodes": True,
    "notify.apply": True,
    "notify.xray": True,
    "notify.expiry": True,
    "notify.quota": True,
    "notify.backup": True,
    "notify.login": True,
    "notify.expiry_days": 3,
    "notify.quota_percent": 80,
    "notify.cooldown": 30,
}

V2RAYN = """适合电脑用户：下载客户端后，复制订阅链接，导入并更新订阅，选择节点后开启系统代理即可。

![v2rayN 四步上手](image:00-quick-start.svg)

1. **下载并解压**：从 GitHub 官方发布页下载 Windows 64 位压缩包，完整解压后运行 v2rayN.exe。
2. **添加订阅**：打开“订阅分组设置”，新增订阅，把本页 VMess 订阅链接粘贴到 Url。
3. **更新订阅**：选择“更新全部订阅”，等待节点列表刷新出来；失败时先检查链接是否复制完整。
4. **选择节点**：右键节点并设为活动服务器；可以先测试真连接延迟，再选择体验更好的节点。
5. **开启代理**：在底部或托盘菜单选择“自动配置系统代理”，浏览器通常就能直接使用。
6. **关闭代理**：不用时先选择“清除系统代理”，避免退出客户端后 Windows 仍保留代理设置。

![添加订阅地址](image:02-subscription-settings.jpg)
![更新全部订阅](image:03-update-subscription.jpg)
![选择活动服务器](image:04-choose-node.jpg)

### Windows 常见问题

- 更新后没有节点：重新复制订阅链接，确认账户有效后再更新。
- 浏览器打不开：确认已设为活动服务器，并开启“自动配置系统代理”。
- 退出后断网：重新打开 v2rayN，选择“清除系统代理”。

> **安全提醒：** 订阅链接、节点链接、UUID 和二维码等同于账号凭证，请勿公开截图或转发给陌生人。
"""

V2RAYNG = """适合手机用户：安装 v2rayNG 后，导入订阅或节点链接，选择节点，点击右下角按钮并允许 VPN 连接。

![v2rayNG 四步上手](image:00-quick-start.svg)

1. **安装客户端**：优先使用 Google Play；无法使用时，从 GitHub 官方发布页下载适合手机架构的 APK。
2. **添加订阅**：打开左上角菜单进入“订阅分组设置”，新增订阅并粘贴本页 VMess 订阅链接。
3. **更新订阅**：回到主界面，点击右上角菜单更新订阅，等待节点列表出现。
4. **选择节点**：点击一个节点完成选中；体验不好时可以直接切换到其他节点。
5. **启动代理**：点击右下角圆形按钮，首次启动时允许系统创建 VPN 连接。
6. **后台保活**：如果经常断开，把 v2rayNG 电池策略改为“不限制”，并允许后台运行。

![添加订阅地址](image:05-add-subscription.jpg)
![更新订阅](image:06-update-subscription.jpg)
![启动并允许 VPN](image:07-start-proxy.jpg)

### 安卓常见问题

- 显示已连接但打不开：切换节点，并确认没有同时开启其他 VPN。
- 订阅更新超时：切换 Wi-Fi / 移动网络后重试。
- 后台自动断开：关闭省电限制，把 v2rayNG 加入后台白名单。

> **安全提醒：** 订阅链接、节点链接、UUID 和二维码等同于账号凭证，请勿公开截图或转发给陌生人。
"""

TUTORIALS = [
    ("v2rayn", "v2rayN 基础使用", "Windows 10 / 11", V2RAYN,
     [{"label": "下载 v2rayN", "url": "https://github.com/2dust/v2rayN/releases/latest"}]),
    ("v2rayng", "v2rayNG 安卓基础使用", "Android 5.0+", V2RAYNG,
     [{"label": "下载 APK", "url": "https://github.com/2dust/v2rayNG/releases/latest"},
      {"label": "Google Play", "url": "https://play.google.com/store/apps/details?id=com.v2ray.ang"}]),
]
MIME = {".svg": "image/svg+xml", ".jpg": "image/jpeg"}


def fill(s: Session, overrides: dict | None = None) -> None:
    values = {k: SETTINGS[k].clean(v) for k, v in (INITIAL_SETTINGS | (overrides or {})).items()}
    check_together(values)
    s.add_all(Setting(key=k, value=v, updated_by="system") for k, v in values.items())

    fast = Pool(name="auto-fast", is_system=True)
    dn42 = Pool(name="DN42", keyword="DN42", test_url=DN42_DNS)
    s.add_all([fast, dn42])
    s.flush()
    s.add_all([
        # Two rules, because domains and addresses inside one rule must both match.
        Rule(sort_order=10, name="DN42 域名", domains=["domain:dn42"], outlet_type="pool", outlet_pool_id=dn42.id),
        Rule(sort_order=20, name="DN42 网段", ips=DN42_NETWORKS, outlet_type="pool", outlet_pool_id=dn42.id),
        DnsServer(sort_order=10, address=DN42_DNS, domains=["domain:dn42"], skip_fallback=True,
                  outlet_type="pool", outlet_pool_id=dn42.id),
        DnsServer(sort_order=20, address="https://1.1.1.1/dns-query", outlet_type="pool", outlet_pool_id=fast.id),
        DnsServer(sort_order=30, address="https://8.8.8.8/dns-query", outlet_type="pool", outlet_pool_id=fast.id),
    ])
    for order, (folder, title, platform, body, downloads) in enumerate(TUTORIALS, 1):
        t = Tutorial(title=title, platform=platform, body=body, downloads=downloads, sort_order=order * 10)
        s.add(t)
        s.flush()
        for f in sorted(files("ixr.seed").joinpath("tutorials", folder).iterdir(), key=lambda f: f.name):
            s.add(TutorialImage(tutorial_id=t.id, name=f.name, mime=MIME[f.name[f.name.rindex("."):]], data=f.read_bytes()))
