# 部署和维护

本文里的域名、IP 和路径都是示例。真实的服务器地址、SSH 端口、密钥位置和部署记录只写在本机的 `docs/deploy.local.md`，它不进 Git。

## 服务器要求

- Debian 12、13 或 CentOS 8，amd64，有 systemd。CentOS 8 上 SELinux 不能是强制模式。
- 可用内存至少 350 MB，否则安装脚本会停下。装好后面板约占 70–90 MB。
- Debian 需要 `iproute2 coreutils polkitd passwd util-linux`，CentOS 需要 `iproute coreutils polkit shadow-utils util-linux`。缺少时脚本只列出名称，不会代为安装。
- 不需要 Python、Node.js 或编译工具，安装包里都带齐了。

## 装好以后有什么

| 内容 | 位置 |
|---|---|
| 程序、Python、Xray 26.11.9 | `/opt/ixr` |
| 数据库 | `/var/lib/ixr/ixr.db` |
| 备份 | `/var/lib/ixr/backups/` |
| 启动配置 | `/etc/ixr/server.toml`（样例见 `deploy/server.example.toml`） |
| 主密钥 | `/etc/ixr/secret.key`，不在备份里 |
| 生成的 Xray 配置 | `/etc/ixr/xray/config.json`，不要手改 |
| 服务 | `ixr-panel.service`（用户 `ixr`）、`ixr-xray.service`（用户 `ixr-xray`），都不是 root |
| 默认端口 | 面板 13198，Xray API 127.0.0.1:10086，探测端口 32200–32999 |

用户连接用的端口在后台填写。防火墙要放行这些端口；面板端口只需让反向代理访问。

## 1. 打安装包（在开发机上）

    bash tools/wsl_test.sh --install     # 推荐：跑完全部测试，再打包并测试安装、升级、恢复、卸载
    bash tools/build_release.sh /opt/ixr-build /opt/ixr-dist     # 只打包

得到 `ixr-<版本>.tar.gz` 和 `.sha256`。版本号在 `backend/pyproject.toml`，每次更新服务器前要改。

## 2. 上传

    ssh -p <SSH端口> -i <密钥> root@<服务器> "mkdir -p /root/ixr-install"
    scp -P <SSH端口> -i <密钥> ixr-<版本>.tar.gz ixr-<版本>.tar.gz.sha256 root@<服务器>:/root/ixr-install/

在服务器上核对并解压：

    cd /root/ixr-install && sha256sum -c ixr-<版本>.tar.gz.sha256 && tar -xzf ixr-<版本>.tar.gz && cd ixr-<版本>

## 3. 首次安装

反向代理在同一台机器上：

    ./install.sh --public-url https://panel.example.com --entry-address <客户端连接地址>

反向代理在另一台机器上：

    ./install.sh --listen 0.0.0.0 --trusted-proxy <代理IP> --public-url https://panel.example.com --entry-address <客户端连接地址>

- 不知道代理 IP 时，用 `--discover-proxy` 代替 `--trusted-proxy`。面板会拒绝所有请求，只记录来源。打开一次网址，在 `journalctl -u ixr-panel` 里看到来源 IP，确认后填进 `server.toml` 的 `trusted_proxies`，把 `discover_proxy` 改成 `false`，再执行 `systemctl restart ixr-panel`。
- 机器上已有旧系统或别的 Xray 时，加 `--coexist`。脚本会在前后各检查一次原有服务的状态；有变化就停止新服务并说明。
- 发现已有数据或端口被占用时，脚本会停下，不改动任何内容；中途失败会撤销。
- 管理员密码随机生成，只显示一次。

HTTPS 由反向代理提供，参考 `deploy/nginx.example.conf`。订阅网址里有用户凭证，代理不能记录它的访问日志。

## 4. 安装后在后台设置

1. **账号安全**：修改密码，开启两步验证并保存恢复码。
2. **数据备份**：设置备份密码。没有设置时不会备份；密码丢失就无法恢复。
3. **系统设置**：核对面板公网地址和连接地址，填写 IX 共享端口。
4. 按顺序添加：出口节点 → 端口与分流 → 用户。
5. **消息通知**（可选）：填写 Telegram 机器人令牌和接收会话，发一条测试消息。

## 5. 升级

上传并解压新版安装包，在解压出的目录里执行：

    ./upgrade.sh

它会先备份数据库，失败时自动退回原版本。Xray 程序没有变化时不重启 Xray，用户的连接不断。

升级后检查：

    cat /opt/ixr/VERSION
    systemctl status ixr-panel ixr-xray --no-pager
    journalctl -u ixr-panel --since -5min --no-pager | grep -E 'WARNING|ERROR'

再打开后台确认能登录，最后删除 `/root/ixr-install`。

## 6. 备份、恢复和换服务器

- 每天自动备份，默认保留 14 份，都用备份密码加密。备份只在本机，请定期在后台下载。
- 恢复：`/opt/ixr/restore.sh <备份文件>`，按提示输入备份密码。备份之后的修改和流量统计会丢失；失败会自动退回。
- 换服务器：在新机器上先用 `install.sh` 安装，再执行 `restore.sh`。主密钥不在备份里，所以两步验证和 Telegram 令牌要重新设置。
- 升级前的数据库副本 `before-upgrade-*.db` **没有加密**，保留最近 3 份，不要外传。

## 7. 从旧系统导入数据

只能导入刚安装好的空系统，而且只导入一次；对旧数据只读不写。要么全部导入，要么什么都不改。

1. 安装新版（第 3 节），不要在后台添加任何内容，然后停掉面板：`systemctl stop ixr-panel`。
2. 把旧系统的 `users.db`（用 `sqlite3` 的 `.backup` 复制，不要直接拷贝正在使用的文件）、`state.json`、`outbounds.json`、`ix_legacy.json`、`ix_routes.json`、`export.json`、`admin_password_hash` 放进一个只有 `ixr` 用户能读的目录，例如 `/var/lib/ixr/old`。
3. `runuser -u ixr -- /opt/ixr/bin/ixr import-old /var/lib/ixr/old`，看完它列出的说明。
4. 删除这个目录，再 `systemctl start ixr-panel`。

保持不变：用户名、密码、后台密码、订阅网址里的凭证、全部 UUID、端口号、额度、到期时间、累计流量。旧流量不分方向，全部记作下载。
不属于任何用户、但仍然能用的旧凭证放进“旧系统凭证”，在用户管理页底部，可以停用。
新版没有的功能（例如 IX 全局规则、不验证证书的节点）会让导入停下并说明原因。

## 8. 卸载

    /opt/ixr/uninstall.sh            # 保留数据库和主密钥
    /opt/ixr/uninstall.sh --purge    # 连数据一起删除，不能撤销

## 常见问题

| 现象 | 处理 |
|---|---|
| 网址打不开 | 依次看：`systemctl status ixr-panel`；`ss -lntp` 里有没有面板端口；反向代理的转发 |
| 返回 403 | 请求不是从可信代理来的，核对 `trusted_proxies` |
| 忘记管理员密码、丢失两步验证 | 见 [README](../README.md) 里的命令 |
| 面板内存是否增长 | 运行满一天后执行 `journalctl -u ixr-panel --since -25h` 并查找“面板内存” |

## 与旧系统同机时

不能停止、重启或修改旧系统的服务、文件和端口，也不要升级系统软件包或重启服务器。完整清单见 [spec.md](spec.md) 的 8.9 节。
