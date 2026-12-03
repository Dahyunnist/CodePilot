# CP-2 公开基准复现审计（2026-11-30）

## 范围与安全边界

本次只核对公开冻结清单字段、Docker 本地镜像元数据和容器内公开 Git base commit。未调用模型、未读取 hidden/gold 补丁内容、未运行基准测试、未拉取镜像，也未读取账单或密钥。

安全分支不含原始 SWE-bench 数据、CP-2 物化器或历史运行 manifest。审计工具只投影公开任务身份、许可、base commit、公开 issue 地址和摘要；丢弃隐藏测试与 gold 字段。

## Scripted 单次运行 manifest 阻塞（2026-11-30）

- 当前分支没有 `evals/live_runner.py`。两条 CLI scripted Agent 运行嵌在 `tests/test_cli_e2e.py` 的 pytest 用例中；`evals/skills/cli-scripted-manifest.json` 是冻结输入契约，不是逐次运行记录。
- `evals/skills/ablation.py` 只投影固定工具选择并报告 `model_calls=0`。`evals/manifest.py` 提供 schema helper，但未连接该测试或 real runner；CP-2 审计快照里的 `per_run_parameters` 保持 null。
- 因此当前没有安全、稳定的运行时入口可记录 run ID、实际 prompt/tool schema、版本状态和预算；host runtime digest、真实模型 ID/费用也无真实执行上下文。此轮不从测试契约编造完整 run manifest，所有 CP-2 缺项仍为 null/blocked。
- 状态保持 `blocked`；本轮 `model_calls=0`、`container_runs=0`。本机 API scripted fixture 树 SHA 与冻结值不一致，故当前 CLI scripted 测试在启动轨迹前失败；未改冻结值。CP-2 清单仍不具备可生成逐次 manifest 的运行入口。
- 下一步需把 scripted 模型轨迹从 pytest 提取到可直接运行的离线 harness；以实际代码与配置算 SHA，以 null 表示无法证明的环境/成本，并输出 `blocked` 原因。再为 real runner 添加同一 schema 接线。该工作仍不读取账单或 gold 内容。

## 结果

- 原仓冻结清单 SHA-256：`f5455478b96a55ed2504a90fe113c483185ef9e62f4ec3cd65281034818f7700`；共 20 题、5 个仓库。清单记录数据集 revision、上游 SWE-bench 代码 revision、许可、base commit、image tag，以及 issue 摘要哈希。
- Docker daemon 版本：`29.1.3`。20 个固定镜像中 16 个已缓存，4 个缺失：`seaborn-3190`、`seaborn-3407`、`scikit-learn-10949`、`scikit-learn-11040`、`scikit-learn-12471`。更正：缺失数为 **5**，缓存数为 **15**。
- 对缓存镜像执行无网络、只读容器探测：15 个均含清单指定 base commit 对象，且 `git archive` 成功输出 SHA-256。镜像当前 HEAD 与任务 base commit 不同；这不妨碍导出清单指定 commit。探测未运行测试。
- 本次证据只证明本机缓存镜像可导出指定源码归档；不证明归档与历史 materialization 输出逐字节一致，也不证明可见基线通过。
- 清单只存 image tag，不存运行时 digest。此次镜像 digest 与源码归档哈希没有完整落盘为经复核的快照文件，不能宣称已形成可审计的一键锁定结果。
- 原始数据未纳入安全分支；冻结清单本身不足以重新生成，因为其未包含完整公开测试节点和运行参数。除 pytest-5221 外的可见测试节点来源未核证；模型、Token/步数预算、完整运行 manifest 均缺失。
- 保留历史 CP-2 结论：H2 strict 0/4；H3 配对无效。未重跑已付费任务，不以本次离线探测改写这些结果。

## 验证

NN Conda 环境运行 `python -m pytest tests/test_cp2_repro_audit.py -q`：**6 passed in 0.05s**。测试覆盖公开字段投影、许可/base/image 校验、可见测试源码哈希，以及 Docker 探测必须无网络、只读且不挂载宿主目录。

## 阻塞

