# S4：评测与结果隔离（首个离线交付）

## 计划与候选分支核对

| S4 验收项 | 候选分支证据 | 状态 |
|---|---|---|
| 冻结任务定义与 SHA | `evals/skills/paired-smoke.json` 记录 2 个 fixture 的 metadata、仓库树、可见/隐藏测试哈希 | 部分具备；现有测试只检查 fixture 哈希长度，没有重算全部输入哈希 |
| strict 评分门槛 | 原候选没有统一汇总器 | 本轮新增 `evals/scoring.py` |
| oracle/mock 与真实模型隔离 | Skill 消融标记 `model_calls=0`；没有统一评分契约 | 本轮新增来源隔离与回归 |
| 对照/消融 | Skill 工具选择是确定性 fixture，不是模型 A/B | 已如实区分；配对一致性校验已加入 |
| 失败样本与总体报告 | 原候选没有 CP-4 通用严格评分/失败归因格式 | 本轮新增按真实模型失败类型汇总 |
| 真实模型成功率 | 当前安全分支没有可核验 live run 数据 | 未测；不填造结果 |

CP-2 既有 H2 strict **0/4**、H3 配对无效属于旧评测报告结论，不由本离线切片重新计算；CP-2 缺镜像和原始来源阻塞见 [CP-2 审计](CP2-public-repro-audit-2026-11-30.md)。Scripted-oracle 与 mock 不能进入真实模型分母或分子。

## 本轮交付

- strict pass 要求 `evidence_kind=real_model`、运行状态为 `success`、有效 64 位补丁 SHA、Agent 自测/独立可见测试/独立隐藏测试全部为 `passed`。
- oracle、mock、缺测、坏补丁哈希和任一测试失败均不计模型成功。
- 汇总报告分别列出来源类型数量、真实模型样本与严格通过率、失败分类；零真实模型样本时通过率为 `null`。
- 配对校验要求任务清单、仓库树、可见测试、运行配置、模型和 Agent 源码 SHA 一致。仅实验变体可不同。
- 未运行模型或 Docker；未读取 hidden/gold 内容。没有真实模型评测结果。

## 共享 run manifest schema 审计（2026-11-30）

- `evals/manifest.py` 提供单次运行 manifest 的构造/校验合同；它没有接入 CLI 或评测 runner，仓库中没有可核验的真实运行 manifest。合同测试中的 SHA、模型名、run/trace ID 和 gold 来源只是合成 fixture，不能当作冻结评测结果。
- 合同字段逐项包括 project、run/trace ID、git SHA、dataset SHA 与 split、model、prompt/tool-schema SHA、runtime digest、steps/token 预算、scorer SHA、独立 gold source 与 SHA、cost。cost 可为 `null`；可验收运行的其他必需值不接受 `null`。
- 校验器原先会接受任意额外字段；只要调用者重算顶层 SHA，便可把 prompt、API key、hidden-test 清单或 gold patch 正文塞进 manifest。四个合成负例均先复现并失败；现对顶层及 dataset、budget、gold_source 子对象采用精确字段集合，未知字段均拒绝。
- 成本允许 `null`；布尔、负数、NaN 和 Infinity 均拒绝。已知哈希、split、模型、运行时 digest、预算、scorer 和独立 gold 来源仍按合同校验；缺失不能由 fixture 推导的真实运行值不补造。
- CP-2 物料清单仍为 `blocked`，数据集快照 SHA、镜像 digest、测试产物等值仍为 null；本轮未读取账单或私人数据，也未调用模型、Docker 或外部服务。
- NN 验证：`python -m pytest tests/test_eval_scoring.py -q`，**15 passed**。

## Scripted 单次运行 manifest 接线审计（2026-11-30）

