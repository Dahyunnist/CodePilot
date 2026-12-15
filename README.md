# CodePilot

给 CodePilot 一个有失败测试的 Python 仓库，它会在独立的 Git 副本里定位问题、修改源码，并在 Docker 中运行测试。你可以先看补丁和测试结果，再决定是否写回。

[架构设计](docs/architecture.md) · [隔离和安全边界](docs/security-limitations.md)

[投递验收与失败分析](reports/resume-readiness/README.md) · [简历证据](docs/resume-evidence.md)

## 本地运行

准备 Python 3.11+、Git、Docker 和一个兼容 OpenAI 接口、支持工具调用的模型。 以下命令使用 PowerShell。

```powershell
git clone https://github.com/Dahyunnist/CodePilot.git
cd CodePilot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

构建测试镜像。首次使用时，复制配置模板并填写 `LLM_API_KEY`、`LLM_BASE_URL` 和 `LLM_MODEL`。

```powershell
docker build -f Dockerfile.runner -t codepilot-runner:0.1 .
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

## 试一次修复

仓库自带一个处理空字符串有误的配置解析器。把它复制到临时目录，建立独立的 Git 基线，先看哪条测试失败。

```powershell
$demo = Join-Path $env:TEMP ("codepilot-" + [guid]::NewGuid())
Copy-Item evals/cases/parse-config/repo $demo -Recurse
git -C $demo init
git -C $demo add .
git -C $demo -c user.name=Demo -c user.email=demo@example.invalid commit -m "Demo baseline"
Push-Location $demo
python -B -m pytest -q -p no:cacheprovider
Pop-Location
python -m codepilot chat --repo $demo
```

在对话里描述预期行为。

> 配置解析器收到空字符串时应返回空字典。请保留非法输入的行号提示，只修改实现，运行全部测试。

输入 `/fix` 查看任务草稿，核对要求后输入「确认」开始修复。看完差异后输入「写回」或「拒绝」，回车可稍后决定。退出对话后，在原来的 PowerShell 窗口复核结果。

```powershell
git -C $demo diff
Push-Location $demo
python -m pytest -q
Pop-Location
```

## 用在自己的仓库

把 `$demo` 换成工作区干净的 Git 仓库路径。测试依赖需要预先装进镜像。LangGraph 管理工具调用、验证和审批，SQLite 保存可恢复的运行状态。

模型服务可能收到源代码片段及测试输出。仅在有权发送这些内容的仓库使用，避免输入密钥。

---

[开发记录与评测说明](DEVELOPMENT.md)

## 验证修复与审批恢复

[离线演示](docs/demo.md)说明如何复现审批中断与恢复。测试通过后仍需核对写回状态。

[演示指南](docs/demo.md) · [架构审计](docs/architecture-audit.md) · [评测记录](reports/upgrade-evaluation/)