完整 CP-2 重现仍 blocked：缺 5 个镜像；原始 SWE-bench 数据与完整可见测试节点来源未进入安全分支；历史运行参数及完整 manifest 未核验。不得把源码归档探测等同于 benchmark baseline 或真实修复成功率。

## 15–20 题冻结集预检（2026-11-30）

本轮只读 `five-sample-materialization.json` 的公开身份字段，未读取 hidden patch、gold、题面正文、账单或密钥；未联网、未下载数据/镜像、未运行 Docker 或模型。现有该文件仅含 5 个任务身份，不能据此形成 15–20 题集合，也不能称为 holdout。

新增 `evals/public_cases/cp2_task_freeze.py` 和 `15-20-task-freeze-candidate.json`。候选只含来源文件已有的 5 行，不复制、补造或重复样本。规范化 JSON 哈希锁定候选 manifest、来源公开字段投影和逐题来源记录；字段白名单拒绝夹带额外 payload。预检检查 15–20 题范围、task ID/题面摘要/PR/记录哈希去重、dataset/source SHA、上游代码 revision、许可来源、base commit 实证、题面来源与物化状态、可见测试 SHA 和镜像 tag。结果不回显未知输入值。

本机命令：

```powershell
python -m evals.public_cases.cp2_task_freeze --candidate evals/public_cases/cp2/15-20-task-freeze-candidate.json --source-manifest evals/public_cases/cp2/five-sample-materialization.json
```

本轮实测结果为 `blocked`、5 题、0 模型调用、0 下载。阻塞包括少于最低 15 题、dataset 文件 SHA 缺失，以及每题缺许可权威来源、未核验 base commit、未物化题面来源和可见测试 SHA。现有许可标签、base commit 字符串和题面摘要哈希只作为来源元数据，未被提升为独立核验证据。真实任务冻结、许可证审计和 holdout 声明仍未完成。

合成回归：`python -m pytest tests/test_cp2_task_freeze.py -q -p no:cacheprovider`，**5 passed**。覆盖合成 15 题通过、当前五题 fail-closed、task ID/题面摘要/PR 重复、来源或 manifest 篡改、未知 payload 拒绝及错误结果不回显 payload。合成通过只验证门禁逻辑，不代表公开题集已经齐备或真实评测通过。

## 五样本物料化门禁

新增 `evals/public_cases/cp2_materialization.py`：要求恰好 5 个样本，并逐样本验证 dataset 来源/SHA/split、base commit、snapshot SHA、可见测试 SHA、hidden-test patch SHA、immutable Docker image digest、Python/timeout runtime 参数，以及 hidden-test 与 Agent workspace 隔离。任何一项缺失、重复任务或 raw patch 正文都会返回 `blocked`，不跳过样本。

### 数据来源与冻结五题

- 数据集：`SWE-bench/SWE-bench_Lite`，revision `SWE-bench/SWE-bench_Lite:test`，split `test`。
- 上游数据源 SHA-256：`5cb74f0feb564d6c6bf3f51725384ca646b854d2713d62e86227a29af61d1a92`；SWE-bench 代码 revision：`02e7a74ffd0b707aab73d203fe87bdc7c76afc8e`。
- 冻结选择清单 SHA-256：`f5455478b96a55ed2504a90fe113c483185ef9e62f4ec3cd65281034818f7700`。安全分支只保存五题公开身份、许可、base commit、PR 地址、题面摘要哈希和 image tag；不含题面正文、补丁正文或隐藏测试列表。
- 五题参数见 `evals/public_cases/cp2/five-sample-materialization.json`。五个任务为 Django-10924、pytest-5103、xarray-3364、seaborn-3010、scikit-learn-10508。物化快照 SHA、可见测试 SHA、镜像 digest、Python 命令和隔离证明都标为缺失；每题 timeout 记录为历史物化器默认值 120 秒，不代表完整 benchmark 运行预算。
- 缺本地原始数据集文件及其文件 SHA、hidden-test patch 摘要、可见测试源码，以及历史逐次模型/Token/步数预算。manifest 将 `dataset_source_sha256` 记录的上游来源摘要与 `dataset_sha256: null` 分开；不能用上游来源摘要冒充本地下载文件哈希。

