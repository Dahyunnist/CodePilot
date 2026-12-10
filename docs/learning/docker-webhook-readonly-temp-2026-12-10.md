# CodePilot Webhook 只读沙盒回归（2026-12-10）

## 问题与修复

Webhook ASGI/API 测试原先将临时数据库目录建在仓库 `.tmp/`，队列/worktree 测试将临时仓库建在 checkout 根目录。只读源码挂载时，这些测试无法创建目录。

测试现在通过 `tempfile.TemporaryDirectory()` 使用系统临时目录，并在测试结束时回收。产品代码未变。

## 复测

- Docker 镜像：`codepilot-runner:0.1`
- 镜像 ID：`sha256:63ab657a3fb781be42c7b5955c3a63b0fd395c938c16d359bbe56bdf861ae9a5`
- 运行边界：`--network none`、只读根文件系统、checkout 只读挂载、仅 `/tmp` 可写；容器退出后删除。
- 全专项：`test_webhook_queue.py`、`test_webhook_dependency_contract.py`、`test_webhook_body.py`、`test_webhook_api_unittest.py`、`test_webhook_api_asgi.py`、`test_webhook_api.py`、`test_concurrent_worktree_webhook.py`、`test_docker_sandbox_pool.py`。
- 全专项结果：**63 passed**，1.92 秒。
- ASGI/并发焦点先独立复测：**4 passed**，0.62 秒。
- 宿主 NN Python 的队列与依赖合同：**27 passed**，8.07 秒。
- 模型请求：0；GitHub API 请求：0。

## Loopback TCP smoke

在同一无网络容器内启动 Uvicorn，绑定 `127.0.0.1`，使用合成签名 POST `/webhooks/github`，再 GET `/tasks/{task_id}`。结果：Webhook HTTP 202；任务状态 HTTP 200，`queued`。Worker 关闭；未访问外网、模型或 GitHub。

这只证明 HTTP listener、签名校验、入队和状态查询链路可用；不验证 Worker 实际运行修复、真实 Agent 或 PR 创建。

## 边界

ASGI 测试仍使用内存路由；loopback smoke 单独覆盖 TCP listener。Docker 参数只证明配置，不证明宿主内核隔离。合成 mock 不代表真实 Agent 修复质量或 GitHub PR 创建能力。
