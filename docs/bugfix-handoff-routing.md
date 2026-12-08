# IXR 待修复 Bug 交接：路由配置与旧节点编辑

本轮复查使用 `dan91ng/ixr` 的本地工作区 `C:\Users\win10\Documents\Codex\2026-11-30\za\work\ixr`，基线提交为 `c27580d`，包含工作区已有的未提交修复。下列 3 个问题均已用临时配置复现。配置生成使用项目代码，Xray 应用步骤通过测试替身模拟。

## 1. 删除失败后的回滚覆盖并发保存的路由（高）

- **代码位置**：[IX 管理端捕获异常后恢复文件快照](../src/ixr-manager/bin/ixr_admin_xray.py#L567)、[整份文件恢复](../src/ixr-manager/bin/ixr_admin_xray.py#L103)、[IXR 端口路由保存入口](../src/ixr-manager/public/admin.php#L499)。
- **复现步骤**：在同一个 IXR 端口下保存两条规则，分别指向 `Existing` 和 `Other`。删除 `Existing`。在第一次 `apply_xray()` 调用期间，用独立写入模拟另一个管理操作，将 `Other` 规则的域名从 `domain:before.test` 改为 `domain:updated.test`，并确认更新已经写入 `state.json`。然后让这次应用失败，让回滚后的恢复应用成功。
- **实际结果**：节点和原规则恢复，但 `Other` 规则的域名也被整个文件的旧快照还原成 `domain:before.test`。另一操作已落盘的修改丢失。
- **验收标准**：删除失败后，`Existing` 和它原有的引用恢复，同时保留另一操作已成功保存的值。回归用例应验证最终落盘的 `state.json` 以及恢复时生成的路由。如果采用统一写入锁，也要验证并发编辑在删除回滚结束后能正常保存并生效。

## 2. 删除与自动出口池同名的节点，会误删指向池的规则（高）

- **代码位置**：[新建节点只查重节点和 IX 线路](../src/ixr-manager/bin/ixr_admin_xray.py#L850)、[删除时按节点名清理引用](../src/ixr-manager/bin/ixr_admin_xray.py#L1015)、[配置生成时先查找同名智能池](../src/ixr-manager/bin/ixr_apply.py#L816)。
- **复现步骤**：建一个名为 `New` 的自动出口池，成员为 `Other`。添加一条以 `New` 为出口的 IXR 端口规则，例如 `domain:pool.test`，确认生成的规则使用池的 `balancerTag`。通过统一出口管理新建一个叫 `New` 的节点，再删除该节点。
- **实际结果**：创建和删除都返回成功。删除前，规则仍通过 `balancerTag` 使用自动池。删除后，自动池及成员还在，但端口规则从 `state.json` 和生成的配置中消失。
- **验收标准**：统一出口管理的新增、导入和改名入口都应阻止新节点名称与已有自动池名称重合。对于已存在的同名数据，删除该节点后，仍保留指向池的端口规则，并继续生成有效的池路由。

## 3. 名称含空格的旧节点无法编辑或改名（中）

- **代码位置**：[编辑节点时对旧名和新名使用新建规则校验](../src/ixr-manager/bin/ixr_admin_xray.py#L746)、[生成可路由的编码标签](../src/ixr-manager/bin/ixr_apply.py#L383)。
- **复现步骤**：在临时出口目录中放入旧节点 `Tokyo East`，让一条端口规则引用它，确认配置能正常生成。使用 `old_tag: Tokyo East` 提交编辑，先只修改远端地址，再单独尝试将节点名改成 `Tokyo-East`。
- **实际结果**：两次请求都在校验旧节点名时失败，错误为「标签只能包含字母、数字、下划线和中划线」。修改没有写入配置。
- **验收标准**：允许按原名称定位已存在的节点。只修改其他字段时应保留原名称并成功生成配置。显式改为合法新名称时，应更新原节点及其已有路由引用。新增名称和显式修改后的新名称仍使用现有命名校验。

## 回归验证

在仓库根目录执行 `python -B -m unittest discover -s tests -q`。交接前 47 项现有测试全部通过。可复用 [DocumentedAdminTests](../tests/test_ixr_documented_bugs.py#L147) 的临时配置和 Xray 配置生成夹具，为上面 3 个场景补充用例。