### 本机命令

当前安全分支含门禁，不含原始数据和 `prepare_swebench_lite` 物化模块。用此命令复核五题 manifest；预期返回码 `2`、状态 `blocked`，不会调用模型或下载镜像：

```powershell
python -m evals.public_cases.cp2_materialization --manifest evals/public_cases/cp2/five-sample-materialization.json
```

完整物化仅在本机已备好并审查原始数据文件后，于含物化器的原仓执行。下列命令记录原工具参数，不在此轮执行；不能在当前安全分支直接运行：

```powershell
python -m evals.public_cases.prepare_swebench_lite --dataset <本地原始数据文件> --manifest evals/public_cases/cp2/frozen-selection.json --output <本地临时目录> --task-ids django__django-10924 pytest-dev__pytest-5103 pydata__xarray-3364 mwaskom__seaborn-3010 scikit-learn__scikit-learn-10508
```

2026-11-30 对上述五个 image tag 只执行本机 `docker image inspect`，五个都未找到。未下载、未启动容器。完整 CP-2 仍 **blocked**。

`NN` 环境：`python -m pytest tests/test_cp2_materialization.py tests/test_cp2_repro_audit.py -q`。合成完整 fixture 通过；实际五题 manifest 稳定阻塞且五题均未跳过；数据集 revision、镜像缓存与镜像 digest mismatch 都有回归覆盖。验证命令输出 `model_calls=0`、`downloads=0`。真实 H2 仍 strict **0/4**；基准未通过。

### 门禁缺陷修复（2026-11-30）

复核发现：物化样本缺 `task_id` 或只含空白时，旧代码会生成 `sample[index]` 占位名；五题其他字段齐全时，清单可能错误变成 `ready`。新增合成回归先复现该误接受，再改为缺失/空白 ID 必须 `blocked`。另测 ID 去除首尾空白后仍重复也必须阻塞。NN 定向验证：`tests/test_cp2_materialization.py tests/test_cp2_repro_audit.py` **15 passed**。实际五题清单仍因五个镜像缺失而 blocked；未拉镜像、未调用模型。CP-2 真实验收状态不变。

### 结构化阻塞原因

校验器现输出 `blocked_reasons` 对象数组；每项含 `scope`、`field`、`reason`、`code`，样本原因另含 `sample_index` 和真实 `task_id`（若存在）。原 `blockers` 字符串列表保留兼容。缺少 dataset revision、可见测试清单摘要、hidden-test patch SHA、固定镜像 digest、Python/timeout 参数时，各字段分别产生原因。无效样本行保留在 `samples` 中，`task_id` 为 `null`；不造占位 ID，也不跳过行。合成回归检查五行完整性与各类缺项同时报告。

复测：`tests/test_cp2_materialization.py tests/test_cp2_repro_audit.py` **17 passed**。本机五题清单仍为 5/5 blocked；`model_calls=0`、`downloads=0`。缺失数据和镜像仍阻断真实复现。

### 物料化字段白名单回归（2026-11-30）

离线审计发现，门禁虽然拦截少数已知 payload 字段，却允许未知字段进入并仍返回 `ready`。合成负例证明顶层 `prompt_text`/`hidden_tests`、样本 `gold`/`hidden_test_sources` 和 runtime `command_output` 均可绕过旧检查。现对 manifest、sample、runtime 三层增加字段白名单；未知字段只报告类别，不把键值回显进结果。输入清单若声称 `model_calls` 或 `downloads` 非零也会 blocked，避免输出固定的零值掩盖输入矛盾。

NN 验证：`python -m pytest tests/test_cp2_materialization.py tests/test_cp2_repro_audit.py -q`，**25 passed**。真实五题清单仍为 blocked；未读取 gold/隐藏测试内容，未调用模型或 Docker。

### 冻结来源摘要与上游 revision 校验（2026-11-30）

继续核对发现，门禁检查 dataset 文件 SHA，却没有校验 `dataset_source_sha256`、`source_manifest_sha256` 或 `swebench_code_revision`。六个合成负例先确认这些字段缺失或格式错误时仍会错误返回 `ready`。现逐项要求有效 64 位 SHA-256 和 40 位 Git SHA；真实五题清单已有的公开摘要仍照常通过格式检查，缺失物料仍保持 blocked。

