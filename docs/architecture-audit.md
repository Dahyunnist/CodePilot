# CodePilot 架构审计 · 2026-12-14

本地 master 和 origin/master 缓存均为 3cfe06035fdc039839363acb498e1f00f06f4907，包含 release/cp3-cp4-safe-20261116 的 87c03ca。origin 指向 github.com/Dahyunnist/CodePilot。未联网核对计划引用的 ecb28de。两树初始 status 干净。pyproject.toml 约束版本范围，未锁传递依赖。

## 活跃契约

- codepilot/cli.py 的 run 创建 clone，chat.py 复用 run。schemas.py 的 Task 固定命令与预算。run_graph.py 用 SqliteSaver 管理生命周期与审批，agent.py 管理 model/tools 子图和重试。tools/registry.py 验参，工具层负责路径与执行策略。MCP 为可选工具适配。run 返回 0 成功、1 失败、2 参数或环境错误、3 等待审批。--result-json 输出状态、用量和测试结果。
- server/app.py 接收 HMAC 签名 POST /webhooks/github，按白名单与 delivery 去重，202 入队、401 拒签、429 满载。GET /tasks/{task_id} 查询 SQLite。Worker 默认关闭。webhook_runner.py 负责 worktree、CLI 与 pr_artifact.py 本地 mock。
- tests/ 为回归，evals/ 和 scripts/ 为独立实验，docs/learning 与 reports/ 保存历史。CP12、Repair100、Django 的分母与复测见 README。未发现可安全删除的依赖或旧入口。历史脚本、缓存与未跟踪材料保留。温池两次复测较慢，取消默认启用。

## 风险与修复顺序

高风险正确性与成本问题是退出 3 仍清理 worktree、未决请求可能重放。安全风险是补丁能改验收配置。中风险体验问题是聊天把被纠正内容继续交给执行器。维护和迁移风险来自两层状态与 SQLite 旧约束。分阶段处理，保留旧入口及历史证据。外部模型可能收到任务、工具定义及所选源码和工具观察，离线回归只用替身。

## 基线

Linux amd64 本地 codepilot-runner:0.1，禁网，只复制 codepilot、server、tests、pyproject.toml 到临时目录。以下选集 119 passed，0 failed，0 skipped，12.51 秒。排除真实远程、付费和本地私有物料测试。

    python -m pytest -q tests/test_agent.py tests/test_run_graph.py tests/test_webhook_queue.py tests/test_webhook_api_unittest.py tests/test_chat_remote.py::test_chat_clarifies_before_dispatch tests/test_chat_remote.py::test_chat_writeback_requires_explicit_decision

## P1 改造

保留双图并按 ADR 处理副作用。限定名引用支持绝对导入别名和 offset 分页，动态绑定、相对导入和遮蔽仍可能误判。现有 suggest_tests 依据模块与符号给候选。索引已有内容摘要缓存，没有瓶颈证据，不加增量服务。read_file、apply_patch 限 2 MB；补丁证据包含相对路径、起始行和字符数。默认拒绝常见测试、CI、pytest 配置及依赖文件修改，需人工单独审查。文件名策略无法防止产品代码篡改测试运行时。温池默认关闭，显式启用时也禁止拉镜像并排除 Git 元数据。工作副本、容器均不提供绝对隔离。

扩展回归曾发现空补丁被旧用例当作成功。成功路径改用真实变更，失败另测。临时副本漏拷 evals/manifest.py 时收集失败，补齐后 305 passed、1 skipped（Windows 专属路径）。当前 master 有 CP2 清单，五题缺材料仍 blocked，早期另一工作树的清单缺失记录只适用于当时。

## 最终验收

命令见 [本地演示](demo.md)，配对数据见 [三版证据](../reports/upgrade-evaluation/README.md)。各阶段选集相互重叠，不累加。保留原 CLI 和两层图。新增暂停状态需要先停旧 Worker，详见 [迁移说明](adr-runtime-v2.md)。

| 任务与提交 | 状态 | 实现与验证 | 结果及剩余风险 |
|---|---|---|---|
| G0 4479cfe | done | 本页基线命令 | 119 通过，远端仅本地缓存 |
| P0 39f5a59、98dfe37 | done | agent.py、run_graph.py、chat.py、webhook_runner.py，演示第一组 pytest | 阶段 172 通过，后续串接审批图通过。未知外部副作用仍需人工复核 |
| P1 463911a、98dfe37 | done | codepilot/tools、tests/test_runtime_v2.py，演示禁网回归 | 305 通过后扩展到 336 通过、1 跳过，28.65 秒。仅覆盖所列选集，Windows 原生路径未验 |
| P1 独立验收范围 | partial | score.py 从干净 clone 重放，演示配对命令 | 校准执行红基线、定向和全套指定测试及额外断言。普通 CLI 未强制每次具备独立评分器 |
| P2 脚本对照 dd4f435 | done | reports/upgrade-evaluation，演示配对命令 | 各 2/2，限定名命中 0/2 变为 2/2，无修复率提升证据 |
| P2 独立仓库与合成盲题 | blocked | 缺许可已核且可运行的新快照、独立命题和评分冻结 | 尚未运行隐藏测试，不能由公开校准推断 |
| P2 付费对照 | not-started | 演示中列出待审批单题命令 | 本轮零模型请求，完整对照仍需材料、价格和授权 |
| P3 文档审计 | done | 本页、ADR、demo.md、interview-notes.md | 评分器、输入和各题 patch 的 SHA-256 已按 Git 暂存字节核验 |

扩大回归时发现 pytest 尾部摘要破坏原截断标记位置，出现 335 通过、1 失败、1 跳过。98dfe37 保留摘要并恢复末尾标记后重跑通过。未改写历史成绩。CP12 固定脚本 12/12，真实 R6 为 2/12、R7 为 4/12。Repair100 的 96/100 仅为表达式诊断。Django 四个公开实例首轮 3/4，调整后 4/4，相关测试 62 项通过，未跑完整官方隐藏测试。这些历史记录与本轮样本分别统计。
