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
