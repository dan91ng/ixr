# IXR 1.0

单机 Xray 中转面板。需求见 `docs/spec.md`，自行决定的事项见 `docs/decisions.md`，Xray 实测结果见 `docs/xray-findings.md`。

开发（Linux，Python 3.13）：

    uv venv -p 3.13 .venv && uv pip install -p .venv/bin/python -e 'backend[dev]'
    XRAY_DIR=<Xray 26.11.9 解压目录> .venv/bin/python -m pytest -c backend/pyproject.toml --rootdir . tests
    .venv/bin/ruff check backend tests tools

在 Windows 的 WSL（Debian 13）里，以 root 运行下面一条，会同步代码并同时跑全部测试：

    bash tools/wsl_test.sh             # 单元测试和真实 Xray 的端到端测试
    bash tools/wsl_test.sh --install   # 另外打安装包，并测试安装、共存、卸载

它需要：用户 `dev`、虚拟环境 `/home/dev/venv`、`/opt/xray-dev` 里的 Xray 程序和 geo 文件（SHA256 见 `docs/xray-findings.md`）、目录 `/opt/ixr-build`（放打包用的下载文件）。

打安装包：`tools/build_release.sh <放下载文件的目录> <输出目录>`，缺少的 Xray 和 Python 会自动下载并核对 SHA256。
包里带齐了 Python 3.13、依赖和 Xray，服务器上不下载、不编译。解压后：

    ./install.sh [--coexist] [--public-url ...] [--entry-address ...] [--listen ...] [--trusted-proxy ... | --discover-proxy]
    ./upgrade.sh                       # 升级已安装的 IXR，失败自动退回；配置不变
    /opt/ixr/uninstall.sh [--purge]    # 默认保留数据库；--purge 连数据一起删除

忘记临时访问密码：`/opt/ixr/bin/ixr door-password && chown ixr:ixr /etc/ixr/access-password && systemctl restart ixr-panel`。
运行：复制 `deploy/server.example.toml` 并修改路径，然后

    ixr --config server.toml init     # 只在首次安装时
    ixr --config server.toml serve
    ixr --config server.toml upgrade  # 换新版本后，先停面板

加表或加字段：改 `backend/ixr/db/models.py`，再加一个迁移文件；新增设置必须在迁移里写入初始值。
