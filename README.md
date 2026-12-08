# IXR Manager

IXR Manager is a web management system for an Xray-based independent router. It manages VMess inbound ports, outbound nodes, smart outbound pools, IX/IXR route bindings, users, quotas, subscription links, health checks and usage statistics.

This repository contains a **sanitized source snapshot** generated from the current production codebase. It does not include real users, runtime databases, node credentials, subscription tokens, password hashes, generated Xray configs or private deployment archives.

## Main features

- Unified IX and IXR outbound management.
- VMess inbound and outbound generation for Xray.
- Smart auto pool with health checks and DN42-aware probing.
- User creation, status, expiry time and traffic quota management.
- Per-user IXR port authorization and shared IX route allocation.
- User portal with account status, node list, v2rayN/v2rayNG tutorials and VMess/Surge subscriptions.
- Xray API usage statistics and quota enforcement.
- Admin helpers for applying config asynchronously and syncing runtime users.

## Repository layout

```text
src/ixr-manager/public/       PHP admin/user/subscription pages
src/ixr-manager/public/lib/   shared PHP stores and Xray admin helper
src/ixr-manager/bin/          Python apply, health, usage and sync tasks
src/ixr-manager/migrations/   SQLite schema migrations
src/ixr-manager/data/         safe example JSON files only
deploy/nginx/                 Nginx templates
deploy/systemd/               systemd services and timers
deploy/sudoers/               sudoers rule for controlled admin helper
scripts/wrappers/             /usr/local/bin wrappers
install.sh                    simple installer for a fresh host
```

## Quick install

```bash
sudo IXR_DOMAIN=ixr.example.com \
  IXR_WEB_PORT=10198 \
  IXR_EXPORT_ADDRESS=proxy.example.com \
  IXR_ADMIN_USER=admin \
  IXR_ADMIN_PASSWORD=change-me \
  bash install.sh
```

## 现有实例升级

这批修复基于提交 `c27580d`。下表列出需要一起部署的源码，以仓库内的文件为准。目标路径采用项目的默认 Linux 布局，部署前请核对目标机实际使用的目录和服务入口。

| 仓库源码 | 默认目标路径 |
| --- | --- |
| [`ixr_apply.py`](src/ixr-manager/bin/ixr_apply.py) | `/opt/ixr-manager/bin/ixr_apply.py` |
| [`ixr_admin_apply.py`](src/ixr-manager/bin/ixr_admin_apply.py) | `/opt/ixr-manager/bin/ixr_admin_apply.py` |
| [`ixr_admin_xray.py`](src/ixr-manager/bin/ixr_admin_xray.py) | `/opt/ixr-manager/bin/ixr_admin_xray.py` |
| [`ixr_usage_stats.py`](src/ixr-manager/bin/ixr_usage_stats.py) | `/opt/ixr-manager/bin/ixr_usage_stats.py` |
| [`ixr_health_check.py`](src/ixr-manager/bin/ixr_health_check.py) | `/opt/ixr-manager/bin/ixr_health_check.py` |
| [`admin.php`](src/ixr-manager/public/admin.php) | `/opt/ixr-manager/public/admin.php` |
| [`ix-admin.php`](src/ixr-manager/public/ix-admin.php) | `/opt/ixr-manager/public/ix-admin.php` |

`ixr_admin_xray.py`、`ixr_usage_stats.py` 和 `ixr_health_check.py` 都会从同目录的 `ixr_apply.py` 导入共享逻辑。请在同一个维护窗口内替换上述文件，并沿用目标机现有的所有者和权限。[回归测试](tests/)可在源码目录运行。

本轮还修复了两项状态恢复问题：停用、到期或额度耗尽的 IX 用户仍保留已分配的出口规则，运行时恢复用户后可继续使用原线路；健康检查应用配置失败或超时后，会保留 `health.json` 中的 `apply_pending` 标记，在后续检查中重试，直到应用成功。升级后需完整应用一次配置，才能为此前已失去出口规则的用户补齐规则。

交接文档列出的另外三项问题也已修复：DN42 有效池成员在 `healthy` 与 `warning` 之间变化时会触发应用；统一出口管理后端在新增、编辑节点前检查本地探测端口占用；节点改名时同步旧 IX 全局规则的出口引用。具体场景及验证范围见[Bug 修复验收记录](docs/bugfix-validation.md)。

后续交接的四项问题也已修复：删除失败仅恢复本次停用的用户授权，保留并发提交的流量及其他更新；删除节点时按引用的实际语义清理端口规则、池成员及旧 IX 全局规则，避免名称与标签重合造成误删或改投；旧 IX 用户若已绑定其他线路，后端会要求先解绑，页面显示错误并刷新为已保存状态。这些修复无需数据库迁移。

