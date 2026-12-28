# IXR 1.0

单机 Xray 中转面板。需求见 `docs/spec.md`，自行决定的事项见 `docs/decisions.md`，Xray 实测结果见 `docs/xray-findings.md`。

开发（Linux，Python 3.13）：

    uv venv -p 3.13 .venv && uv pip install -p .venv/bin/python -e 'backend[dev]'
    .venv/bin/python -m pytest -c backend/pyproject.toml --rootdir . tests
    .venv/bin/ruff check backend tests tools

运行：复制 `deploy/server.example.toml` 并修改路径，然后

    ixr --config server.toml init     # 只在首次安装时
    ixr --config server.toml serve
    ixr --config server.toml upgrade  # 换新版本后，先停面板

加表或加字段：改 `backend/ixr/db/models.py`，再加一个迁移文件；新增设置必须在迁移里写入初始值。
