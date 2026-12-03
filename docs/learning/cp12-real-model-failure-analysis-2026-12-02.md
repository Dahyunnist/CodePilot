# CP12 真实模型运行失败分析（2026-12-02）

## 范围与结果

- 冻结公开合成题：12 道；不是盲测，不代表生产或总体泛化。
- 基线：12/12 失败。
- 运行：51 次模型请求；输入 140,124 tokens，输出 5,724 tokens；估算 ¥0.366795；运行上限 ¥10。
- 修复后测试：11/12 通过（91.67%）。此数只表示 fixture 测试结果，不表示 Agent 正常完成或补丁质量已复核。
- Agent 状态：11/12 `budget_exceeded`，1/12 `failed`。因此正常完成数为 0。

## 已证实的预算限制

运行器给每题设 36,000-token 上限，但 `Agent.run` 会把任务预算截断到技能预算；`pytest-failure-triage` 上限是 18,000。实际 11 个 `budget_exceeded` 状态记录在 11,236–14,449 tokens，低于该技能上限。因此，技能截断是已确认的配置差异，却不能单独解释运行状态。缺少逐步预算 trace，暂不能判定触发点；不得把这一配置差异宣称为根因。需要补充不含提示/输出正文的预算诊断，再用 scripted provider 做零调用复现。

## 未解决坏例

`synthetic-04-unhashable-dedupe` 在 3 步、8,418 tokens、3 次请求后测试失败。运行器没有保留失败输出或补丁正文；报告只保留补丁哈希（本例无补丁）。因此无法可靠判定模型输出错误、补丁未执行或测试失败根因。不得宣称已修复。

## 数据与后续

提交内容仅含脱敏聚合、逐题状态、预算和补丁哈希；不含提示正文、输出、测试日志、账单 API key 或实时余额。原始运行报告留在本地忽略目录，不提交。

下步只做离线修复：核对 skill 与 Agent 预算计算、给运行器增加安全诊断字段，再用 scripted provider 重放边界测试。再次调用真实模型前，先确认 CP 全周期累计用量和 ¥10 cap 剩余额度；目前给定 CSV 无法按项目可靠归因。

后续脱敏报告已补 `budget_diagnostics`：有效 token/耗时/步骤/测试次数上限及观测计数，不含提示、工具输出或补丁。新 runner 另从内存结构化事件导出严格数值白名单预算轨迹，记录预留、剩余与可得的实际 token；敏感和未知字段丢弃，重复或乱序步骤整段弃用。历史汇总标记 `budget_timeline_status=unavailable_for_historical_run`，不补写旧运行轨迹，旧根因仍未知。`tests/test_cp12_real_model_budget.py` 覆盖敏感哨兵、缺失实耗、异常数值、重复和乱序。

## R6（2026-12-03）

脱敏报告：12/12 baseline red，12/12 post-repair fixture tests pass；Agent 正常完成 2/12、模型错误 9/12、预算拦截 1/12。9 个模型错误均为 `model_request_error_unclassified`；报告只保留白名单类别，不含异常正文，故不能进一步归因。预算拦截为 `request_and_finalization_reserve`。共 72 requests，输入/输出 207,736/6,271 tokens，估算 ¥0.523845。run cap ¥3.888；账本剩余 cap ¥3.69957773，`pending_run` 为空。此结果不能把 fixture 测试通过率当作 Agent 完成率。

首次通过率、平均修复迭代数和 `suggest_tests` 时间节省没有定义字段，标为不可计算。旧 R1–R5 失败根因仍不回填猜测；R6 模型错误只按脱敏分类统计。

R6 逐题原因码：synthetic-01、02、03、04、06、07、10、11、12 均为 `model_request_error_unclassified`；现存报告不含安全可用的更细根因。synthetic-08 为 `request_and_finalization_reserve` 预算拦截。synthetic-05、09 Agent 正常完成。不得由这些白名单码推断 provider、prompt 或补丁原因。

## R7（2026-12-03）

按 ¥30 项目上限和 ¥3.888 单次预留重新运行同一冻结 12 题；余额预检通过。Agent 正常完成 4/12，7/12 模型请求错误仍为 `model_request_error_unclassified`，1/12 被 `request_and_finalization_reserve` 拦截。Fixture 测试 12/12 通过；这不等于 Agent 正常完成。共 72 次请求，估算 ¥0.524475；运行后项目预算余 ¥23.17510273。

报告没有保存七次错误的原始正文或更细安全类别，因此不能回溯分类。没有重发这些已付问题。随后仅改运行器分类逻辑：若未来运行明确返回“上次模型请求中断，响应结果未知；为避免重复计费，未自动重发”，则记录 `model_response_state_uncertain_no_retry`。该修复不改变 R7 历史原因码；针对性测试 25 项通过。

CP12 scripted-oracle 校准报告为 12/12 baseline fail、12/12 scripted Agent 流程通过、model/network calls 0、真实模型指标 null。它验证隔离 workspace、工具执行和测试闭环，不计真实模型成功率。

## 后续真实模型复跑

同一公开 12 题集又运行 R2–R5。新运行器把 R2 原先的 `completed` 重新解释为失败，因为 12/12 Agent 均以 `budget_exceeded` 结束。专用评测技能上限从 18,000 提到 24,000 tokens；通用 triage 技能仍为 18,000。R5 的 5 个模型请求失败已安全归类为 `model_request_error_unclassified`，没有记录原始错误文本。每轮结果见脱敏汇总：[`cp12-real-model-runs-2026-12-02.csv`](cp12-real-model-runs-2026-12-02.csv)。

| Run | Agent 正常完成 | 预算拦截 | 其他 Agent 失败 | fixture 测试通过 | 请求 | 估算费用（CNY） |
|---|---:|---:|---:|---:|---:|---:|
| R1 | 0/12 | 11/12 | 1/12 | 11/12 | 51 | 0.366795 |
| R2 | 0/12 | 12/12 | 0/12 | 12/12 | 52 | 0.376740 |
| R3 | 0/12 | 11/12 | 1/12 | 11/12 | 49 | 0.34149375 |
| R4 | 2/12 | 0/12 | 10/12 | 11/12 | 69 | 0.4942215 |
| R5 | 4/12 | 3/12 | 5/12 | 12/12 | 72 | 0.5267925 |

这些重复运行使用相同公开题集，不是独立盲测。R5 fixture 测试 12/12 通过，不等于 Agent 成功：只有 4/12 正常完成。R4 也显示测试可通过与 Agent 完成状态并不等价。汇总只报告可见证据；不外推修复能力。R1–R5 费用合计 ¥2.10604275，另有历史账单和此前 CP12 运行费用；本机忽略账本逐次核销，不提交账单 CSV、供应商余额或本地 ledger。
