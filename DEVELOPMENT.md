# CodePilot Lite

[运行时升级验收](docs/architecture-audit.md) · [离线复现与审批恢复](docs/demo.md) · [架构决策](docs/adr-runtime-v2.md) · [项目讲解](docs/interview-notes.md)

禁网回归选集通过 336 项，跳过 1 项 Windows 路径测试。两道合成题的限定名命中从 0/2 到 2/2，新旧脚本修复均为 2/2。[配对报告](reports/upgrade-evaluation/README.md) 不衡量真实模型成功率。

面向 Python 仓库的代码修复 Agent 原型。它通过 OpenAI 兼容接口调用模型，使用注册工具搜索、读取和修改仓库文件，在独立 Git 工作副本中运行 pytest，并记录 JSONL 轨迹和结果。

## 对话式修复

在已配置模型、Docker 和 codepilot-runner:0.1 的环境中，从 CodePilot 根目录运行以下命令。把路径换成待修复的 Git 仓库。

```cmd
python -m codepilot chat --repo E:\trial\basic-bug-demo-2
```

先说观察到的行为，再补充预期。例如“商品小计满 100 元仍收取 5 元运费”。对话阶段仅讨论输入内容，最近 12 条消息会发送给已配置的模型。不要输入密钥或私有数据。

输入 /fix 查看草稿。输入完整修订要求可替换草稿，再次 /fix 后输入“确认”才执行。工具会在隔离工作区读代码、生成补丁并运行测试，相关代码可能进入模型上下文。默认测试命令为 `python -m pytest -q`，启动对话时可通过 `--test-command` 指定。查看差异后输入“写回”或“拒绝”，回车保留待审批状态。输入 `/clear` 清空对话，`/exit` 退出。

LangGraph 管理模型、工具、请求重试及终止路由。外层工作流保留 SQLite 检查点和写回审批。

### 额外测试

安装 server 和 dev 依赖后运行 `python -m pytest tests/test_chat_remote.py -q`。默认仅测试本地对话和回环 TCP。以下两项需显式配置。

- 设置 `CP_PAID_CART=1` 后运行 `python -m pytest tests/test_chat_remote.py -k paid_cart -q`，使用真实模型与 Docker 修复两个模块。
- 仅在专用测试接收端配置 `example/repo`，关闭执行 worker。将 HTTPS 完整路径（含 /webhooks/github）和独立测试密钥分别放入环境变量 `CP_TEST_WEBHOOK_URL`、`CP_TEST_WEBHOOK_SECRET`。运行 `python -m pytest tests/test_chat_remote.py -k remote_signed -q`，检查错误签名、正确签名和重复投递。该测试会在接收端创建一条合成任务。

### 终端快捷键

交互式终端支持 Tab 命令补全、↑ 回看输入、Esc 后按 Enter 插入换行。输入 `/status` 查看当前仓库、模型与对话 token 计数，`/help` 查看命令。状态栏只统计本次对话收到的用量，修复任务单独显示。管道输入使用纯文本模式。

### 2026-12-13 本地开发集回归

- 100 个合成 Python 表达式修复样例覆盖数字、文本、集合、排序、计费、日期、矩阵及组合算法。离线测试使用参考补丁，核对失败基线、精确替换和修改后行为。运行 `python -m pytest tests/test_repair100.py -q`。
- 真实模型表达式诊断首轮 96/100，4 个失败项各单独补测一次后 100/100，共 38 次请求、24.28 秒。仅发送要求、错误表达式和示例输入。模型输出在无网络只读容器评分。这组数据不能代表完整仓库自主修复率。
- Django 四个公开 SWE-bench 实例的指定回归测试首轮 3/4，调整后同批重跑 4/4，相关测试类合计 62 项通过。各题使用相应源码和可见测试，共用 django-10924 镜像。未执行官方全量 harness，未覆盖所有隐藏测试。
- 以下命令会产生模型费用。Django 命令要求本地已有对应 CP2 源码、可见测试及指定镜像。每轮使用新的隔离目录。

