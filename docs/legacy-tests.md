# 旧系统测试的去向

旧文件：`ixr/tests/test_ixr_regressions.py`。新文件都在 `tests/`。

| 旧测试 | 新测试 | 说明 |
|---|---|---|
| AccountingTests：缺少用户或方向、重启、未知进程、多次未知采样、手动改基线、失败回滚 | `test_traffic.py` 的 “ported” 部分 | 期望数值照搬；端口和线路两种授权都验证 |
| 结算解析：缺项与 0 的区别 | `test_traffic.py::test_parser_distinguishes_omission_from_measured_zero` | |
| 清零流量、额度耗尽 | `test_traffic.py::test_clearing_and_quota`，真实 Xray：`test_e2e.py::test_quota_from_traffic_to_block_and_back` | |
| 用户、授权、订阅 | `test_manage.py`、`test_auth.py`、`test_e2e.py` | 授权按差异更新，UUID 不变 |
| 路由规则、自动池、健康检查 | 待移植 | 随“路由和节点”一步完成 |
| PHP 页面请求测试 | 不移植 | 页面已重写，由 `test_pages.py` 在真实浏览器里覆盖，接口由 `test_auth.py`、`test_manage.py` 覆盖 |
