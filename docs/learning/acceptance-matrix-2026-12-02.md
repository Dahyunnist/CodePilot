# CodePilot 阶段验收矩阵（2026-12-02）

本表按当前安全分支已提交代码与阶段记录汇总。它不替代原升级方案，也不把 scripted/oracle 结果算作模型能力。

| 阶段/能力 | 当前证据 | 状态 | 恢复/完成条件 |
|---|---|---|---|
| S0 工具执行流程 | CLI、ToolRegistry、工作副本、测试与 trace 回归 | 已实现；生产级覆盖有限 | 在目标 Windows 权限环境复验 clone 与写回 |
| S1–S3 Agent、工具、安全与恢复 | Agent/tool/security/tracing/checkpoint 测试及 `stage-S3.md` | 已有实现；外部审计与生产 OTel 仍未验收 | 完成独立审计，并在受支持宿主验证真实隔离 |
| S4 评分与 scripted Skill 合同 | 评分隔离、manifest 合同、两类 CLI Skill fixture 测试 | 离线合同已验；真实效果对照未验 | 冻结独立任务与基线，提供可核对预算后执行配对模型实验 |
| CP12 合成校准 | 固定 manifest SHA；公开合成 12 题 baseline 12/12 fail、人工 oracle 12/12 pass；mock Agent 报告 12/12 通过 | 校准通过；非盲、非模型成绩 | 不可作为 live benchmark；模型评估需独立盲题与当前预算证明 |
| CP12 live runner/报告 | `evals/live_fixture_preflight.py` 能校验 fixture 并对缺预算凭证 fail-closed；无 live runner、无真实 `eval_results.csv`/失败分析 | blocked | 实现预算证明验证与单例额度预留；新鲜余额、cap、峰值 reserve 通过后再接 provider |
| 真实费用/余额 | 已知账单仅覆盖至 2026-11-15；仓库无项目 ledger 与当前供应商余额证据 | blocked；模型调用禁止 | 提供 11/16 后账单或供应商余额证明、项目归属、费用 cap 和全批次峰值预留 |

## 当前 runner 的 blocked 行为

`run_cp12_agent_mock.py` 只用于本地 scripted oracle。现在会在执行前完整校验 manifest、12 个 fixture 输入和 12 份本地人工 oracle；缺失或哈希错误时输出不含路径、题目或 gold 的 `blocked` JSON，CLI 返回码为 2，样本执行数为 0。定向测试覆盖缺 manifest、缺 oracle 与 CLI 返回码。通用 `evals/live_fixture_preflight.py` 仍独立校验 live 条件；这项修复不提供 live runner、预算证明或真实模型结果。

## 离线复核

```powershell
python -m pytest tests/test_cp12_agent_mock_preflight.py tests/test_live_fixture_preflight.py tests/test_cp12_synthetic_harness.py -q -p no:cacheprovider
```

本次 11 项测试通过；没有模型或网络调用。已存在的 12 题报告仍标为 scripted-oracle、非盲；它不是模型评估。

恢复 live 评测前禁止把历史 token/费用外推为当前余额；不得将公开 oracle 或 scripted Agent 结果计入真实模型准确率。
