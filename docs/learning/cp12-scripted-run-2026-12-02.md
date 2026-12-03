# CP12 scripted-oracle 复跑（2026-12-02）

## 结果

- 来源提交：`40d4b6e`；冻结 manifest SHA-256：`d7b6d83eef90b3e2ac1fca7e69bedc12baf9e7ed6aa63e9aa737a423431bb729`。
- 12 个公开合成 fixture 全部运行；基线测试 12/12 失败，scripted-oracle Agent 12/12 修复验证通过。
- 每个 fixture 使用 7 个固定 provider 响应，共 84 次；模型调用 0，网络调用 0。
- 临时仓库与工作区保留在本机 `.tmp/`；提交只包含聚合结果，不含逐题 patch、oracle 或测试输出。

复现命令：

```powershell
python scripts/run_cp12_agent_mock.py --output .tmp/cp12-agent-scripted-2026-12-02.json
```

仓库默认脚本会清理自身临时目录。为遵守本轮临时工作区保留要求，宿主复跑使用了只替换临时目录清理策略的内存包装器；脚本行为和 fixtures 未改动。正式聚合报告记录实际 fixture 数、失败基线数、校准通过数及调用数。

## 边界

这组题公开且使用本地人工 oracle 驱动 scripted provider；不是盲测。84 次 scripted 响应不是供应商模型调用。结果不能衡量真实模型成功率、成本、时延或泛化。真实模型 CP12 基线仍需更新预算账本、实时供应商余额，并完成外部请求预算预留；任何模型 payload 都不得包含本地 gold。
