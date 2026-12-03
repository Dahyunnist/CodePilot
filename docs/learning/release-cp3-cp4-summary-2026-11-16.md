# CP-3/CP-4 净发布候选摘要（2026-11-16）

## 候选边界

本分支是已发布项目历史上的快进候选，不是新的 orphan root。当前树按 allowlist 保留 `codepilot/` 运行源码、项目依赖与 Docker 配置、README、安全/架构说明、CP-3/CP-4 离线测试、Skill 确定性 fixture，以及发布历史扫描器。删除文件仍可能存在于祖先提交中；本分支没有清理或改写历史对象。

以上边界只描述当前树，不能视作历史脱敏保证。本轮不读取、不运行或导出隐藏题、gold、账单 CSV、密钥或私人数据；也不改写已发布分支。

## CP-3：安全与可观测性

- Trace 事件固定携带 logger 的 `run_id`、`trace_id`、事件时间和事件步数；调用者额外字段不能覆盖这些标识。
- 模型、工具、补丁与审批事件按父 span 关联。Trace 省略源码、补丁正文、命令输出和密钥值。
- OpenTelemetry span 只接受明确允许的运行元数据；任务说明、指令和测试命令不写入 JSONL，也不导出到 span 属性。
- 敏感字段名先归一化后检查，可拦截带 provider 前缀、下划线、短横线或驼峰写法的 API key、token、secret 等字段；token 用量字段保留。
- 路径策略拒绝仓库外路径和敏感文件；工具调用参数由 schema 校验。
- 文件列表、搜索回退与 Python AST 索引同时检查符号链接解析后的目标；指向仓库内敏感/内部路径的别名不再显示或读取。
- 集成回归让失败测试输出携带读取 `.env` 的恶意指令；Agent 拒绝读取后仍完成安全补丁和测试。
- MCP 适配器与 Hybrid 工具桥的离线回归注入恶意 `repo_read` 响应；Agent 拒绝读取 `.env`，仍完成本地补丁和测试。响应由本地替身提供，不启动外部 MCP 服务。
- Trace 身份负例回归验证伪造元数据不能改写真实 run/trace 身份。
- 回写安全复核发现补丁在最后一次哈希复核后、`apply_changes()` 前仍可被并发改写。现由审批流程把已验证 SHA 传入 `WorkspaceManager.apply_changes()`；回写层对即将应用的确切补丁字节再次核对 SHA，不匹配则拒绝。
- `WorkspaceManager.apply_changes()` 也核对源仓的当前解析路径仍等于准备工作区时保存的绝对路径；若源仓路径被链接重定向到另一干净且 HEAD 相同的仓库，回写会拒绝。
- 生产 OTLP Collector 接入与独立安全审计仍未完成。

## CP-4：Skill 约束

- Skill 定义输入契约、允许工具、预算和退出条件。
- Skill 工具白名单在模型可见工具和 Agent 执行层分别校验。
- 持久化 Agent 恢复会校验完整任务配置；Skill、仓库、测试命令或预算变化时拒绝恢复，防止同一 task ID 改变工具权限或资源上限。
- 离线消融只用固定的普通 fixture 投影约束；`model_calls=0`，不代表模型效果比较。
- 因而 CP-4 的离线约束/回归范围可验收；真实仓库修复效果和 Skill 收益未由此验收。

## 验证与限制

此前摘要记录的完整离线回归为 201 项通过、2 项因 Windows junction 权限跳过；本轮未重跑全套。此次 Trace/安全、README/AGENTS/pytest 与 MCP 输出注入、路径/链接和审批恢复定向回归为 18 项通过。前一轮 Trace/Skill 回归为 49 项通过。为遵守不读取隐藏评测数据的要求，本轮不运行 Docker baseline、模型请求或外部遥测。

项目当前没有 `LICENSE` 文件或项目级许可声明；本候选不自行选择许可。发布及第三方复用前需要所有者确定许可。

CP-2 仍被项目级用量、余额和预算证据阻断；本候选没有放宽该门禁。由于快进候选继承现有公开历史，当前树清理不等于历史脱敏；历史对象风险仍待单独处理。

## CP-3 回写竞争窗口回归（2026-11-30）

用合成 Git 源仓、隔离工作区和 scripted Agent 复现：审批补丁完成恢复测试及哈希复核后，在原子回写领取点模拟竞争窗口中的工作区改写；旧流程仍把未批准的新补丁写回源仓。修复后，`WorkspaceManager.apply_changes()` 必须接收预期补丁 SHA，并在读取待应用补丁后、`git apply --check` 前核对确切字节。SHA 不一致会失败关闭，源仓保留基线。

回归：`tests/test_run_graph.py tests/test_workspace.py::test_workspace_applies_patch_to_unchanged_source_once` **6 passed**。新负例在修复前以 `delivery=applied` 失败，修复后为 `delivery=rejected`，源文件不变。只用合成仓库和 scripted 测试工具；无真实模型调用、无 Docker 运行。该回归覆盖本地竞争窗口，不等于多进程文件系统锁或生产安全审计。

