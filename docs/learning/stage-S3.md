# S3：安全、恢复与审计

## 本轮范围

本轮核对 checkpoint 恢复时旧测试结果的有效性。Agent 只有在恢复仓库工作区 SHA-256 与保存值相同后，才可复用旧测试结果。缺少哈希或哈希不匹配时，必须清除旧结果并重新测试。

## 实现与证据

- `codepilot/agent.py` 在恢复 `last_test` 后比较 `workspace_state_sha256`。缺少值时记录 `workspace_state_unknown`；不匹配时记录 `workspace_state_changed`；两种情况都丢弃旧测试结果。
- `tests/test_agent.py::test_resume_retests_successful_checkpoint_when_workspace_is_unverified` 现覆盖三态：无哈希和不匹配哈希均重新测试；匹配哈希不重复测试。
- 三种情况均使用临时合成仓库、脚本模型与 StubTools。未启动真实模型或容器。
- 定向命令：`python -m pytest tests/test_agent.py -k 'resume_retests_successful_checkpoint_when_workspace_is_unverified' -q`，**3 passed, 56 deselected**。

## 失败路径与边界

- 无哈希：旧测试结果作废，重新测试；trace 原因 `workspace_state_unknown`。
- 哈希不匹配：旧测试结果作废，重新测试；trace 原因 `workspace_state_changed`。
- 哈希匹配：复用旧测试结果，不触发测试工具。
- 该回归验证 Agent 内存恢复路径；未验证进程崩溃后的真实磁盘 checkpoint、第三方 checkpoint 存储或恶意存储篡改。

## 阶段矩阵

- 已证：路径穿越/敏感文件拒绝、符号链接别名过滤、超时清理保留原错误、审批拒绝/过期/重放、trace 敏感字段脱敏、恢复后测试状态按工作区哈希失效。
- 未证：独立外部安全审计、生产 OTLP 部署、真实跨进程 checkpoint 存储恢复。
- CP-2 阻塞保留：5 个 Docker 镜像缺失；原始 SWE-bench 数据、完整可见测试节点来源、历史运行参数和完整 run manifest 未核证。H2 strict 仍为 0/4，H3 配对仍无效；本轮未运行 CP-2 基准。

## 小实验

改 `tests/test_agent.py` 中恢复测试：在生成 checkpoint 后只改 `app.py` 的一个字符。运行上述定向命令，确认 Agent 再调用一次 `run_tests`，并记录 `workspace_state_changed`。再恢复文件内容，确认哈希匹配时不重复调用测试。

## 面试追问

1. 为什么恢复 checkpoint 不能直接沿用测试通过？因为测试结论只对生成它的工作区版本成立。
2. 为什么保存工作区哈希？它将测试证据绑定到源码状态，并能检测恢复期间的改动。
3. 哈希匹配是否证明 checkpoint 存储可信？不证明。它只验证当前工作区与存储的哈希相同；存储真实性仍需单独保证。