- 当前没有可接入 manifest writer 的独立 scripted runner。两条 CLI scripted 路径只存在于 `tests/test_cli_e2e.py::test_cli_scripted_skills_match_frozen_manifest_and_failure_paths`；脚本模型回复、CLI 调用和断言都写在 pytest 用例内。`evals/skills/cli-scripted-manifest.json` 冻结的是输入/工具/预算/预期轨迹，不记录逐次 run。
- `evals/skills/ablation.py` 是确定性工具选择投影，不执行 Agent；它显式标记 `model_calls=0`。当前安全分支没有 `evals/live_runner.py`。CP-2 审计输出 `per_run_parameters=null`，且列明无完整历史运行 manifest。
- `evals/manifest.py` 是完成运行的严格 schema builder/validator；当前要求 run ID 和 trace ID，并以顶层 manifest SHA 锁定它们与运行参数，但尚无真实 runner 上下文或 blocked 状态接口。prompt/tool schema 和 scorer 哈希可在未来 runner 调用点计算；host runtime digest、真实模型身份/成本等不能从测试契约推断。未知必需值保持在 CP-2 blocked 记录中为 null，不传入完成运行 builder。
- 结论：本轮不接线、不把 fixture SHA 当 runtime/model/gold SHA，也不生成虚假的逐次 run。待单独抽取 `evals` 下可运行的 scripted harness：运行结束后从实际配置计算可得哈希，未知字段写 null 并标记 blocked；再把相同 manifest hook 接入 real runner，并为两者共用严格字段校验和敏感字段负例。
- 后续复核确认哈希差异来自 Windows `core.autocrlf=true`：工作树把 Git 中的 LF 内容转成 CRLF。原哈希函数直接散列工作树字节，因而同一冻结 fixture 在不同平台得出不同 SHA。独立从基线提交 `87cb1aa` 的 Git blob 计算规范哈希：parse-config 为 `58ae6316390ea72a1cf9666bb754f2f5944f5846da1f922aa1b4197dbf458437`，API fixture 为 `bc0b1a260d79311a2575c5296aecf4ec151d9d7c4af7adcabf14c6cc554a776f`。
- `fixture_tree_sha256` 现先将 CRLF 规范成 LF，再散列文件；清单中的 parse-config SHA 已更新为 Git blob 哈希，并重算顶层 `manifest_sha256`。新增回归验证 LF 与 CRLF 工作树得到相同树 SHA。fixture 任务内容未改，也未改用其他任务。
- 哈希回归与 CLI scripted 契约定向复验：`python -m pytest tests/test_cli_e2e.py -k "fixture_tree_sha256_ignores_windows_checkout_line_endings or cli_scripted_skills_match_frozen_manifest_and_failure_paths" -q --basetemp <short-temp-dir>`，**2 passed**。CP-4 Skill、消融和评分合同：`python -m pytest tests/test_skills.py tests/test_skill_ablation.py tests/test_eval_scoring.py -q --basetemp <short-temp-dir>`，**28 passed**。短临时目录用于规避 Windows Git 文件名长度限制。
- 完整 `tests/test_cli_e2e.py` 的 Codex 受限进程记录为 **5 passed、7 failed**。7 项是 `test_cli_repairs_demo_repository`、`test_cli_runs_agent_through_mcp_stdio_tools`、`test_cli_can_apply_successful_patch_to_external_repository`、`test_cli_rejects_writeback_after_restart`、`test_cli_invalidates_approval_if_patch_changes_while_paused`、`test_cli_revalidates_tests_after_writeback_approval_resume`、`test_cli_rejects_writeback_when_review_diff_is_truncated`。日志均出现 Git for Windows 的 `NtCreateDirectoryObject ... 0xC0000022`，继而 `fatal: Could not read from remote repository.`。首项的 `IndexError` 是 workspace 准备失败后没有模型请求的次生断言；其他项在 workspace 初始化失败时提前返回。现有证据归类为 Codex Windows 进程权限阻断；没有一项到达能证明产品代码缺陷的 Agent/写回断言。它们也不能算作功能通过。
- 写回链路另有 Windows 主机权限复测：`release-cp3-cp4-summary-2026-11-16.md` 记录 **3 passed、14 deselected**，覆盖成功回写、审批期间补丁变化拒绝、审批恢复后重测。MCP stdio CLI 用例不在该三项证据范围内。本轮未收到用户普通 PowerShell 指定两项测试的结果；因此 MCP 用例仍待宿主验证。
- CLI scripted 契约与换行哈希回归此前在 `634a25f` 上 **2 passed**。从该提交到当前 HEAD，`tests/test_cli_e2e.py`、`codepilot/cli.py`、`codepilot/workspace.py` 均无变更，故该结果仍覆盖当前这些代码文件；但本轮未重跑。依用户要求，本轮未访问或创建临时目录；没有发现已证实的代码缺陷需要修复。
- Scripted harness 落地前，真实模型评测仍未执行：`model_calls=0`、`remote_model_calls=0`、`container_runs=0`；CP-2 仍 blocked，真实模型指标和费用为 null。本轮不调用模型、Docker 或外部服务。

## 验证与失败路径

`python -m pytest tests/test_eval_scoring.py -q`：新增测试验证 oracle/mock 隔离、测试缺失/补丁哈希损坏拒绝计分、预算失败归因、配对配置不一致拒绝比较。

失败路径：

1. `status=success` 但 hidden test 未运行：不计严格成功。
2. 两组任务相同但 runtime SHA 不同：配对失效，不能归因给 Skill。

