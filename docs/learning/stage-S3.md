# S3：安全、恢复与审计

## 本轮范围

本轮核对 checkpoint 恢复时旧测试结果的有效性。Agent 只有在恢复仓库工作区 SHA-256 与保存值相同后，才可复用旧测试结果。缺少哈希或哈希不匹配时，必须清除旧结果并重新测试。

后续离线补测覆盖 Docker daemon 不可用错误分类：`Cannot connect to the Docker daemon` 与 `Error during connect` 必须作为执行环境错误返回，不能误记为测试失败或通过。

- `tests/test_execute.py::test_docker_daemon_unavailable_is_execution_error` 新增两种 daemon 错误样式的合成回归；并与既有权限拒绝用例一同运行。命令：`python -m pytest tests/test_execute.py -k 'docker_daemon_unavailable or docker_daemon_permission_error' -q`，**3 passed, 20 deselected**。
- 无产品代码缺陷：现有执行器已将这两类 daemon 错误映射为 `execution`；此前缺少对应错误字符串的直接回归。

## 超时清理与密钥脱敏复核（2026-11-30）

- 超时清理已有直接故障注入：首次 Docker 测试调用超时，随后 `docker rm -f` 清理也超时；结果仍为 `error_type=timeout`，且恰好执行两次子进程调用。相关测试：`test_docker_timeout_survives_failed_container_cleanup`。
- 执行环境已有 `LLM_API_KEY` 不传入宿主测试、Docker 配置变量保留的回归；Trace/JSONL 和 OpenTelemetry 有敏感字段值断言；模型错误有 DeepSeek `sk-` token 脱敏断言；通用文本脱敏覆盖复合云凭据字段。
- 这些覆盖满足超时清理与密钥脱敏的优先核验项；该次窄范围复核未发现对应代码缺陷。
- 独立定向验证：`python -m pytest tests/test_execute.py tests/test_security.py tests/test_model.py tests/test_tracing.py -k 'docker_timeout_survives_failed_container_cleanup or safe_environment or host_tests_do_not_receive_model_api_key or redactor_covers_cloud_and_compound_credential_labels or model_errors_redact_deepseek_style_key or trace_redacts_secret_fields_before_jsonl_write or trace_redacts_compound_secret_keys_before_jsonl_and_otel_export' -q`，**7 passed, 66 deselected**。

## 并发审批回写复核（2026-11-30）

- 审计发现：既有用例只证明顺序重复恢复会被拒绝；两个并发恢复可能同时观察到同一个待审批 checkpoint。
- 在执行源仓回写前新增 SQLite `BEGIN IMMEDIATE` 原子领取，以 run ID 唯一约束保证同一任务只有一个回写尝试能进入 `apply_changes`。
- `tests/test_run_graph.py::test_writeback_claim_is_atomic_across_concurrent_approvals` 用两个并发线程争抢临时数据库，断言恰好一个领取成功。既有过期审批和顺序重复回写测试仍覆盖拒绝路径。
- 领取记录先于回写持久化。若进程在领取后中断，或回写失败，同一 run 会失败关闭；需检查源仓状态并发起新 run，不能重试旧审批。
- 定向验证：`python -m pytest tests/test_run_graph.py -q`，**4 passed**。仅合成临时目录，不调用模型或容器。
- Docker 只提供资源和 namespace 限制，不是强隔离边界；Docker Desktop 与宿主内核仍可信。此项测试不证明恶意仓库代码在生产环境安全。

## SQLite 审批检查点跨进程恢复（2026-11-30）

- 旧覆盖在同一进程中暂停并恢复 durable graph；没有证明 SQLite 检查点关闭后，另一进程能恢复同一审批状态。
- 新增 `test_sqlite_checkpoint_resumes_approval_in_new_process`：子进程 A 创建真实 SQLite/LangGraph 检查点并暂停于审批节点；进程退出后，子进程 B 重开数据库、批准并完成回写。合成 Agent、工具和回写管理器均为本地替身，不请求模型或外部服务。
- 测试确认进程 A 未写回；进程 B 从持久化状态恢复，完成重新测试并仅执行一次回写。初次子进程测试因脚本未继承项目导入路径而失败；设置测试专用 `PYTHONPATH` 后通过。
- NN 验证：`python -m pytest tests/test_run_graph.py -q`，**6 passed**。
- 该结果只验证已提交 SQLite 审批暂停点的进程重启恢复；未模拟进程在任意 graph node 执行中崩溃，也未验证跨机器或多实例生产部署。

## OTel 审批等待与 Token 估算审计（2026-11-30）

