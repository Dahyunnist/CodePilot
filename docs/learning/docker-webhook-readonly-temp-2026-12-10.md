# CodePilot Webhook 只读沙盒回归（2026-12-10）

## 问题与修复

Webhook ASGI 测试原先将临时数据库目录建在仓库 `.tmp/`，并发 worktree 测试将临时仓库建在 checkout 根目录。只读源码挂载时，这 4 项无法创建目录。

测试现在通过 `tempfile.TemporaryDirectory()` 使用系统临时目录，并在测试结束时回收。产品代码未变。

## 复测

- Docker 镜像：`codepilot-runner:0.1`
- 镜像 ID：`sha256:63ab657a3fb781be42c7b5955c3a63b0fd395c938c16d359bbe56bdf861ae9a5`
- 运行边界：`--network none`、只读根文件系统、checkout 只读挂载、仅 `/tmp` 可写；容器退出后删除。
- 命令目标：`tests/test_webhook_api_asgi.py`、`tests/test_concurrent_worktree_webhook.py`
- 结果：**4 passed**，0.62 秒。
- 宿主 NN Python 的队列与依赖合同：**27 passed**，8.07 秒。
- 模型请求：0；GitHub API 请求：0。

## 边界

Webhook ASGI 测试使用内存路由，不验证 TCP listener。Docker 参数只证明配置，不证明宿主内核隔离。合成 mock 不代表真实 Agent 修复质量或 GitHub PR 创建能力。
