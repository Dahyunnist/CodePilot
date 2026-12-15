# CodePilot 本地复现

在仓库根目录使用 PowerShell、Git 和 Python 3.11 以上版本。安装命令供有依赖来源的环境使用，本轮直接使用已有镜像。离线演示不需要密钥。请在不含私有配置的代码副本运行。

~~~powershell
python -m pip install -e ".[dev,server]"
python -m pytest -q tests/test_cli_e2e.py::test_webhook_approval_real_graph_clean_source
python -m pytest -q tests/test_runtime_v2.py tests/test_agent.py::test_interrupted_patch_is_never_blindly_replayed
~~~

第一条测试用合成 Git 仓库、脚本回复和进程适配器，执行真实审批图、SQLite 恢复与 pytest，检查只写任务树及本地 PR 工件。第二组覆盖拒绝、领取一次、测试文件保护及中断后禁止盲目重放补丁。宿主 pytest 只适用于可信合成仓库。以上测试已在下述套件中运行。

## 禁网回归

需要本机已有 codepilot-runner:0.1。下列命令只为公开源码副本使用，容器内仅复制列明文件。336 项通过，1 项 Windows 专用测试跳过。此选集排除了远程、真实模型和私有材料。

~~~powershell
docker run --rm --pull=never --network none --read-only --tmpfs /tmp:rw,nosuid,size=1g --mount "type=bind,source=$PWD,target=/workspace,readonly" -w /tmp -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 --entrypoint sh codepilot-runner:0.1 -ec 'mkdir /tmp/src && cd /tmp/src && tar -C /workspace -cf - codepilot server tests pyproject.toml evals/public_cases evals/manifest.py evals/cases/parse-config/repo evals/skills | tar -xf - && python -m pytest -q --tb=short --basetemp=/tmp/pt tests/test_agent.py tests/test_run_graph.py tests/test_webhook_queue.py tests/test_webhook_api_unittest.py tests/test_chat_remote.py::test_chat_clarifies_before_dispatch tests/test_chat_remote.py::test_chat_writeback_requires_explicit_decision tests/test_runtime_v2.py tests/test_result_report.py tests/test_model.py tests/test_repository_tools.py tests/test_workspace.py tests/test_security.py tests/test_execute.py tests/test_docker_sandbox_pool.py tests/test_tracing.py tests/test_webhook_api.py tests/test_webhook_api_asgi.py tests/test_tool_registry.py tests/test_cp2_materialization.py tests/test_cli_e2e.py tests/test_webhook_body.py'
~~~

## 固定脚本配对

依次使用 3cfe060、463911a、98dfe37 的源码，不切分支。新目录保留输入，终端 JSON 仅含公开合成证据。镜像 ID 与 final.json 不同时应单独记录。耗时随环境变化。

~~~powershell
$ErrorActionPreference = 'Stop'
$image = docker image inspect codepilot-runner:0.1 --format '{{.Id}}'
if (!$image) { throw 'missing local image' }
foreach ($ref in '3cfe060','463911a','98dfe37') {
    $rev = git rev-parse $ref
    $dir = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString('N')))
    git archive --format=tar --output="$dir/src.tar" $rev codepilot
    if ($LASTEXITCODE) { throw 'archive failed' }
    Copy-Item reports/upgrade-evaluation/score.py,reports/upgrade-evaluation/manifest.json -Destination $dir
    docker run --rm --pull=never --network none --read-only --tmpfs /tmp:rw,nosuid,size=512m --mount "type=bind,source=$dir,target=/input,readonly" -w /tmp -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 -e PYTHONPATH=/tmp --entrypoint sh $image -ec 'tar xf /input/src.tar && python /input/score.py "$0" "$1"' $rev $image
    if ($LASTEXITCODE) { throw 'review failed case' }
}
~~~

## 仅获批后使用真实模型（pending）

单个经审核的公开合成 Git 仓库 demo-repo，模型候选 deepseek-v4-flash。通过受控进程环境提供 LLM_MODEL、LLM_BASE_URL、LLM_API_KEY，勿在命令行放凭据。模型可收到任务、工具定义、所选源码和工具观察。排除私有材料、隐藏断言和预设修复。只对可信代码使用。

限 6 步，按每步一次格式纠错预留最多 12 次模型请求，合计 12000 token、180 秒。授权前按当时每百万 token 输入输出较高单价乘 0.012 估算，再计其他收费项。须确认服务端请求及金额硬限制、关闭额外重试并获批。价格、余额或用量不明时停止。本地估算不能保证供应商扣款上限。本轮未运行。

~~~powershell
python -m codepilot run --repo .\demo-repo --task "修复订单扣减时库存边界错误，保留现有接口" --test-command "python -m pytest -q" --execution docker --max-steps 6 --max-tokens 12000 --max-elapsed 180 --apply-to-repo
~~~

退出 3 时检查 diff 和测试记录。下列命令只选符合状态的一条。继续中断执行可能再次产生费用，必须先核对剩余额度。未知请求或写操作须人工查证。

~~~powershell
$id = Read-Host '运行 ID'
python -m codepilot resume --run-id $id --reject
# python -m codepilot resume --run-id $id --approve
# python -m codepilot resume --run-id $id --continue-run
~~~

以上用于普通 CLI 默认数据库。Webhook 的可信本机操作者应通过同配置的 GitHubTaskRunner 实例调用 runner.decide(store, task_id, approved=True) 或传 False，保留队列领取和本地工件交付。没有远程批准接口。不要通过重投事件恢复审批。