```cmd
python -m scripts.run_repair100 --execute
python -m scripts.run_django_batch ..\codepilot-safe-validation\evals\public_cases\cp2\cases 10924 11001 11099 11133 --execute
```

## 解决的问题

大型代码库中的缺陷常跨文件、测试和项目约束，人工定位与回归验证耗时，也容易误改源仓。CodePilot 用隔离工作副本、定向测试和预算门控控制写回风险、验证补丁并限制模型费用；工具轨迹支持复核调用过程。

本候选仅包含已审查运行源码、依赖清单、必要测试和 CP-3/CP-4 阶段摘要。它不包含隐藏测试、holdout、历史 reports、账单导出或完整评测集。

## 架构

```text
工程师任务
  -> CLI 与 ModelClient
  -> Agent: 请求 -> 校验工具调用 -> 执行工具 -> 观察 -> 继续或结束
  -> 独立 Git 工作副本
  -> 受限 Docker pytest
  -> RunResult、JSONL trace、补丁差异
```

`ToolRegistry` 负责向模型提供工具 schema，并校验和分发调用。Agent 只在最新完整测试通过后报告成功。默认只保留隔离工作副本；需写回时显式指定 `--apply-to-repo`。增加 `--auto-approve-writeback` 后，CodePilot 会在完整测试通过、补丁复核和写回前重验通过后，在同一次运行内自动写回。

## GitHub Webhook 与隔离任务队列

构建本地测试 runner 镜像：`docker build --pull=false -f Dockerfile.runner -t codepilot-runner:0.1 .`。基础镜像须已在本机缓存；构建阶段安装项目、pytest、Git 与 tar。普通 CLI 测试容器无网络、只读挂载仓库、使用非 root UID 和资源限额。Webhook warm-pool 容器无网络、只读根文件系统；工作区位于容器专属 tmpfs，不挂载宿主路径。

可选服务入口为 `server/app.py`。在同一个 Python 环境运行 `python -m pip install -e ".[dev,server]"`，再执行 `python -m pytest tests/test_webhook_api.py tests/test_webhook_body.py tests/test_webhook_queue.py tests/test_webhook_api_asgi.py tests/test_concurrent_worktree_webhook.py -q`。依赖版本范围见 `pyproject.toml`：FastAPI `>=0.115,<1`、HTTPX `>=0.27,<1`、Uvicorn `>=0.34,<1`、pytest `>=8,<10`。配置 `CODEPILOT_GITHUB_WEBHOOK_SECRET`、JSON 对象 `CODEPILOT_REPOSITORY_ALLOWLIST`（仓库名到本地路径），再运行 `uvicorn server.app:app`。`POST /webhooks/github` 验证 `X-Hub-Signature-256`，按 delivery ID 幂等写入 SQLite；`GET /tasks/{task_id}` 返回任务状态。`CODEPILOT_MAX_PENDING_TASKS` 设置 queued backlog 上限，默认 1000，允许范围 1–1,000,000；满载返回 HTTP 429 和 `Retry-After: 1`。容量只计算 queued，不计算 running；任务被 Worker 领取后即可接收新任务。Issue/PR 的受支持动作会进入队列；失败的 `check_run`、`check_suite` 也会触发任务，畸形 CI 嵌套字段返回 400 且不入队。

