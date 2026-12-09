# CodePilot 阶段验收矩阵（2026-12-02）

本表按当前安全分支已提交代码与阶段记录汇总。它不替代原升级方案，也不把 scripted/oracle 结果算作模型能力。

| 阶段/能力 | 当前证据 | 状态 | 恢复/完成条件 |
|---|---|---|---|
| S0 工具执行流程 | CLI、ToolRegistry、工作副本、测试与 trace 回归 | 已实现；生产级覆盖有限 | 在目标 Windows 权限环境复验 clone 与写回 |
| S1–S3 Agent、工具、安全与恢复 | Agent/tool/security/tracing/checkpoint 测试及 `stage-S3.md` | 已有实现；外部审计与生产 OTel 仍未验收 | 完成独立审计，并在受支持宿主验证真实隔离 |
| S4 评分与 scripted Skill 合同 | 评分隔离、manifest 合同、两类 CLI Skill fixture 测试 | 离线合同已验；真实效果对照未验 | 冻结独立任务与基线，提供可核对预算后执行配对模型实验 |
| CP12 合成校准 | 固定 manifest SHA；公开合成 12 题 baseline 12/12 fail、人工 oracle 12/12 pass；mock Agent 报告 12/12 通过 | 校准通过；非盲、非模型成绩 | 不可作为 live benchmark；模型评估需独立盲题与当前预算证明 |
| CP12 live runner/报告 | `scripts/run_cp12_real_model.py`、R6 脱敏报告与逐题指标；R6 为 2/12 Agent 成功、9 模型失败、1 预算拦截，12/12 fixture tests 通过 | 已运行；总体未通过 | 保留失败与诊断；不要把 fixture test pass 当 Agent 成功 |
| Webhook API 与持久队列 | Python 3.14 FastAPI/TestClient unittest 6/6；HTTPX ASGITransport 并发与满载测试；队列上限/重启幂等测试；2026-12-09 Docker 安全集合 391 passed、1 skipped、15 deselected；11 个只读路径受影响用例在容器可写副本 11/11 通过 | HMAC、allowlist、GET 状态、默认关闭 Worker、并发收件、双槽饱和、队列满载 429/Retry-After、SQLite 重启幂等均有测试；另有签名 Webhook→双 Worker→worktree/真实 Docker 容器→mock PR 合成并发报告 | 15 项明确未执行：3 项读取 private gold/仓库 `.env`，11 项固定写只读 checkout，1 项需要缺失 CP2 manifest。ASGI 测试不启 TCP；并发 Docker 使用合成 handler，不含真实 Agent/模型、真实 GitHub PR，也不证明宿主内核隔离 |
| 真实费用/余额 | R6 报告成本 ¥0.523845；本地 ledger 显示剩余 cap ¥3.69957773、无 pending run；余额凭证不提交 | 该轮已核销；后续运行需重新预检 | 每次运行前核 ledger、实时余额和峰值 reserve；不复用旧余额证明 |

## 当前 runner 的 blocked 行为

`run_cp12_agent_mock.py` 只用于本地 scripted oracle。它在执行前校验 manifest、12 个 fixture 输入和本地人工 oracle；缺失或哈希错误时输出脱敏 `blocked` JSON，CLI 返回码为 2。此 mock 报告不代表 live 结果。当前真实 runner 为 `scripts/run_cp12_real_model.py`；R6 证据与费用边界见下文及 README。

## 离线复核

```powershell
python -m pytest tests/test_cp12_agent_mock_preflight.py tests/test_live_fixture_preflight.py tests/test_cp12_synthetic_harness.py -q -p no:cacheprovider
```

此历史离线复核为 11 项测试通过、0 模型调用；不代表当前 live runner 测试状态。公开合成题 scripted 报告仍非盲，不能替代真实 Agent 或独立 holdout 评测。

恢复 live 评测前禁止把历史 token/费用外推为当前余额；不得将公开 oracle 或 scripted Agent 结果计入真实模型准确率。

## Webhook warm-pool 实测补充（2026-12-08）

原表记录的是 12 月 2 日状态；温热沙盒池之后已实现。Webhook CLI 进程启动时预热一只容器；每次测试租用单独容器，源码通过 tar 流复制到容器专属 tmpfs，测试结束销毁，后台补池。容器无网络、只读根文件系统、非 root UID 10001、丢弃 capabilities，并设置 PID/内存/CPU 上限；快照排除 `.env`、凭据目录、私钥和本地缓存，并限制文件数与总字节数。池只由 Webhook runner 显式启用；启动/补池失败时退回一次性容器，避免失去测试能力。

证据：温池/命令/源码过滤/故障回退测试与执行器、队列回归 **52 passed**；真实 Docker warm-pool 冒烟 **4/4 passed**；最终全套经 warm-pool 路径 **396 passed、1 skipped**（原生 Windows 路径解析），39.84 秒。另以追踪仓库快照、同一单测命令进行冷/热各 5 轮运行，5/5 均通过；一次性容器中位数 1,573 ms，温池中位数 1,095 ms（低 30.36%），温池初始化 292 ms。温池 P95 1,992 ms 高于冷容器 1,745 ms；小样本不能证明尾延迟改善。报告与复跑脚本为 `docs/learning/docker-sandbox-pool-benchmark-2026-12-08.json`、`scripts/benchmark_docker_sandbox_pool.py`。此微型单测基准不代表真实修复任务或生产吞吐。Mock PR adapter 不发外部请求、不创建真实 PR。镜像为本机已有 `codepilot-runner:0.1`；测试没有拉取镜像或调用模型。