[路由交接](docs/bugfix-handoff-routing.md)中的三项问题已修复：应用失败后的文件恢复仅撤销本次操作的变化，保留期间独立保存的其他路由修改；统一出口的新增、导入和改名会拒绝与自动池重名，删除或改名已有同名节点时保留池规则；含空格的旧节点可保留原名编辑，或改为符合命名规则的新名称。相关回归测试同时检查保存数据与恢复后生成的路由。

[待修复交接](docs/bugfix-handoff-pending.md)中的五项问题及追加复测的两项边界已修复。

- PHP 配置保存、Python 变更及回滚、应用时的状态规范化共用 `data/.config.lock`。回滚期间等待的编辑会在取得锁后重新读取配置并保存。调用应用子进程前释放锁。
- 新增 IXR 端口前检查旧 IX、节点探测、已有 IXR 和预留端口的冲突。纯 IXR 实例正常缺少旧 IX 配置时可以新增；已有配置不可读、内容无效或必需的节点目录缺失时，提交会被拒绝。
- 删除最后一个 IXR 端口后，完整应用和动态应用都保留空列表。缺少初始状态时仍创建默认端口。
- 进程标识恢复后，流量结算会校正先前已入账的增量，覆盖计数回落和未回落两种情况。未回落的复测中，IX 和 IXR 授权均结算 225 字节，230 字节的额度仍可用。

本轮回归套件 83 项全部通过，无跳过。测试使用 PHP CLI 执行实际 POST，验证 PHP 与 Python 的跨进程互斥，并使用临时 SQLite 验证流量结算。配置读取权限故障和 Xray 服务操作使用测试替身。

流量结算首次运行会在用户库中自动创建 `usage_counter_pending` 辅助表。校正记录与授权计数在同一事务中提交。同进程确认后清除校正记录，手动清零或重新分配导致基线变化时丢弃旧记录。无需手动迁移现有授权表。

**新增端口的部署影响。** 全新安装和从未迁移旧 IX 的纯 IXR 实例无需创建 `data/ix_legacy.json`，可直接添加空闲端口。管理页仅在确认该文件不存在时按未启用旧 IX 处理；已有文件不可读、格式无效或无法确认是否存在时，继续中止新增。已迁移旧 IX 的实例需确保 PHP 具有该文件及上级目录的读取权限。

如果只部署统一出口管理页面的按钮移除，更新 `ix-admin.php` 并执行 `php -l` 即可。此页面更新无需重新应用 Xray 配置。

### 升级步骤

1. **保留生产状态。** 在目标机上备份现行源码、`/opt/ixr-manager/data/` 和 `/usr/local/etc/xray/config.json`。确保 SQLite 备份一致，可使用 SQLite 的备份机制。备份和配置内容留在目标机受控目录。只替换上表所列源码，保留用户库、线路和出口目录、流量基线及本机配置。本次修复无需手动执行数据库迁移，流量结算会自动创建上述辅助表。仓库中的 `install.sh` 用于全新实例。
2. **清理旧 IX 用户的重复绑定。** 新版会拒绝把已绑定的用户再绑定到另一条线路。旧版已保存的重复绑定会随原配置保留，仍会为同一用户生成多条路由规则。暂停配置操作前，在「统一出口管理」查看标有「已绑定其他节点」的线路，确认该用户应保留的出口。在其余重复线路的下拉框中选择「未绑定」，保留所需线路的现有绑定。若已经升级，也可以用同样方式清理。应用配置后，确认该用户只剩一条匹配的路由规则，并能通过预期出口连接。
3. **避免升级期间同时应用配置。** 进入维护窗口后，暂停后台配置提交和 `ixr-health-check.timer`、`ixr-usage-stats.timer`，等已经启动的任务结束。记录两个定时器原有状态，验收后按原状态恢复。
4. **检查旧标签引用。** `Tokyo-East` 等原本可直接用作标签的名称沿用旧标签。`Tokyo East` 等需要编码的名称会获得新标签，按节点名配置的路由和线路授权由程序解析。如果旧 IX 全局规则或自定义脚本直接引用了 `via-...`，重点核对原先发生标签冲突的节点。仅凭一个共享旧标签无法确定它原本指向哪个节点。受影响的节点统计使用新标签计数，已有用户累计流量仍保存在用户库。已发生的重复扣量需要根据既有记录单独核对。
   旧 IX 全局规则的 `outboundTag` 若同时匹配节点名和实际出口标签，现优先采用实际标签。升级后，这类规则可能切换出口。例如，`via-New` 指向节点 `New` 的出口。如果原规则要走名为 `via-New` 的节点，请在首次应用新版配置前把 `outboundTag` 改为 `via-via-New`。以升级前的生效路由和实际需要的出口为准，应用后用一条能命中该规则的代理请求确认出口。用户线路的 `route_code` 仍优先按节点名解析。