## 用户小实验

打开 `tests/test_eval_scoring.py`，把 mock 行改成看似全通过的真实模型行，再运行 `python -m pytest tests/test_eval_scoring.py -q`。确认来源类型仍决定是否进入模型分母。

## 面试追问

1. 为什么要求隐藏测试通过？它独立检查 Agent 没看到的回归条件。
2. 为什么 oracle 不计成功率？Oracle 预置答案，只验证 harness，不测模型决策。
3. 为什么配对实验锁定 runtime SHA？否则容器、预算或测试变化会混淆处理变量。

## 未完成边界

完整任务内容/来源哈希的重建、实时运行 manifest、至少一个真实模型结果、多次重复以估计波动、SWE-bench 复现仍未完成。CP-4 当前只完成离线评分契约，不代表 S4 全部验收。

## Run manifest 与 Trace 字段审计（2026-11-30）

候选分支此前无 run manifest 生成器或历史运行 manifest；本轮新增 `evals/manifest.py`，仍未接入 CLI。`codepilot/report.py` 是人类可读结果报告，不含完整可重放锁。逐项状态：

| 字段 | 候选证据 | 状态 |
|---|---|---|
| project / git SHA | `evals/manifest.py` 强制记录项目短名和完整 commit SHA | 有最小合同；尚未接入 run CLI |
| run / trace ID | manifest 要求安全字符集内的两个 ID；TraceLogger JSONL/OTel 使用相同字段 | 合同字段可关联；无真实运行记录，synthetic 回归已核对关联 |
| dataset / dataset hash / split | manifest 记录数据集名、SHA 和 split | 有最小合同；CP-2 原始来源仍缺 |
| model | manifest 要求 model ID | 有最小合同；真实运行未写入 |
| prompt / tool schema | 仅记录 SHA，不记录正文 | 有最小合同；尚无自动计算接线 |
| runtime / budget | 要求 runtime digest、steps、tokens | 有最小合同；还需真实镜像 digest |
| scorer | 要求 scorer SHA | 有最小合同；当前版本 SHA 尚未写入真实 run |
| gold 来源 | 独立 `gold_source` 名称与 SHA；拒绝与 dataset 同名 | 有元数据隔离合同，不含 gold 正文 |
| cost | `cost_usd` 可为 `null` 或非负值 | 有最小合同；不伪造账单费用 |

Trace 字段/事件核验：

- 每条 JSONL 事件由 `TraceLogger` 注入 UTC 时间、`run_id`、`trace_id`、`span_id`、`parent_span_id` 和 step；伪造字段不能覆盖运行身份。模型/工具/验证 span 有测试覆盖。
- `timeout`、`budget_exceeded`、`unsafe_action_blocked`、`checkpoint_resume`、`approval_expired` 有实际发射路径。定向集成测试验证 timeout、budget、unsafe、resume 与审批生命周期。
- Agent 现支持 `threading.Event` 取消入口：模型请求前、请求返回后和每次工具调用前检查。取消写 `cancel` JSONL 事件并结束为 `cancelled`；预先取消时不调用模型或修复工具。
- `Agent(max_model_retries=0)` 默认不重试；显式设置 1–2 次时，仅重试标记为瞬时错误的 `ModelClientError`（408/409/429/5xx/连接超时）。每次重试实际写 `retry` JSONL 事件。SDK 内置重试仍为 0；硬 Token 预算存在时，为失败请求按输入上界加输出上限扣除预留，预留不足则不重试。
- 测试使用脚本模型和假 SDK：验证取消事件/阻断、默认禁止重试、显式瞬时错误重试、429/503 可重试及 422 不可重试。没有真实模型请求。重试没有 CLI 开关，需由调用方显式配置 `Agent`；run manifest 目前也未接入 CLI 自动生成。
- Trace/OTel 故意不记录 prompt、任务描述、工具参数、命令正文、补丁正文或 gold 内容。成本、数据集与 prompt/tool schema 的稳定版本哈希应由未来评测 manifest 保存，并继续排除秘密值和正文。

## Shared manifest 与 Trace 身份兼容复核（2026-11-30）

