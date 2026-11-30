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

新增仅供评测的最小 manifest 构造/校验函数；不接入 CLI，因此不会生成虚假的历史 run 记录。测试覆盖拒答、审批等待、缺 hidden 证据、oracle/mock 隔离、报告不泄漏 prompt/gold/key、manifest 完整性与改写检测。相关套件：`python -m pytest tests/test_agent.py tests/test_model.py tests/test_eval_scoring.py tests/test_tracing.py tests/test_run_graph.py tests/test_skill_ablation.py -q`，**116 passed**。覆盖预先取消、模型返回时取消、已返回工具调用不执行、默认关闭重试、显式瞬时重试及非瞬时错误不重试。未调用模型或 Docker。