默认只排队，不启动模型 Worker。明确设置 `CODEPILOT_ENABLE_WEBHOOK_WORKERS=1` 且为每个仓库配置固定 `CODEPILOT_TEST_COMMANDS` 后，最多两个 Worker 会为任务建独立 Git worktree，再调用既有 Agent。Webhook 默认使用一次性容器。显式开启实验温池时，每个 CLI 进程预热一个测试容器；每次 `run_tests` 租用一只全新容器，流式复制源码快照后执行，测试结束即销毁并后台补池，不跨任务复用。复制会排除 `.env`、凭据目录、私钥文件和本地缓存，并限制快照大小与文件数。归档失败会关闭输入流并回收 `docker exec tar` 子进程；复制超时会终止并回收子进程，再销毁租用容器。该路径通过 `CODEPILOT_WARM_SANDBOX_POOL=1` 启用；池不可用时退回一次性 Docker 容器。普通 CLI 默认也使用一次性 `docker run`。Webhook 进入 `GitHubTaskRunner` 后，会生成 `PR_SUMMARY.md`、完整 `changes.patch` 和本地 dry-run 回执；patch 包括 staged、unstaged 与未跟踪文件，worktree 删除后仍可审阅。PR 摘要的 AST impact 对比 HEAD 与工作树，只列文件限定的新增、修改或删除顶层 Python 定义；它是静态提示，不覆盖动态调用或非 Python 影响。兼容字段 `ast_top_level_symbols` 仍列变更文件中的全部顶层定义。`MockGitHubAPIClient` 不发外部请求、不创建真实 PR、不推送分支或合并。没有明确测试退出码时，PR 摘要标记 not ready。SQLite 任务连接在提交/回滚后显式关闭；worktree 创建失败时 runner 仍尝试清理。Webhook 模块包含在安装包中；部署时须把服务放在身份认证入口之后。

2026-12-08 使用本机缓存的 `python:3.12-slim` 构建 `codepilot-runner:0.1`，未拉取基础镜像。受限容器重点回归 42 项通过；固定脚本模型 CLI 修复实跑经 Docker runner 完成，exit code 0、API 请求 0。温池相关命令、源码过滤、故障回退与队列回归 52 项通过；真实 Docker warm-pool 冒烟 4/4 通过。全套经新池路径运行：396 passed、1 skipped（原生 Windows 路径解析），39.84 秒。另用 1 MiB 以下追踪仓库快照跑冷/热各 5 轮单测对照：一次性容器中位数 1,573 ms，温池中位数 1,095 ms（低 30.36%）；温池初始化 292 ms。两组各 5/5 通过；但温池 P95 为 1,992 ms，冷容器为 1,745 ms，样本不足以证明尾延迟改善。该单测试验只测本机启动/复制路径，不代表真实修复任务吞吐或生产负载；原始数据见[基准报告](docs/learning/docker-sandbox-pool-benchmark-2026-12-08.json)，复跑脚本为 `scripts/benchmark_docker_sandbox_pool.py`。GitHub 提交器仍为本地 mock，不创建真实 PR。Agent 报告没有结构化 `root_cause` 字段时显示 `not_recorded`，不把自由文本冒充根因。

2026-12-09 在同一本机镜像上重新跑冷/热各 5 轮。两组均 5/5 通过；冷容器中位数 1,121 ms，温池 1,195 ms（温池慢 6.56%），P95 分别为 1,225 ms 与 1,907 ms。温池初始化 275 ms 未计入单次值；本轮容器内网络调用 0、模型调用 0。新旧两轮中位数方向相反，不能声称温池有稳定提速；当前微型用例下，源码打包/流式复制成本抵消了容器复用收益。新报告为[2026-12-09 基准](docs/learning/docker-sandbox-pool-benchmark-2026-12-09-r1.json)。

2026-12-09 合成 Webhook 任务 Docker 验收：任务先在基线测试失败，再经隔离 worktree 修复；本机 Docker 容器实际运行测试并通过，配置 `--network none`、只读根文件系统。任务状态 `succeeded`，PR mock dry-run `ready_for_review`，外部 API 调用/写入为 0。报告：[Docker Webhook PR E2E](docs/learning/docker-webhook-pr-e2e-2026-12-09-r1.json)。这是本地合成单文件任务；不证明模型能力、真实 GitHub PR 或宿主内核网络隔离。

