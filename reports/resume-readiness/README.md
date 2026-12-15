# CodePilot 投递验收 · 2026-12-15

## 范围与结论

起点 d95d606c82f63a625f6ce223c52e85be31deb453，工作树干净，和已核实的 origin/master 缓存一致。推荐 CLI run、chat 与原审批图，历史实验入口仅用于复现。P0-A done，P0-B partial，P1 partial，P2 not_started。自主修复未达标。两次测量都没有补丁，不能宣称修复率提升或成功交付。

历史 pytest-5495 两版各两次读取失败。旧报告仅有工具名、成功标志和退出码，路径、参数和拒绝阶段均 unknown。9b51487 在 ReadFileTool 返回错误类别、相对路径摘要、参数是否合法和纠正后能否重试。Agent 把提示放进工具观察。摘要用于关联，不可当匿名保证。策略提前拒绝和传输异常不属于此工具内分类。未改审批、预算、请求未决和补丁未决规则。

## 离线验证

NN 环境首次 smoke 的临时目录缺少父目录，2 通过、14 setup errors。新建 .tmp 后 tests/test_runtime_v2.py 16 通过。tests/test_read_diagnostics.py 五项在修改前均因缺 category 失败，修复后纳入下列选集。Windows 检出和默认 Git 归档均 199 通过、1 失败、1 跳过，外仓写回用例的 git diff --check 报 CRLF 尾部空白。仅对归档指定 core.autocrlf=false 后 200 通过、1 跳过，26.76 秒。跳过 Windows 原生路径测试。宿主 CRLF 差异仍在。以下命令在项目根目录执行。

~~~powershell
$d=New-Item -ItemType Directory -Path .tmp/lf-$(New-Guid)
git -c core.autocrlf=false archive --format=tar --output="$d/src.tar" HEAD codepilot server tests pyproject.toml evals/public_cases evals/manifest.py evals/cases/parse-config/repo evals/skills
if($LASTEXITCODE){throw 'archive'}
docker run --rm --pull=never --network none --read-only --tmpfs /tmp:rw,nosuid,size=1g --mount "type=bind,source=$d,target=/workspace,readonly" -w /tmp -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 --entrypoint sh codepilot-runner:0.1 -ec 'mkdir /tmp/src && cd /tmp/src && tar xf /workspace/src.tar && python -m pytest -q --tb=short --basetemp=/tmp/pt tests/test_read_diagnostics.py tests/test_agent.py tests/test_run_graph.py tests/test_runtime_v2.py tests/test_cli_e2e.py tests/test_repository_tools.py tests/test_model.py tests/test_tool_registry.py tests/test_tracing.py'
python -m pytest tests/test_readiness_guard.py -q --tb=line
~~~

第二条在 NN 中 10 通过。含请求和 token 硬停、未知请求禁止重发、敏感字段拦截和换行反例。没有运行全仓测试。

## 公开缺陷开发诊断

本机已有 MIT 许可 pytest 源码。5413 提取 ExceptionInfo 的 value 和 __str__，5221 提取 fixtures.py 的 FixtureDef 构造器与 python.py 的显示函数。适配层提供依赖替身，评分侧另建文件运行 pytest。两题都在禁网 Docker 中得到退出码 1 和失败断言。代码摘录与中文任务可见，评分与额外断言不放入模型工作树。脚本限制路径、模型请求和成本，在新 clone 应用非空补丁后再测。此次没有可保留的非空 diff。未使用完整上游依赖、官方隐藏测试或 SWE-bench 全量 harness。题目、摘录和断言由同一执行者准备，同属一个项目，不能当独立盲测或跨仓泛化。

