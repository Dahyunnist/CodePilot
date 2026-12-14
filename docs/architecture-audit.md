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