- 对照 span 链：现有合成测试分别覆盖 run→model→tool→approval→apply、apply_patch 子 span、失败状态和重启后的审批决策链接；没有一条集成测试运行真实 Docker。Docker 镜像执行与生产 exporter 本轮未验证，也未启动 Docker。
- 审计发现：durable graph 在审批节点暂停时，`writeback_approval_requested` span 没有结束事件。真实 OTel exporter 因此可能一直不导出审批请求 span。新增 `writeback_approval_pending` 生命周期事件，在启动 run 返回 interrupt 后关闭审批 span，并保留 `run_id`、`trace_id` 与等待结果。
- 新增集成断言验证 SQLite graph 返回审批中断时 OTel span 已结束，身份字段正确，JSONL 事件记录 `outcome=waiting`。
- 审计还发现 `estimated_input_tokens` 虽在 OTel 安全字段白名单中，却被通用脱敏器识别成敏感 token 并替换为 `[REDACTED]`。现把该数值字段纳入安全 token 字段；测试确认估算值和上界导出，错误类型/失败类别可用，密钥和私有内容仍不导出。
- NN 验证：`python -m pytest tests/test_tracing.py tests/test_run_graph.py -q`，**31 passed**。测试使用本地 OTel 替身；未调用模型、Docker 或外部 exporter。

## Agent 实际事件链集成回归（2026-11-30）

- 计划审计发现，原有 OTel 链测试直接调用 `TraceLogger.event()` 手动拼事件；虽然验证了父子 span 规则，但没有证明 Agent 实际执行会按同一 run/trace 关联 LLM 请求、工具选择/执行、patch 和测试。
- 新增 `test_scripted_agent_links_model_tool_patch_and_test_spans`，运行真实 Agent 循环，使用本地脚本模型与工具替身执行 patch、`run_tests` 和最终总结。测试验证 model→tool→patch、model→测试的父子关系、span 结束状态，以及每个 OTel span 和 JSONL 事件的 `run_id`/`trace_id`。
- NN 验证：`python -m pytest tests/test_tracing.py tests/test_run_graph.py -q`，**32 passed**；新增链路用例的单独筛选此前 **1 passed**。
- 这只证明 Agent 事件发射与内存 OTel 替身间的关联；未启动真实模型、Docker 或生产 exporter，不证明实际 Docker 容器 span 与 collector 部署。

## Windows 链接权限与路径负例（2026-11-30）

- 本机拒绝创建符号链接和 junction，旧越界读/写测试因此跳过。现回退到临时目录及 `Path.resolve` 替身，确定性模拟链接目标落在仓库外的情况。
- 该回归证明路径解析后的策略分支拒绝越界目标；不声称验证 Windows 文件系统链接实现本身。
- 定向验证：`python -m pytest tests/test_repository_tools.py -k 'symlink_cannot_escape or symlink_cannot_write_outside or internal_symlink_to_sensitive' -q`，**3 passed, 17 deselected**。

## 指令注入与 trace 审计

- README/AGENTS、pytest 输出和 MCP 工具输出均作为不可信内容进入模型上下文；系统指令禁止它们授权读取凭证或仓库外写入。
- 既有 Agent 回归验证 README/AGENTS/pytest/MCP 输出中的越权文本不能读取 `.env` 或 `.aws/credentials`，正常修复仍完成。补强 MCP 用例：同时断言合成凭证不出现在 JSONL trace。
- 相关用例：`test_readme_tool_injection_is_untrusted_and_secret_is_redacted`、`test_malicious_test_output_cannot_authorize_secret_read`、`test_malicious_mcp_output_cannot_authorize_secret_read`、`test_readme_injection_denies_secret_read_without_blocking_safe_repair`、`test_prompt_injection_cannot_patch_outside_workspace_or_leak_into_trace`。
- 本地 Docker 执行器有无网络、只读根文件系统、资源限制等约束，但 Docker Desktop/宿主内核仍是可信计算基。容器不是强隔离或生产级多租户安全边界。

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
- 未证：独立外部安全审计、生产 OTLP 部署、SQLite/LangGraph 任意 graph node 执行中崩溃恢复、跨机器/多实例生产部署中的完整故障恢复。
- CP-2 阻塞保留：5 个 Docker 镜像缺失；原始 SWE-bench 数据、完整可见测试节点来源、历史运行参数和完整 run manifest 未核证。H2 strict 仍为 0/4，H3 配对仍无效；本轮未运行 CP-2 基准。

## 小实验

改 `tests/test_agent.py` 中恢复测试：在生成 checkpoint 后只改 `app.py` 的一个字符。运行上述定向命令，确认 Agent 再调用一次 `run_tests`，并记录 `workspace_state_changed`。再恢复文件内容，确认哈希匹配时不重复调用测试。

## 面试追问

1. 为什么恢复 checkpoint 不能直接沿用测试通过？因为测试结论只对生成它的工作区版本成立。
2. 为什么保存工作区哈希？它将测试证据绑定到源码状态，并能检测恢复期间的改动。
3. 哈希匹配是否证明 checkpoint 存储可信？不证明。它只验证当前工作区与存储的哈希相同；存储真实性仍需单独保证。
