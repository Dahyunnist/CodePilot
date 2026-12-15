# CodePilot 简历证据

| 可核实内容 | 代码和提交 | 分母与限制 |
|---|---|---|
| 已实现并测试 LangGraph 工具执行、审批暂停恢复与工作区复验 | codepilot/agent.py、run_graph.py、webhook_runner.py，39f5a59、98dfe37 | tests/test_cli_e2e.py 的单个脚本式审批集成案例，纳入本轮 200 通过选集。未验证远程 PR |
| 已实现读取失败脱敏诊断和条件纠正 | codepilot/tools/builtins.py、agent.py，9b51487 | tests/test_read_diagnostics.py 五项先失败后通过。旧 5495 缺历史证据 |
| 已测试预算、未知调用和出站字段检查 | scripts/readiness_eval.py，2e3b853、7a5a132 | tests/test_readiness_guard.py 共 10 项。公开模块首轮与定向复测各 0/2，无修复率收益证据 |
| 已测试限定名检索 | codepilot/repository_index.py，463911a、dd4f435 | 合成脚本命中 0/2 到 2/2，两版修复均 2/2。没有评估完整调用图 |

只建议引用已实现且有测试的工程机制。未经验证的完整真实仓库修复、生产安全隔离、独立盲测和自动远程 PR 不写入简历。历史分母与本轮分开，详见[验收报告](../reports/resume-readiness/README.md)。
