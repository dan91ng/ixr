# 统一出口管理提交任务时报「任务参数格式错误」

2026-12-01 · 已修复，本地回归通过；目标机真实任务完成验收待执行

## 影响与复现

1. 登录 IXR 管理后台，进入「统一出口管理」，点击「穿透测速」。
2. 页面提示「任务参数格式错误」，穿透探测任务未入队。
3. 在测试环境点击同页的「应用 Xray」，可复现同一报错。两个按钮都发送不带请求体的 POST。 [穿透测速入口](../src/ixr-manager/public/assets/ix-admin.js#L579) · [应用 Xray 入口](../src/ixr-manager/public/assets/ix-admin.js#L564)

## 根因

PHP 接口将空请求体回退为 PHP 空数组 `[]`，然后将其作为 `submit_task` 的 `payload`。`json_encode` 把该值序列化为 JSON 数组 `[]`。Python 解码后得到 `list`，而提交入口要求 `payload` 为 `dict`，所以在调用 `JobQueue.submit()` 之前就抛出异常。 [PHP 请求体解析](../src/ixr-manager/public/lib/ix_admin_xray.php#L46) · [PHP 任务提交](../src/ixr-manager/public/lib/ix_admin_xray.php#L69) · [Python 参数校验](../src/ixr-manager/bin/ixr_admin_xray.py#L1355)

本地验证运行了实际 PHP 接口处理函数，捕获它传给后端的原始 JSON，再交给实际 Python 入口。两项操作的 `payload` 均为 `[]`，都返回了原报错。临时副本将 `payload` 转为 `(object)$input` 后，PHP 输出 `{}`，`test_node_ips` 成功进入 `probe` 队列，`restart_service` 成功进入 `config` 队列。验证范围到任务入队，后台进程启动使用测试替身。 [PHP 测试入口](../tests/php_user_performance.php#L16)

## 修复与验收

建议在 PHP 调用 `submit_task` 时统一将 `payload` 序列化为 JSON 对象，例如传入 `'payload' => (object)$input`。Python 保持对象校验。

- 两个按钮用有效 CSRF 令牌提交空请求体时，PHP 输出 `payload: {}`，接口返回 HTTP 202 和 `task_id`，任务可查询并进入对应队列。
- 带字段的任务仍按 JSON 对象传递原有字段和值。无效 CSRF 请求仍返回 HTTP 403。
- 回归测试读取 PHP 写给后台进程的原始 JSON，再交给 Python 提交入口。现有 PHP 测试替身直接返回「已受理」，单独检查它的响应无法验证跨语言参数类型。 [现有测试替身](../tests/php_user_performance.php#L16)
- 在目标测试机验证「穿透测速」任务完成后显示探测结果，并确认「应用 Xray」可以完成配置应用。

## 修复结果（2026-12-01）

- PHP 提交 `submit_task` 时使用 `'payload' => (object)$input`，空请求体与显式 `{}` 都输出 JSON 对象 `{}`。Python 保留原有对象类型校验。
- 新增 `PhpTaskPayloadTests` 的 5 项回归。修复前，从实际 PHP 处理器捕获的原始 JSON 交给 Python `main()` 后，两项无请求体操作与显式 `{}` 均复现「任务参数格式错误」；修复后均成功入队。
- 测试从 `helper-request.json` 读取 PHP 实际写给后端的原始 JSON，直接作为 Python 入口的 stdin，使用真实 `JobQueue.submit()` 写入临时任务文件，再查询任务状态。`test_node_ips` 进入 `probe` 队列，`restart_service` 进入 `config` 队列，状态为 `queued`，保存参数为 `{}`。
- 实际 PHP 处理器返回 HTTP 202 和任务编号；带字段的地址和节点任务保留原字段、中文、整数、布尔值、空值及列表。无效 CSRF 返回 HTTP 403，不调用后端、不创建任务；直接给 Python 提交数组等非对象参数仍被拒绝。
- 完整套件 113 项通过，无跳过；16 个 Python 文件、15 个 PHP 文件语法检查及 `git diff --check` 通过。PHP 测试替换特权进程调用并捕获输入，随后单独执行真实 Python 提交入口；工作进程启动与 POSIX 队列锁使用测试替身。尚未在目标机启动真实探测或应用 Xray。

本次运行时修复仅涉及 `src/ixr-manager/public/lib/ix_admin_xray.php`。已有响应速度优化的实例更新此文件后即可修正提交格式，无需修改任务目录、用户数据或数据库结构。目标机仍按上方验收要求确认两个任务实际完成。