| 阶段 | 题号 | 结果 | 模型请求 | 已知输入/输出 token | 可见/附加套件退出码 | 毫秒 | 估算或预留（元） |
|---|---|---|---|---|---|---|---|
| 首轮 | 5413 | error | 1 | 1217/117 | 1/1 | 9375 | 0.00379125 |
| 首轮 | 5221 | error | 1 | 1240/216 | 1/1 | 5047 | 0.004734 |
| 定向复测 | 5413 | error | 2 | 2715/591 | 1/1 | 10281 | 0.01142775 |
| 定向复测 | 5221 | error | 2 | 1240/232，缺第二次 | 1/1 | 6547 | 0.324 上限 |

首轮 2e3b853 对应 frozen.json、first.json，0/2。两题的三次读取均成功，随后本地拦截。已独立复现序列化换行误报：Python 行尾字母加冒号再换行，JSON 转义后可被盘符正则命中。未保存原请求，无法断定历史各行触发子条件。新增反例先 2 失败、8 通过。7a5a132 对解码字段检查同一规则，包括工具参数。定向复测对应 decoded-freeze.json、targeted.json，0/2。除运行脚本外两份清单相同。5413 已无本地拦截，仍未调用修改工具。5221 后续结果未确认且记录本地拦截，不再发请求。更细原因未知。两组各 error 2，其余 success、partial、abstain、budget_blocked、not_run 均为 0。未合并分母。

每轮模型标识 deepseek-v4-flash，每题 6 请求、36000 合计 token、每次最多输出 1536，每轮预留 0.648 元。每次执行前校验项目历史、余额、pending 和冻结清单。估算每百万输入 2.25 元、输出 9 元，未知请求保守按整题上限入账。两组合计扣减 0.343953 元，非服务商账单。没有从工具失败推断模型质量。宿主 Python 依赖、镜像 ID、命令和哈希见清单。模型和工具正文未发布。

仅复现红基线时，在新副本将 CP_PUBLIC_CASES 指向含两个 pytest-dev__pytest-编号/repo 的已核验公开快照，使用对应提交的 python -m scripts.readiness_eval freeze。此命令独占创建清单，已有清单时拒绝覆盖，在仓库根目录可用下列命令指定新输出位置，无需删除旧清单。

~~~powershell
python -c "import tempfile,pathlib; import scripts.readiness_eval as r; r.OUT=pathlib.Path(tempfile.mkdtemp()); print(r.OUT); r.main('freeze')"
~~~

付费 execute 仅用于此次受控运行，要求真实项目账本、授权配置和实时余额。已入账运行不可重放。

## 复测后离线核查

发现两处可复现的评测器问题。原名单按字符串匹配，导致 ./exception_info.py 被拒。现在只去掉一个 ./ 前缀，仍需精确命中冻结文件名。仅修路径后，脚本回复在成功读取后提前给出文本结论，任务以 error 结束。prepare 已确认 pytest 一项断言失败，但构造 Task 时遗漏了 baseline_test_observation。补入固定脱敏事实后，Agent 能使用原有的有界恢复分支。未修改运行时重试次数或付费额度。

以下离线命令使用 NN 环境、已核验的 CP_PUBLIC_CASES 路径、Git 和本机已有的禁网镜像。临时目录父目录需已存在。

~~~powershell
$env:CP_OFFLINE_CONTROL='1'
python -m pytest tests/test_readiness_control.py tests/test_readiness_guard.py tests/test_read_diagnostics.py -q --tb=line --basetemp .tmp/ctl-$(New-Guid)
~~~

23 项通过，13.55 秒。包括七个越界或无效路径反例。5413 控制链 1/1，五次脚本回复，外部模型调用零。真实工具读取、提前结束后恢复、含换行参数的 apply_patch、run_tests、非空补丁在新 clone 应用、可见和附加套件均退出 0。脚本预知修复，此结果仅证明控制路径。未验证真实供应商协议或真实模型会选择同一修改。无法据此判断旧请求的失败原因。

首轮和定向复测仍各 0/2，历史清单与 JSON 原样保留。复现历史脚本分别使用 2e3b853、7a5a132。当前脚本哈希变化，旧冻结清单会阻止再次付费执行。