2026-12-09 重复冷/热各 5 轮：两组均 5/5 通过；冷容器中位数 1,121 ms、P95 1,225 ms；温池中位数 1,195 ms、P95 1,907 ms；温池中位数慢 6.56%，初始化 275 ms 未计入单次值。容器无网络、模型调用 0；没有下载镜像。与 12-08 数据方向相反，因此温池的稳定提速尚未证实。报告：`docs/learning/docker-sandbox-pool-benchmark-2026-12-09-r1.json`。本轮仅运行合成 smoke fixture，不代表真实修复工作负载。

同日另一独立 5+5 轮 r2：冷中位数 968 ms、P95 1,352 ms；温池中位数 1,211 ms、P95 3,724 ms；温池慢 25.08%。两次新复跑都没有显示微型 smoke 用例提速；样本不代表生产工作负载。报告：`docs/learning/docker-sandbox-pool-benchmark-2026-12-09-r2.json`。

同日补充温池失败恢复：宿主归档写入失败时，关闭 stdin 后回收/终止 `docker exec tar` 子进程；复制超时时先 kill/wait 子进程，再删除租用容器并补池。两项回归均先复现失败，修复后通过。Docker pool、执行器、Webhook queue/body 测试合计 **65 passed**。负例使用 fake 子进程，未启动新 Docker 容器。

同日补强 PR dry-run 合同：通过签名 Webhook、真实 SQLite 队列和 `GitHubTaskRunner`，以 fake CLI 产出合成补丁，再注入 `MockGitHubAPIClient`。断言 PR 摘要含根因状态、统一 diff 引用、测试退出码与风险提示；提交回执不含 Token 字段，且外部 API/写入数为 0。定向 Python 3.14 unittest **1 passed**，Webhook queue/body **31 passed**。这是本地 mock 闭环，不代表真实 GitHub PR 或 Docker 任务已验收。

同日真实 Docker 合成任务验收：基线 exit 1、修复后 exit 0，SQLite task `succeeded`；PR dry-run `ready_for_review`，mock 外部调用/写入均为 0。实跑容器参数含 `--network none` 与 `--read-only`。报告 `docs/learning/docker-webhook-pr-e2e-2026-12-09-r1.json` 只记合成任务摘要和 patch hash。该参数证据不等于宿主内核级网络隔离；无模型、GitHub API 或真实 PR。

同日并发宿主验收：伪签名拒绝；3 个签名 webhook 任务进入 SQLite 队列；2 个 Worker 同时运行时，各自获得独立 worktree、真实 Docker 容器名和 PR artifact；第 3 个任务留队，两个已运行任务均成功且 worktree 清理。容器测试均 exit 0，Docker 命令有 `--network none`、`--read-only`；两份 mock PR receipt 外部调用/写入为 0。报告 `docs/learning/docker-webhook-concurrency-2026-12-09-r1.json`。这是内存路由调用和合成修复 handler；未启动 TCP listener、Agent 或模型，隔离证据限于容器配置，不证明宿主内核边界。

同日补 SQLite 重启持久化回归：入队后重建 `TaskStore`，仍能按 task ID 读取 queued 状态；相同 delivery ID 再次入队返回原 task 且 `created=false`。队列与请求体定向测试 **32 passed**；宿主 FastAPI/TestClient unittest **6 passed、0.555 秒**。后者覆盖单请求 API 合同，不补足并发 TCP/ASGI 验收。

## R6 最新状态补充（2026-12-03）

验收矩阵其他旧段落保留当时记录。R6 详细聚合及不可计算指标见 README 与 `cp12-real-model-failure-analysis-2026-12-02.md`；该结果仍是公开合成题上的非盲评测，不代表生产泛化。

## 离线 Docker 安全测试补充（2026-12-09）

本机 Linux/amd64 镜像 `codepilot-runner:0.1`（`sha256:63ab657a3fb781be42c7b5955c3a63b0fd395c938c16d359bbe56bdf861ae9a5`）以 `--network none`、只读 checkout、容器 `--rm` 运行。安全测试集合 **391 passed、1 skipped、15 deselected，28.13 秒**。15 项排除为：两项读取人工 private gold、一项加载仓库 `.env`、11 项把临时目录固定写到 `/workspace`、一项依赖当前树缺失的 CP2 manifest。11 个写路径用例随后在容器 `/tmp` 可写副本中 **11 passed、23 deselected，0.42 秒**。副本仅含 `codepilot/`、`server/`、`tests/` 与 `pyproject.toml`，排除 `.env`、gold、`.git` 和 `.tmp`；checkout 挂载只读，未挂载 Docker socket。初次只读全跑的 12 项失败分别由只读路径和缺失 manifest 导致；11 项已在可写副本通过，CP2 manifest 用例仍因物料缺失而排除。完整汇总见 `docs/learning/docker-offline-safe-suite-2026-12-09-r1.json`。该证据不涵盖 15 项，也不证明 TCP、生产内核隔离或真实 GitHub PR。

## PR Artifact AST 影响范围修正（2026-12-09）

复核发现旧摘要把变更文件中的所有顶层定义都显示为 AST 影响范围。现在增加 `ast_impact`：逐个 Python 文件比较 `HEAD` 与工作树 AST，只列新增、修改或删除的顶层函数、异步函数和类，并使用 `文件:定义` 限定来源。旧 `ast_top_level_symbols` 字段保留兼容，不再用于摘要中的影响说明。回归覆盖新增、修改、删除与未变化定义；本地 Docker 离线专项 `tests/test_webhook_queue.py -k 'pr_artifact or pr_summary or pr_builder'` 为 **9 passed、17 deselected，0.15 秒**。该静态范围不含调用图、动态派发或非 Python 影响；未调用模型、GitHub、Docker socket 或外网。