2026-12-09 并发 Docker 验收：3 个签名 webhook 任务入队，伪签名请求返回 401；2 个 Worker 同时处理前两项，worktree 与容器名各自唯一且均清理，Docker 配置 `--network none` 和 `--read-only`。两项 Docker 测试 exit code 0、两份 PR dry-run `ready_for_review`，第三任务因双槽饱和留队。报告：[Webhook 并发隔离](docs/learning/docker-webhook-concurrency-2026-12-09-r1.json)。验证使用内存路由调用和合成修复 handler，不含 TCP listener、Agent/模型调用；Docker 参数不证明宿主内核级隔离。

SQLite 队列重启回归：创建新 `TaskStore` 后，已入队任务仍可查询；重复 delivery ID 返回原 task，不重复建单。Webhook queue/body 定向测试 36 passed；宿主 Python 3.14 FastAPI/TestClient 合同 6/6 passed，覆盖 HMAC、allowlist、任务状态和默认关闭 Worker。并发 Docker 证据仍只覆盖内存路由与合成 handler，不代表并发 TCP/ASGI、真实 Agent 或生产流量验收。

ASGI 并发/满载回归：`python -m unittest tests.test_webhook_api_asgi -v` 用 HTTPX `ASGITransport` 并发提交 3 个签名请求并拒绝伪签名；两个 Worker 槽满时第三项留在 SQLite。队列满载返回 429 和 `Retry-After: 1`；Worker 领取任务释放 queued 槽后，重试成功。测试不启动 TCP，不代表真实容器并发、Agent 或外部 GitHub 验收。

2026-12-10 将双 Webhook 并发隔离验收独立为 `tests/test_concurrent_worktree_webhook.py`。用例并发提交两条签名事件，检查 worktree/container 名独立、容器命令禁网且只读、PR dry-run 回执无外部写入，并验证成功/失败任务都清理 worktree。修复测试轮询只等 `running` 状态导致任务仍在 `queued` 时提前退出的竞态。宿主权限下 5 个 Webhook pytest 文件共 46 项通过；新用例单独 1 项通过。该测试走内存路由与 mock runner，不是 TCP/Docker 实测。

同日独立复跑 r2 也为冷/热各 5/5 通过：冷中位数 968 ms、P95 1,352 ms；热池中位数 1,211 ms、P95 3,724 ms，热池中位数慢 25.08%。r1、r2 均未观察到该微型负载上的热池提速；小样本不能外推到更重任务。报告：[r2](docs/learning/docker-sandbox-pool-benchmark-2026-12-09-r2.json)。

CLI 可用 `--result-json <path>` 输出有界机器摘要，Webhook runner 用该文件读取测试退出码、用量和耗时，不再解析本地化终端文本。摘要中的 Agent 说明经过常见密钥格式脱敏，并标为未核实；没有结构化根因时仍显示 `not_recorded`，不会把自由文本冒充根因。

Docker runner 使用 `--pull never`：启用 Worker 前需预先构建或拉取可信镜像。任务启动时不会让 Docker 临时下载缺失镜像。

2026-12-09 离线 Docker 回归：本地 `codepilot-runner:0.1` 镜像（Linux/amd64，`sha256:63ab657a3fb781be42c7b5955c3a63b0fd395c938c16d359bbe56bdf861ae9a5`），`--network none`、只读 checkout、容器内 `/tmp` 可写副本、`--rm`。安全测试集结果 **391 passed、1 skipped、15 deselected，28.13 秒**；排除项为 2 项读取 private gold、1 项加载仓库 `.env`、11 项把临时目录固定写到只读 checkout，以及 1 项依赖缺失 CP2 manifest 的测试。另把这 11 项在可写副本中单独运行，**11 passed、23 deselected，0.42 秒**。首次只读挂载全跑时，这 11 项因路径权限失败，另 1 项因 manifest 缺失失败；之后分别在可写副本通过和按缺失物料排除。跳过项需要原生 Windows 路径解析。没有模型、网络、Docker socket 或 GitHub 调用。可复核汇总见[离线 Docker 安全测试报告](docs/learning/docker-offline-safe-suite-2026-12-09-r1.json)。这些结果不覆盖被排除测试，也不等同 TCP、生产容器隔离或真实 GitHub 验收。