- CP 安全总结确认每条 Trace 事件注入 `run_id` 和 `trace_id`；原 shared manifest schema 未携带两者，无法从单次运行 manifest 直接定位对应 Trace。当前候选树不含原升级方案文件，故本项对照使用本文件上节的 §8.1 字段表及 CP 安全总结，不声称复核了不可见的原文。
- `evals/manifest.py` 现把 `run_id`、`trace_id` 纳入精确字段集合与顶层 SHA；两者必须是 1–128 位安全标识。缺失、`null` 或不合法值即使重算顶层 SHA 仍拒绝。完整运行 schema 的其他 §8.1 必填项继续严格校验；`cost_usd=null` 仍合法。
- 合成兼容测试将 manifest 的两个 ID 传给 `TraceLogger`，核对 JSONL 事件 ID 完全相同；负例对缺失 ID 重算有效 manifest SHA 后仍验证失败。合成 ID 只证明合同行为，不代表真实执行。CP-2 `not-executed` 文件将 `trace_id` 与 `run_id` 一样保留为 null，状态仍为 blocked；该 blocked schema 不通过完整运行 manifest validator。
- 相关验证：`python -m pytest tests/test_eval_scoring.py tests/test_cp2_materialization.py tests/test_cp2_resume.py tests/test_cp2_repro_audit.py -q`，**61 passed**；Trace 回归 `python -m pytest tests/test_tracing.py -q` 为 **26 passed**。完整 CP-2 与真实 runner/model 结果仍未验收；本轮未读取 gold、隐藏测试或账单，也未调用模型或 Docker。

新增仅供评测的最小 manifest 构造/校验函数；不接入 CLI，因此不会生成虚假的历史 run 记录。测试覆盖拒答、审批等待、缺 hidden 证据、oracle/mock 隔离、报告不泄漏 prompt/gold/key、manifest 完整性与改写检测。相关套件：`python -m pytest tests/test_agent.py tests/test_model.py tests/test_eval_scoring.py tests/test_tracing.py tests/test_run_graph.py tests/test_skill_ablation.py -q`，**116 passed**。覆盖预先取消、模型返回时取消、已返回工具调用不执行、默认关闭重试、显式瞬时重试及非瞬时错误不重试。未调用模型或 Docker。

## 两种 Skill 的 CLI scripted 契约（2026-11-30）

新增 `evals/skills/cli-scripted-manifest.json`，冻结两种工作流的输入契约、精确工具白名单、步数/测试/token 预算、退出条件、预期失败轨迹及仓库 fixture 树 SHA-256。测试重算 manifest 和两个 fixture 树的哈希，并逐项比对 manifest 与 `codepilot.skills.SKILLS`，防止定义漂移。

| Skill | 输入与预算 | CLI 脚本失败轨迹 |
|---|---|---|
| `pytest-failure-triage` | parse-config 失败任务；10 步、3 次测试、18000 tokens；允许 pytest 定位、补丁、测试和 diff 工具 | 基线测试失败，最小补丁后测试通过 |
| `api-contract-check` | 合成分页 API 契约；12 步、4 次测试、24000 tokens；允许跨文件定位与验证，不允许 `suggest_tests` | 尝试白名单外工具被拒，再修服务端和客户端；定向及完整测试通过 |

CLI scripted 集成验证状态、模型可见工具、Skill prompt、工具拒绝 trace、测试轨迹和文件修改。pytest 案例为 7 个脚本轮次，API 案例为 11 个；远端模型调用和容器运行均为 0。测试在临时合成仓库运行主机 pytest。由于本执行环境的 Windows Git clone 子进程无法启动，测试替身跳过 `WorkspaceManager.prepare`，所以不覆盖仓库克隆隔离或源仓回写。

Manifest 明确 `paired_model_experiment=false`，真实模型样本数为 0，成功率、费用和 Skill 效应均为 `null`。两例使用不同任务，没有无 Skill 基线；这是契约回归，不是 A/B 实验。Manifest 是冻结输入与报告边界，不是带真实模型成绩的 run report。

既有 `evals/skills/ablation.py` 输出也加了相同的真实模型指标隔离字段；其固定工具选择结果不能填入成功率、成本或 Skill 效应。

命令：`python -m pytest tests/test_cli_e2e.py -k cli_scripted_skills_match_frozen_manifest_and_failure_paths -q`，**1 passed**；Skill/消融定向集：`python -m pytest tests/test_skills.py tests/test_skill_ablation.py tests/test_agent.py -k 'skill or ablation' -q`，**12 passed, 64 deselected**。

这些结果只证明 CLI、白名单与 scripted 交互契约在固定脚本下可运行。Scripted model 不作推理，结果不能当真实模型成功率、Skill 提升幅度或生产仓库收益；没有伪造成本或提升数据。

## 源仓回写回归（2026-11-30）

新增 `tests/test_workspace.py::test_workspace_applies_patch_to_unchanged_source_once`，使用临时合成 Git 仓库和文件副本，验证 `WorkspaceManager.apply_changes()` 成功应用一次，并在源仓变化后拒绝重复写回。定向测试 **1 passed**。整个 `tests/test_workspace.py` 有 **4 passed、2 failed**；两项失败在 Windows Git `sh.exe` 启动时报 `NtCreateDirectoryObject ... 0xC0000022`，因此本环境未能验证 `WorkspaceManager.prepare()` 的克隆隔离。该失败不计作产品回归通过。