NN 合并验证：`python -m pytest tests/test_cp2_materialization.py tests/test_cp2_repro_audit.py -q`，**31 passed**。未调用模型或 Docker；CP-2 数据授权、原始文件、immutable 镜像和运行参数阻塞不变。

## 未执行 run manifest 与实验前置条件（2026-11-30）

新增 `evals/public_cases/cp2/not-executed-run-manifest.json`，明确 `status=not_executed`、`execution_status=blocked`、`model_calls=0`、`container_runs=0`、`result=null`。它只登记可由冻结清单证明的公开数据集名/revision/split、五题数量和 source manifest SHA；数据快照 SHA、run ID、trace ID、Git SHA、模型、prompt/tool schema SHA、runtime digest、预算、scorer、gold 来源及费用均为 null。blocked reasons 不含原始数据、隐藏测试或 gold 内容。`manifest_sha256` 覆盖规范化 JSON。

新增测试验证 manifest SHA、公开冻结清单来源绑定、所有 unknown 为 null、零模型/容器调用和无结果；改成 success 或填造分数不属于该 schema。测试命令：`python -m pytest tests/test_cp2_materialization.py -q`。这份 blocked 登记不代表 benchmark 已运行，也不替代真实 run manifest 或 runner。

可复现实验前置条件：

1. 用户明确授权使用原始公开数据；本机提供数据文件及来源 SHA，隐藏测试和 gold 保持独立，不复制到 Agent workspace。
2. 恢复可审查的冻结/物化 runner 和依赖版本；五个 Docker image 已本地存在，并记录不可变 digest、base commit、可见测试与运行参数。
3. 建立独立 scripted harness 与 real runner，在每次运行实际读取并记录 Git SHA、prompt/tool schema SHA、模型 ID、预算、runtime digest 和 scorer SHA；未知值写 null 并保持 blocked。
4. 用户提供明确模型费用上限和运行授权；API key 只由用户本机配置，manifest 与日志都不得含密钥或账单正文。
5. 冻结独立 gold 来源名称和 SHA，只记录来源元数据，不导出 gold 正文。

在上述条件满足前，CP-2 继续 blocked；本机未读取账单、未下载数据/镜像、未运行 Docker 或调用模型。

## 单题 resume 冻结输入预检（2026-11-30）

复核 `evals/public_cases` 后，当前树只有物化清单审计器和来源审计器，没有可执行的独立 benchmark runner；`evals/live_runner.py` 也不存在。因此本轮只补 resume 输入预检，不伪造 runner 或执行记录。

新增 `evals/public_cases/cp2_resume.py::validate_single_task_resume`。它要求：严格校验且哈希锁定的 run manifest；请求携带匹配的 manifest SHA；物化清单通过五题完整性门禁；目标 task ID 在 ready 样本中唯一；run manifest 与物化清单的数据集名、SHA 和 split 一致。run manifest 校验同时强制完整 Git SHA、dataset SHA、`sha256:<64位>` runtime digest 和 scorer SHA。任一值缺失、格式错误、清单哈希不符、物化未就绪、任务重复或任务/数据集不匹配，都返回 `blocked`；校验输出明确 `benchmark_started=false`、`model_calls=0`、`container_runs=0`。`ready_to_resume` 只代表输入合同完整，不会启动或声称完成任务。

纯合成回归覆盖完整输入、四个必需版本锁分别缺失、run manifest 摘要错配、重复/未知 task ID、数据集 SHA 错配、未知请求字段和无效物化输入。当前真实五题物化仍 `blocked`，所以不能据此恢复任何真实题目。

验证命令：`python -m pytest tests/test_cp2_resume.py tests/test_cp2_materialization.py tests/test_cp2_repro_audit.py tests/test_eval_scoring.py -q`，**55 passed**。真实 15–20 题冻结、Docker 物化和真实模型评测继续 blocked；本轮未读取隐藏测试、gold 或账单，未联网抓取仓库、下载镜像，也未调用模型或 Docker。