## 环境准备

需要 Python 3.11 或更高版本，以及 Docker Desktop Linux 容器模式。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
Copy-Item .env.example .env
```

编辑本机 `.env`：

```env
LLM_API_KEY=填入本机密钥
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-v4-flash
LLM_TIMEOUT_SECONDS=60
LLM_MAX_COMPLETION_TOKENS=1024
```

`.env` 已被 Git 忽略。不要把密钥放入命令行、测试容器或提交内容。API 请求会产生费用。

首次运行 Docker 测试前构建受限镜像（需本机已有 `python:3.12-slim`）：

```powershell
docker build --pull=false -f Dockerfile.runner -t codepilot-runner:0.1 .
```

## 运行 Agent

```powershell
python -m codepilot run `
  --repo <目标仓库> `
  --task "修复指定问题并运行相关测试" `
  --test-command "python -m pytest tests -q" `
  --execution docker `
  --docker-image codepilot-runner:0.1
```

默认总 token 预算为 64,000；`--max-tokens` 可覆盖单次运行预算。要在同一次成功运行中自动写回源仓库，增加 `--apply-to-repo --auto-approve-writeback`。自动写回仍要求源仓库没有已跟踪改动；未跟踪文件会保留，若补丁与同名文件冲突则拒绝应用。写回前 CodePilot 会重新运行完整测试。

运行副本与源仓库隔离。模型只能调用已注册工具；测试命令受 pytest 策略限制。Trace 不保存源码、补丁正文、标准输出、标准错误或密钥值。测试容器无网络并受资源限制，但 Docker Desktop 和宿主内核仍处于信任边界。

## CP-3/CP-4 离线验证

```powershell
python -m pytest `
  tests/test_agent.py `
  tests/test_cli_e2e.py `
  tests/test_repository_tools.py `
  tests/test_run_graph.py `
  tests/test_security.py `
  tests/test_skills.py `
  tests/test_skill_ablation.py `
  tests/test_tracing.py -q
```

CP-4 固定 fixture 只验证 Skill 输入契约、工具白名单、预算和退出条件投影。它不调用模型，不能证明真实修复成功率、费用或耗时。

## 许可与阶段状态

原项目没有提供项目级 `LICENSE` 文件或明确许可声明。本候选不擅自添加许可；发布或允许第三方复用前，项目所有者需要确定许可。

CP-2 真实模型与 baseline 评测仍被项目级用量、余额和完整预算证据阻断。此候选不含 CP-2 隐藏测试或账单对象。

架构与安全边界见[架构说明](docs/architecture.md)和[安全限制](docs/security-limitations.md)。阶段证据见[净发布候选摘要](docs/learning/release-cp3-cp4-summary-2026-11-16.md)。

## CP12 合成 oracle 校准

`evals/synthetic_cp12/` 冻结 12 道公开合成修复题。运行 `python scripts/run_cp12_agent_mock.py --output reports/cp12-agent-scripted-oracle-2026-12-01.json`，可用本地人工 oracle 和固定 scripted provider 驱动真实 Agent、工具注册表、独立工作区与测试流程。2026-12-01 结果为 12/12 基线失败、12/12 Agent scripted-oracle 校准通过；每题 7 次固定 provider 响应，模型调用和网络调用均为 0。逐题结果见[校准报告](docs/learning/cp12-scripted-agent-report-2026-12-01.json)。

