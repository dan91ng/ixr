# IXR 1.1

单机 Xray 中转面板。需求见 `docs/spec.md`，自行决定的事项见 `docs/decisions.md`，Xray 实测结果见 `docs/xray-findings.md`。

开发（Linux，Python 3.13）：

    uv venv -p 3.13 .venv && uv pip install -p .venv/bin/python -e 'backend[dev]'
    XRAY_DIR=<Xray 26.11.9 解压目录> .venv/bin/python -m pytest -c backend/pyproject.toml --rootdir . tests
    .venv/bin/ruff check backend tests tools

在 Windows 的 WSL（Debian 13）里，以 root 运行下面一条，会同步代码并同时跑全部测试：

    bash tools/wsl_test.sh             # 单元测试、真实 Xray 的端到端测试、浏览器页面测试、内存检查
    bash tools/wsl_test.sh --install   # 另外打安装包，并测试安装、共存、卸载

它需要：用户 `dev`、虚拟环境 `/home/dev/venv`、Node.js 20.19 以上和 npm、`/opt/xray-dev` 里的 Xray 程序和 geo 文件（SHA256 见 `docs/xray-findings.md`）、软件包 `chromium-headless-shell`、`/opt/nginx-dev` 里的 Nginx（`apt-get download nginx` 后用 `dpkg -x` 解压即可，不用安装；放在别处时设置环境变量 `NGINX`）、目录 `/opt/ixr-build`（放打包用的下载文件）。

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

页面在 `frontend/`（Vue 3 + TypeScript，两个入口：`admin.html` 后台、`portal.html` 用户页面），构建结果放进 `backend/ixr/web/`，不进 Git。
单独构建：`cd frontend && npm ci --ignore-scripts && npm run build`。
运行：复制 `deploy/server.example.toml` 并修改路径，然后

    ixr --config server.toml init     # 只在首次安装时
    ixr --config server.toml serve
    ixr --config server.toml upgrade  # 换新版本后，先停面板

加表或加字段：改 `backend/ixr/db/models.py`，再加一个迁移文件；新增设置必须在迁移里写入初始值。
