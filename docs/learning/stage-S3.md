# S3：安全、恢复与审计

## 本轮范围

本轮核对 checkpoint 恢复时旧测试结果的有效性。Agent 只有在恢复仓库工作区 SHA-256 与保存值相同后，才可复用旧测试结果。缺少哈希或哈希不匹配时，必须清除旧结果并重新测试。

后续离线补测覆盖 Docker daemon 不可用错误分类：`Cannot connect to the Docker daemon` 与 `Error during connect` 必须作为执行环境错误返回，不能误记为测试失败或通过。

- `tests/test_execute.py::test_docker_daemon_unavailable_is_execution_error` 新增两种 daemon 错误样式的合成回归；并与既有权限拒绝用例一同运行。命令：`python -m pytest tests/test_execute.py -k 'docker_daemon_unavailable or docker_daemon_permission_error' -q`，**3 passed, 20 deselected**。
- 无产品代码缺陷：现有执行器已将这两类 daemon 错误映射为 `execution`；此前缺少对应错误字符串的直接回归。

## 超时清理与密钥脱敏复核（2026-11-30）

- 超时清理已有直接故障注入：首次 Docker 测试调用超时，随后 `docker rm -f` 清理也超时；结果仍为 `error_type=timeout`，且恰好执行两次子进程调用。相关测试：`test_docker_timeout_survives_failed_container_cleanup`。
- 执行环境已有 `LLM_API_KEY` 不传入宿主测试、Docker 配置变量保留的回归；Trace/JSONL 和 OpenTelemetry 有敏感字段值断言；模型错误有 DeepSeek `sk-` token 脱敏断言；通用文本脱敏覆盖复合云凭据字段。
- 这些覆盖已满足本轮优先核验项，没有重复添加同类测试。当前发现无可复现代码缺陷。
- 独立定向验证：`python -m pytest tests/test_execute.py tests/test_security.py tests/test_model.py tests/test_tracing.py -k 'docker_timeout_survives_failed_container_cleanup or safe_environment or host_tests_do_not_receive_model_api_key or redactor_covers_cloud_and_compound_credential_labels or model_errors_redact_deepseek_style_key or trace_redacts_secret_fields_before_jsonl_write or trace_redacts_compound_secret_keys_before_jsonl_and_otel_export' -q`，**7 passed, 66 deselected**。

## 实现与证据

- `codepilot/agent.py` 在恢复 `last_test` 后比较 `workspace_state_sha256`。缺少值时记录 `workspace_state_unknown`；不匹配时记录 `workspace_state_changed`；两种情况都丢弃旧测试结果。
- `tests/test_agent.py::test_resume_retests_successful_checkpoint_when_workspace_is_unverified` 现覆盖三态：无哈希和不匹配哈希均重新测试；匹配哈希不重复测试。
- 三种情况均使用临时合成仓库、脚本模型与 StubTools。未启动真实模型或容器。
- 定向命令：`python -m pytest tests/test_agent.py -k 'resume_retests_successful_checkpoint_when_workspace_is_unverified' -q`，**3 passed, 56 deselected**。
- 新增跨进程文件恢复回归：进程 A 将成功测试 checkpoint 写入临时 JSON 后退出；进程 B 从文件读取并恢复。工作区变化或哈希缺失时，进程 B 记录失效原因并再次调用测试。命令：`python -m pytest tests/test_agent.py -k 'checkpoint_file_restarts_in_new_process_and_retests' -q`，**2 passed, 59 deselected**。
- 子进程测试初次失败两次：先因工作目录未加入 `PYTHONPATH` 无法导入项目；修正后又因新建 Task 的 ID 与 checkpoint 不同而按设计拒绝恢复。测试现从 checkpoint 恢复原 Task，再次通过。

## 失败路径与边界

- 无哈希：旧测试结果作废，重新测试；trace 原因 `workspace_state_unknown`。
- 哈希不匹配：旧测试结果作废，重新测试；trace 原因 `workspace_state_changed`。
- 哈希匹配：复用旧测试结果，不触发测试工具。
- 该回归验证跨进程 JSON checkpoint 与 Agent 恢复路径；未验证 SQLite/LangGraph 中断节点的真实崩溃恢复或恶意存储篡改。

## 阶段矩阵

- 已证：路径穿越/敏感文件拒绝、符号链接别名过滤、超时清理保留原错误、审批拒绝/过期/重放、trace 敏感字段脱敏、恢复后测试状态按工作区哈希失效。
- 未证：独立外部安全审计、生产 OTLP 部署、SQLite/LangGraph 中断节点的真实崩溃恢复。
- CP-2 阻塞保留：5 个 Docker 镜像缺失；原始 SWE-bench 数据、完整可见测试节点来源、历史运行参数和完整 run manifest 未核证。H2 strict 仍为 0/4，H3 配对仍无效；本轮未运行 CP-2 基准。

## 小实验

改 `tests/test_agent.py` 中恢复测试：在生成 checkpoint 后只改 `app.py` 的一个字符。运行上述定向命令，确认 Agent 再调用一次 `run_tests`，并记录 `workspace_state_changed`。再恢复文件内容，确认哈希匹配时不重复调用测试。

## 面试追问

1. 为什么恢复 checkpoint 不能直接沿用测试通过？因为测试结论只对生成它的工作区版本成立。
2. 为什么保存工作区哈希？它将测试证据绑定到源码状态，并能检测恢复期间的改动。
3. 哈希匹配是否证明 checkpoint 存储可信？不证明。它只验证当前工作区与存储的哈希相同；存储真实性仍需单独保证。