此结果只验证 Agent 工具链能按预设步骤执行补丁并验证测试，不衡量模型修复能力、成功率、费用或耗时。题目公开，运行使用本地人工 oracle，故不是盲测。`evals/synthetic_cp12/private_gold/` 被 Git 忽略；运行者须自行准备对应 oracle 文件，不能提交或上传 gold。真实模型基线仍受预算核对和独立盲题缺失阻塞。

2026-12-02 在安全发布分支复跑同一冻结集：12/12 基线测试失败，12/12 scripted-oracle Agent 修复通过；84 次固定 provider 响应，模型/网络调用 0。脱敏汇总绑定源码 SHA `40d4b6e` 与 manifest 哈希；原始逐题产物和工作区只保存在本地 `.tmp/`。这仍是公开合成校准，不是模型准确率或盲测。详见[复跑记录](docs/learning/cp12-scripted-run-2026-12-02.md)和[聚合报告](reports/cp12-scripted-summary-2026-12-02.json)。

## CP12 真实模型运行（未通过）

2026-12-03 R7：按 ¥30 项目总上限和 ¥3.888 单次最坏预留重跑同一冻结 12 题；实时余额预检通过。12/12 基线失败，fixture 测试 12/12 通过，Agent 正常完成 4/12；7/12 模型请求错误仍不可分类，1/12 因 `request_and_finalization_reserve` 被预算拦截。共 72 次请求，输入/输出 207,668/6,358 tokens，估算 ¥0.524475；项目累计剩余 ¥23.17510273。测试通过不等于 Agent 正常完成。逐题报告为本地运行产物；不包含密钥或 gold。

2026-12-03 R6：12/12 基线失败，修复后 fixture 测试 12/12 通过；Agent 正常完成 2/12，9/12 为 `model_request_error_unclassified`，1/12 因 `request_and_finalization_reserve` 被预算门控拦截。未记录原始错误正文，9 个模型错误根因不可分类。共 72 次请求，输入/输出 207,736/6,271 tokens，估算 ¥0.523845，按 12 次 fixture 尝试计算平均 ¥0.04365375/题（不是平均成功修复成本）。运行 cap ¥3.888，剩余总 cap ¥3.69957773，账本 `pending_run` 为空。测试通过不等于 Agent 完成。首次通过率、平均迭代数和 `suggest_tests` 节省不可计算；报告没有对应字段。

后续评测只新增脱敏 `model_failure_diagnostic`（异常类、HTTP 状态、分类码），不保存响应正文、URL 或密钥。R6 旧运行没有这些字段，不能事后推断 9 个失败原因；本轮未重发相同请求。

2026-12-03 针对 R7 的 7 个失败 fixture 做有界复测：首轮 42 次请求、¥0.30033675；后续在修复单题请求上限和专用评测预算后，相关失败题最终均正常完成，fixture 测试 7/7 通过。四轮累计 109 次请求、估算 ¥0.794016；单轮最坏预留均受预算账本限制，项目 cap ¥30，最新账本余 ¥22.38108673。一次 36,000-token 单题上限复跑中 4 题仍被请求预留拦截；提高至 48,000 后 4/4 完成。另将专用评测技能上限从 24,000 提至 32,000，剩余 2 题 2/2 完成。结果来自同一公开冻结题集的重复非盲运行，不代表盲测或生产成功率；详见[CP12 定向复测记录](docs/learning/cp12-diagnostic-retests-2026-12-03.md)。

2026-12-02 在同一冻结的 12 道公开合成题上运行 5 轮，均非盲测。R1–R5 共 60 次 fixture 尝试、293 次模型请求，估算费用 ¥2.10604275。Agent 仅有 6/60 次正常结束且复测通过；fixture 测试为 57/60 通过。两项指标不可互换，也不代表独立题目成功率或生产泛化。R5 单轮为 4/12 正常完成、3/12 预算拦截、5/12 模型请求错误；测试 12/12 通过仍未达到 Agent 验收。分轮结果见[脱敏汇总](docs/learning/cp12-real-model-runs-2026-12-02.csv)和[失败分析](docs/learning/cp12-real-model-failure-analysis-2026-12-02.md)。原始逐题报告、账单 CSV、余额和本地预算账本不提交。

