# IXR 待修复 Bug 交接（2026-11-30）

仓库 `dan91ng/ixr`，本地目录 `C:\Users\win10\Documents\Codex\2026-11-30\za\work\ixr`。审查对象为 `main` 基线 `c27580d` 加当前工作区修改。工作区已有前几轮的未提交修复和测试，请在这份代码上继续修复。

本轮确认以下 4 个问题。复现使用临时 JSON、临时 SQLite 和项目实际的配置生成逻辑，Xray 应用步骤通过测试替身模拟。

## 1. 删除失败时整库回滚覆盖其他操作已提交的数据（高）

- **代码位置**：[整库备份和恢复](../src/ixr-manager/bin/ixr_admin_xray.py#L112)、[数据库变更和应用失败处理](../src/ixr-manager/bin/ixr_admin_xray.py#L553)。正常业务也会写入用户线路表，例如[流量统计更新](../src/ixr-manager/bin/ixr_usage_stats.py#L180)。
- **复现**：在临时 `users.db` 中插入 `Existing`、`Other` 两条有效线路记录。删除 `Existing`，在首次 `apply_xray()` 内通过另一个 SQLite 连接修改 `Other.updated_at` 并提交，确认它可被另一连接读到，再让这次应用失败。允许回滚后的恢复应用成功。
- **实际结果**：`Existing` 恢复为有效，`Other.updated_at` 也被还原为快照里的值，已提交的更新被抹掉。
- **验收标准**：删除失败后恢复这次删除造成的变更，并保留 `Other` 已提交的更新。删除成功时仍正确停用目标线路的授权。

## 2. 删除节点会误清理名称与其出口标签重合的节点引用（高）

- **代码位置**：[删除节点时的引用清理](../src/ixr-manager/bin/ixr_admin_xray.py#L995)、[按名称清理端口规则和池成员](../src/ixr-manager/bin/ixr_admin_xray.py#L459)。
- **复现**：建两个节点，名称分别为 `Existing` 和 `via-Existing`，各自的出口标签分别为 `via-Existing` 和 `via-via-Existing`。让一条 IXR 端口规则按名称引用第二个节点，并让自定义智能池同时包含两个节点。生成一次配置，再删除 `Existing`。
- **实际结果**：删除返回成功，第二个节点仍在，但它的端口规则也被删掉，智能池成员变成空列表。
- **验收标准**：仅清理指向 `Existing` 的引用。第二个节点的端口规则仍能生成配置，自定义智能池保留 `via-Existing`。

## 3. 删除节点会让旧 IX 全局规则悬空或改投另一出口（高）

- **代码位置**：[删除节点流程](../src/ixr-manager/bin/ixr_admin_xray.py#L956)、[旧 IX 全局规则生成流程](../src/ixr-manager/bin/ixr_apply.py#L310)、[出口标签和节点名解析](../src/ixr-manager/bin/ixr_apply.py#L181)。
- **复现 A**：节点为 `Existing` 和 `Other`，在旧 IX 的 `global_rules` 中添加一条指向 `via-Existing` 的 443 端口规则。先生成配置确认规则有效，再删除 `Existing`。
- **复现 B**：把场景 A 的第二个节点换成名为 `via-Existing`、出口标签为 `via-via-Existing` 的节点。确认删除前该规则指向 `via-Existing`，再删除 `Existing`。
- **实际结果**：场景 A 报 `IX 线路 via-Existing 在 Xray 出口目录中不存在` 并回滚。场景 B 返回成功，但同一条规则改用 `via-via-Existing` 出口。
- **验收标准**：删除前根据原配置解析旧规则的实际目标，只清理指向被删节点的规则。两种场景都能生成有效配置，其他节点及内置出口的规则保留。覆盖旧规则按节点名和按出口标签引用两种情况。

## 4. 同一旧 IX 用户可重复绑定，保存成功后仍生成冲突规则（中）

- **代码位置**：[绑定保存](../src/ixr-manager/bin/ixr_admin_xray.py#L856)、[旧 IX 用户规则生成](../src/ixr-manager/bin/ixr_apply.py#L292)、[页面重复绑定提示](../src/ixr-manager/public/ix-admin.php#L667)。
- **复现**：建立两条旧 IX 线路，先把模拟用户 `fixture@example.test` 绑定到 `Existing`，再通过绑定接口把同一用户选给 `Other`。
- **实际结果**：第二次绑定返回成功，生成两条具有相同 `user` 和 `inboundTag` 的规则，顺序为 `via-Existing`、`via-Other`。页面会提示已绑定其他节点。
- **验收标准**：在后端保证同一共享入口上的旧 IX 用户只有一条生效线路。保留当前显式解绑交互时，对重复绑定返回明确错误并保留原绑定。页面反馈、保存数据和生成配置应一致。

## 回归验证

- 在仓库根目录运行 `python -B -m unittest discover -s tests -q`。交接前 34 项现有测试通过。
- 可复用 [DocumentedAdminTests](../tests/test_ixr_documented_bugs.py#L146) 的临时文件夹和配置生成夹具，为上述场景增加回归用例。第 1 项用独立 SQLite 连接提交写入，第 2 至 4 项核对生成的路由和保存后的配置。