CP-3 相关离线回归：`tests/test_agent.py tests/test_execute.py tests/test_repository_tools.py tests/test_run_graph.py tests/test_security.py tests/test_tracing.py` **151 passed**。受限进程环境下，CLI 外部仓库写回筛选因 Windows Git 子进程启动失败而未能验证；随后在 Windows 主机权限下重跑三项 CLI 写回测试，**3 passed、14 deselected，退出码 0**。覆盖成功回写、等待审批时补丁变更拒绝、审批恢复后重新测试。故 CLI 写回链路已有这三项宿主端到端证据；受限环境错误保留为环境限制，不再记作未验收。更广的 CLI 测试运行还发现一个既有脚本 Skill fixture tree SHA 不匹配；未改 fixture，也未把这类失败算作通过。

## CP-3 源仓路径重定向负例（2026-11-30）

审批等待期间若源仓路径被链接重定向到另一份 HEAD 相同、工作区干净的仓库，旧逻辑会跟随 `resolve()` 并把补丁写进错误目录。新增合成回归：两个独立临时仓库有相同基线；测试替换 `Path.resolve()` 结果来模拟源仓链接重定向。初次运行以 `Failed: DID NOT RAISE WorkspaceError` 复现代码缺口，不是 Windows 链接创建权限失败。修复后，回写检查解析后的源路径与保存路径，不一致就拒绝；两个源仓都保持基线。

此回归不创建真实 symlink 或 junction，因此只验证解析路径防护分支，不声称验证 Windows 文件系统链接行为。NN 定向测试：两个工作区写回用例 **2 passed**；`tests/test_run_graph.py` **5 passed**。未调用模型或 Docker。

## CP-4 恢复时 Skill 策略绑定（2026-11-30）

发现 Agent 恢复只比对 `task_id`。持久化任务若使用 `api-contract-check`，调用者可用同一 ID、移除 Skill 的新 `Task` 恢复；旧逻辑不会在请求模型前拒绝，因而可能扩大工具集与预算。现要求恢复时持久化 `Task` 与传入配置完整相等；Skill、仓库、测试命令或预算变化即失败关闭。

合成测试先以 `Failed: DID NOT RAISE ValueError` 复现；修复后确认变更 Skill 的恢复在模型请求和工具执行前被拒绝。NN 测试：`tests/test_skills.py tests/test_skill_ablation.py` **12 passed**；`tests/test_agent.py -k resume` **6 passed, 59 deselected**。不调用真实模型或 Docker。

提交 `e1ac3b4b5d8793dae5d139ddb1de9714c1036116` 已快进推送到 `release/cp3-cp4-safe-20261116`；主线程以 `git ls-remote` 核验远端 SHA 一致，工作树干净。

## CP-4 完成检查点配置校验（2026-11-30）

发现完成状态的检查点会在任务配置核对前直接返回保存结果。同一 `task_id` 若更换需求，仍会拿到旧任务结果。现完成检查点也先校验持久化 `Task`；配置变更时拒绝恢复。新增合成回归验证需求变化在返回旧结果前失败关闭，未调用模型或工具。

NN 定向验证：`tests/test_skills.py tests/test_agent.py -k "resume or completed_checkpoint"` **8 passed, 69 deselected**。默认 Anaconda Python 因缺少 `openai` 依赖收集失败；未调用模型或 Docker。

## CP-1 / CP-2 离线复核（2026-11-16）

- CP-1 上下文预算：现有 `tests/test_agent.py` 覆盖仓库规模预算、上下文窗口、提示装载、观察截断、重复证据压缩、预算预留和预算停止；本轮在 `tests/test_repository_tools.py` 新增 AST 索引内容变更失效回归，确认同版本复用缓存、源码变化后 revision 与符号索引更新。
- 定向验证：NN Conda 环境运行 `python -m pytest tests/test_repository_tools.py tests/test_agent.py -q`，**76 passed, 2 skipped**。两项跳过均因 Windows junction 创建权限不足。
- 默认 `python` 指向 Anaconda base 环境，缺少 `openai` 包，测试收集失败；改用项目 NN 环境后通过。未发起模型请求。
- 这些离线测试证明预算/缓存规则的代码行为，不证明上下文选择提升真实模型修复成功率或效率。CP-1 的有效真实模型配对仍缺失。
- CP-2 冻结清单、SWE-bench 物化器和 `live_runner` 在当前 CP-3/CP-4 安全发布树均不存在；因此本轮不能从该树复现冻结任务或复核 CP-2 manifest。上游计划报告保留 H2 strict 0/4、H3 配对无效的结论；不重跑已付费模型任务，不读取隐藏/gold 数据。
- CP-2 未覆盖：冻结任务 materialization、镜像/基线可复现性、manifest 哈希稳定性、配对重放及 strict 模型验收。需在包含相应公开 harness 的已授权分支另行核验，不能将缺少代码记作通过。
- 首次用默认 Python 的测试收集失败，原因是 `ModuleNotFoundError: No module named 'openai'`；NN Conda 环境复跑通过。此环境差异保留为失败记录。