历史 CP12 评测使用过 32,000-token 专用上限；当前普通运行和内置修复技能默认上限为 64,000 tokens，`pytest-failure-triage` 与 `synthetic-repair-eval` 默认最多 16 个模型步骤。新 runner 在脱敏报告中记录预算上限、观测计数和白名单数值轨迹；不保存提示、工具参数、测试输出或补丁正文。历史运行无轨迹，R1–R4 的具体预算根因仍未知；R5 的 5 个模型错误仍未分类。`suggest_tests` 耗时节省尚未测量，不作简历量化结论。

现有 `eval_results` CSV 有 12 行，但不含首次通过标记、迭代次数定义或 `suggest_tests` 耗时列。因此首次通过率、平均修复迭代数和节省时间均不可计算；不从 steps 或总耗时推算。

R6 逐题原因码中，9 个 `model_request_error_unclassified`：synthetic-01、02、03、04、06、07、10、11、12；无法从脱敏证据判定根因。synthetic-08 因 `request_and_finalization_reserve` 被拦截。R6 剩余 2 题 Agent 正常完成。不得把模型错误类别扩写成具体 provider 或提示问题。

隔离工作副本、受限工具与测试门禁用于限制模型可改范围并验证补丁；结构化工具/预算轨迹支持追溯数值阶段。CP12 scripted-oracle 另验证预设工具流程和测试闭环，但它使用人工 oracle，不证明真实模型修复能力。

R6 报告虽有 12 个 `steps`（均值 6.75）和 `suggest_tests_elapsed_ms`（总计 393 ms、均值 32.75 ms），但前者是 Agent 总步骤，不是修复迭代；后者只是观测耗时，没有对照基线，不能算节省比例。两者均不替代上述不可计算指标。

2026-12-03 三倍预算改动后，全量套件以本机 Git 子进程权限运行结果为 **336 passed**（49.93 秒）。受限隔离重跑曾有 324 passed、12 failed；失败均发生于 Windows Git/MSYS 临时目录访问（`NtCreateDirectoryObject` 权限拒绝）。

2026-12-10 重新运行本机 Docker Webhook E2E。单任务基线测试 exit 1，修复后 exit 0；任务状态 `succeeded`，PR mock dry-run 为 `ready_for_review`。并发场景拒绝伪签名，接受 3 个任务；2 个 worker 各自运行独立 worktree/容器，测试均 exit 0，第三项留队，worktree 均回收。两项报告均为合成 fixture、无模型/GitHub API 调用；Docker `--network none`/`--read-only` 只证明配置，不证明宿主内核隔离；Webhook 通过内存路由，不是 TCP listener。报告：[单任务 E2E](docs/learning/docker-webhook-pr-e2e-2026-12-10-r1.json)、[并发 E2E](docs/learning/docker-webhook-concurrency-2026-12-10-r1.json)。

2026-12-10 只读 checkout 回归修复：Webhook 测试先前把临时目录建在仓库 `.tmp/` 或仓库根目录，导致只读源码挂载下失败。现改用系统临时目录并由测试回收。现有 `codepilot-runner:0.1` 镜像中，无网络、只读根文件系统、源码只读挂载，Webhook/API/队列/worktree/沙盒池专项 **63 passed**；其中 ASGI/并发专项 **4 passed**。本地 loopback TCP smoke 另验证签名 Webhook 返回 202、任务查询返回 200/queued；Worker 关闭。以上均为合成测试，不验证真实 Agent、GitHub API 或宿主内核隔离。详见[只读沙盒回归记录](docs/learning/docker-webhook-readonly-temp-2026-12-10.md)。