## Windows CLI E2E 双环境复核（2026-12-01）

- 当前受限 Codex Windows 进程执行 `python -m pytest tests/test_cli_e2e.py -q --basetemp E:\job\pytest-tmp-cp4-full`：**5 passed、7 failed**。失败均在 Git for Windows `sh.exe` 启动时出现 `NtCreateDirectoryObject ... 0xC0000022`，发生于 Agent 流程前；不能记成功，也没有证据指向产品安全检查缺陷。
- 同一完整套件由主线程在提权 Windows 宿主复跑：**12 passed / 11.12s**。这证实测试在该宿主权限下通过，不抹去受限执行环境的阻断，也不等同于普通权限 Windows 用户环境通过。
- 独立 scripted Skill 契约测试在受限环境：**1 passed、11 deselected**。它 stub 了 `WorkspaceManager.prepare`，不覆盖真实 clone 隔离与完整写回。
- 已检查仓库内评测路径和文件名：未发现 CP-1..CP-4 所称“12 个 deterministic fixture”冻结清单或预算 ledger。当前可见 Skill manifest 只有 2 个 scripted 案例，且明确 `remote_model_calls=0`、`container_runs=0`。没有合格冻结集、账本余额或费用上限证据，故 12 fixture 预检与真实模型基线均为 **blocked**；本轮未调用模型、未读取账单 CSV/API key。

## CP12 live fixture fail-closed 预检（2026-12-01）

新增 `evals/live_fixture_preflight.py`：验证 manifest 哈希、精确 12 项、fixture ID 唯一、路径不越界、输入文件与来源 SHA 匹配，并检查 ledger contract 是否存在。即使 fixture 齐全，未授权账本余额也会保持 blocked；输出固定 `model_calls=0`、`ledger_values_read=false`。CLI 可用 `python -m evals.live_fixture_preflight --manifest <冻结清单> --fixture-root <fixture目录> --ledger-contract <账本合同>` 运行。

合成回归 `python -m pytest tests/test_live_fixture_preflight.py -q -p no:cacheprovider`：**3 passed**。覆盖合成 12 项、缺失物料、重复 ID、路径穿越和缺账本合同。仓库仍无真实 CP12 冻结清单/fixture/ledger；预检实现不代表 live baseline 已执行，状态仍 blocked。

## CP12 合成校准报告绑定（2026-12-01）

`scripts/run_cp12_scripted.py` 的新报告增加当前冻结 `manifest.json` 的 SHA-256。测试不修改旧参考报告，而是在 pytest 临时目录运行两次当前 runner，核对两份报告绑定相同 manifest、12/12 baseline red、12/12 manual oracle green、`model_calls=0`，且逐题结果一致。`tests/test_cp12_synthetic_harness.py`：**4 passed**。这是公开 synthetic/manual-oracle 校准，不是 Agent 能力或真实模型成绩。真实 12 题 live-model 仍需完整冻结题集与预算对账。

## CP12 合成 oracle 校准（2026-12-01）

新增 12 道公开、非盲合成缺陷夹具，覆盖 parser 边界、边界值、空输入、类型边缘、大小写归一、缺字段、分页、重试语义、falsey 值、十进制精度、日期边界和输入校验。冻结 `manifest.json` SHA-256：`d7b6d83eef90b3e2ac1fca7e69bedc12baf9e7ed6aa63e9aa737a423431bb729`。每题先运行原始测试，再用本机人工 oracle 源码运行相同测试。

复现：`python evals/synthetic_cp12/freeze_synthetic_cp12.py`；变更源清单后显式加 `--refresh`；再运行 `python scripts/run_cp12_scripted.py --output <新报告路径>`。2026-12-01 对当前固定 manifest 做两次独立运行：两次均为 **12/12 基线失败、12/12 oracle 修复通过**，逐题结果一致；报告均携带上述 manifest SHA。结构/重复性测试 **4 passed**。报告仅记录退出码、状态和清单 SHA，不含 oracle 源码。Gold 留在 Git 忽略的本机目录 `evals/synthetic_cp12/private_gold/`。

这是公开合成夹具的 oracle 校准，不运行 CodePilot，不是盲测，也不代表 live-model 成功率；模型调用为 **0**，agent 成功率和费用为 `null`。真实 12-fixture 模型实验仍缺最新可核对账本及独立冻结盲题，状态 **blocked**。
