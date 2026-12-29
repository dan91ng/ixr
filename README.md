# IXR 1.1

单机 Xray 中转面板：用户用 VMess 连到本机，本机按规则、自动选路或固定线路把流量转到远端 VMess 节点。面板负责节点、分流、用户、额度、订阅、检测、统计、通知和备份。

后端是 FastAPI 单进程 + SQLite，页面是 Vue 3，用 systemd 运行。1.0 和 1.1 的功能都已完成；还没有做旧系统的数据迁移。

| 文档 | 内容 |
|---|---|
| [docs/deploy.md](docs/deploy.md) | 打包、安装、升级、备份恢复、卸载 |
| [docs/spec.md](docs/spec.md) | 需求规格（已脱敏） |
| [docs/decisions.md](docs/decisions.md) | 开发中自行决定的事项 |
| [docs/xray-findings.md](docs/xray-findings.md) | Xray 26.11.9 实测结果 |
| [docs/legacy-tests.md](docs/legacy-tests.md) | 旧系统测试的去向 |

| 目录 | 内容 |
|---|---|
| `backend/ixr/` | 后端；`db/` 数据表，`migrations/` 结构升级，`xray/` 生成和应用配置，`seed/` 初始数据 |
| `frontend/` | 后台和用户页面 |
| `deploy/` | 安装、升级、恢复、卸载脚本，服务文件和配置样例 |
| `tests/` | 自动测试，用真实的 Xray、Nginx 和浏览器 |
| `tools/` | 跑测试、打包、测试安装包 |

真实的域名、IP、节点、密钥和令牌不能提交。只在本机使用的说明写进 `*.local.md`，Git 会忽略它们。

## 开发

在 Linux 上，用 Python 3.13：

    uv venv -p 3.13 .venv && uv pip install -p .venv/bin/python -e 'backend[dev]'
    XRAY_DIR=<Xray 26.11.9 解压目录> .venv/bin/python -m pytest -c backend/pyproject.toml --rootdir . tests
    .venv/bin/ruff check backend tests tools

在 Windows 的 WSL（Debian 13）里，以 root 运行下面一条，会同步代码并同时跑全部测试：

    bash tools/wsl_test.sh             # 单元测试、真实 Xray 的端到端测试、浏览器页面测试、内存检查
    bash tools/wsl_test.sh --install   # 另外打安装包，并测试安装、共存、卸载

它需要：用户 `dev`、虚拟环境 `/home/dev/venv`、Node.js 20.19 以上和 npm、`/opt/xray-dev` 里的 Xray 程序和 geo 文件（SHA256 见 `docs/xray-findings.md`）、软件包 `chromium-headless-shell`、`/opt/nginx-dev` 里的 Nginx（`apt-get download nginx` 后用 `dpkg -x` 解压即可，不用安装；放在别处时设置环境变量 `NGINX`）、目录 `/opt/ixr-build`（放打包用的下载文件）。

## 安装和维护

打安装包：`tools/build_release.sh <放下载文件的目录> <输出目录>`，缺少的 Xray 和 Python 会自动下载并核对 SHA256。
包里带齐了 Python 3.13、依赖和 Xray，服务器上不下载、不编译。解压后：

    ./install.sh [--coexist] [--public-url ...] [--entry-address ...] [--admin 用户名] [--listen ...] [--trusted-proxy ... | --discover-proxy]
    ./upgrade.sh                       # 升级已安装的 IXR，失败自动退回；Xray 不重启
    /opt/ixr/restore.sh 备份文件        # 从备份恢复数据库；会先验证，失败自动退回
    /opt/ixr/uninstall.sh [--purge]    # 默认保留数据库；--purge 连数据一起删除

用 Nginx 提供 HTTPS 时，参考安装包里的 `nginx.example.conf`（源文件在 `deploy/`），前面还有一层代理时的改法也写在里面。

内存有没有增长：面板每小时在日志里记一行，运行满一天后查看：

    journalctl -u ixr-panel --since -25h | grep 面板内存

忘记管理员密码（会生成新密码并显示一次；加 `--username 名字` 可以同时改用户名）：

    systemctl stop ixr-panel; runuser -u ixr -- /opt/ixr/bin/ixr admin-password; systemctl start ixr-panel

手机丢了、恢复码也没有时，停用两步验证：

    systemctl stop ixr-panel; runuser -u ixr -- /opt/ixr/bin/ixr admin-totp-off; systemctl start ixr-panel

备份在 `/var/lib/ixr/backups/`，用后台设置的备份密码加密；忘记密码就无法恢复。换服务器：先用 `install.sh` 安装，再执行 `restore.sh`。

## 页面和数据库

页面在 `frontend/`（Vue 3 + TypeScript，两个入口：`admin.html` 后台、`portal.html` 用户页面），构建结果放进 `backend/ixr/web/`，不进 Git。
单独构建：`cd frontend && npm ci --ignore-scripts && npm run build`。
运行：复制 `deploy/server.example.toml` 并修改路径，然后

    ixr --config server.toml init     # 只在首次安装时
    ixr --config server.toml serve
    ixr --config server.toml upgrade  # 换新版本后，先停面板
    ixr --config server.toml import-old 目录  # 导入旧系统的数据，见 docs/deploy.md

加表或加字段：改 `backend/ixr/db/models.py`，再加一个迁移文件；新增设置必须在迁移里写入初始值。