5. **统一应用并校验。** 替换后先检查 PHP 语法，再用目标机的应用入口生成配置。默认入口可执行 `sudo /usr/local/bin/ixr-apply-async 'IXR bugfix upgrade'`。该入口会等待结果，应用脚本先用目标机上的 `xray run -test` 检查候选配置，再在配置变化时重启 Xray。应用脚本在校验前会更新状态和出口目录，因此失败后也要核对这两个文件。重启期间现有代理连接可能短暂中断。
6. **验收后恢复定时器。** 确认 `xray.service` 处于 `active`，管理页可访问，普通代理和 DNS 查询正常。在管理页「新增 IXR 端口」提交一个已确认空闲的测试端口，验证保存成功、配置应用成功且 Xray 已监听该端口，再删除测试端口并确认删除生效。提交若提示无法确认端口占用，按上文核对实例是否有旧 IX 配置及 PHP 是否具备相应的读取权限，并记录验收失败。检查一条包含 `*` 的自定义规则，并在有原标签冲突的实例上分别验证相关节点可用。可使用测试用户确认额度耗尽并完整应用后，重置额度仍能走原 IX 出口。通过 `sudo systemctl start ixr-usage-stats.service` 执行一次结算，检查服务结果与流量变化后再恢复定时器。结算事务失败时，任务现在会返回非零状态码。
7. **应用失败时回滚。** 暂停后续配置操作，将本次替换的源码恢复到同一版本，并按需恢复本次应用改写的状态、出口目录和 Xray 配置。校验恢复后的 Xray 配置，确认服务和代理恢复，再恢复定时器。若用户库在升级后已有写入，先核对差异，避免覆盖新产生的用户或流量记录。

部署前可在仓库根目录运行以下检查。回归测试使用模拟配置和临时 SQLite 数据库。目标机上的 Xray 配置校验及服务验收需要在维护窗口完成。

```bash
python3 -B -m unittest discover -s tests -v
php -l src/ixr-manager/public/admin.php
php -l src/ixr-manager/public/ix-admin.php
```

## 响应速度优化（2026-12-01）

统一出口列表改为读取后台探测快照，配置修改（含导出连接地址）返回任务编号并查询真实结果；用户页每页 50 人，批量查询并按需加载详情。绑定选择器随客户端目录变化刷新已展开的选项。统一出口静态资源已在本地构建。原有修复保持，包含性能、任务及后续修复的 126 项 Python 回归和 8 项 JavaScript 轮询回归通过，另有浏览器回归覆盖绑定目录变化和地址保存任务。受控 1000 用户场景中，列表 SQL 从 3001 条降到每页 4 条，初始 HTML 从约 76.7 MB 降至 136 KB；这是本地模拟结果。

详见[优化、验证与升级说明](docs/performance-optimization.md)。现有实例需要一起更新 Python、PHP、静态资源与 `ixr-admin-apply` 包装脚本；无需数据库迁移，不能用全新安装脚本覆盖现有数据。

「穿透测速」和「应用 Xray」提交空请求体时报「任务参数格式错误」的问题已修复：PHP 任务参数统一输出 JSON 对象。已完成响应速度优化的实例更新 `public/lib/ix_admin_xray.php` 即可修正此提交问题，详见[任务参数修复验收](docs/bugfix-handoff-task-payload.md)。

[后续两项管理任务问题](docs/bugfix-handoff-admin-task-followup.md)也已修复：穿透探测仅缓存与已确认生效配置一致的结果，应用期间或跨越应用过程的结果被丢弃，出口 IP 缓存 5 分钟后失效；状态轮询会重试 JSON 503，每次状态请求有 10 秒超时，耗尽预算后恢复按钮并保留任务编号。此次配套更新 `ixr_apply.py`、`ixr_admin_apply.py`、`ixr_admin_xray.py` 及两份管理页 JS 后，先成功应用一次 Xray，再刷新页面进行穿透测试，以建立 `data/probe_runtime.json` 生效记录；无需数据库迁移。

## Runtime data that must not be committed

Do not commit users databases, password hashes, real runtime JSON files, UUIDs, tokens, generated Xray configs, production backups or logs. `.gitignore` keeps runtime JSON files out of Git except `*.example.json`.

## Development checks

```bash
find src/ixr-manager/public -name '*.php' -print0 | xargs -0 -n1 php -l
python3 -m py_compile src/ixr-manager/bin/*.py
```

## Current source baseline

Source code pulled from the synchronized DE/production IXR deployment. Backup archives are stored outside this repository on the MCP host desktop. This Git tree is sanitized for publication and review.
