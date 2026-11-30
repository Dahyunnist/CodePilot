# CP-2 公开基准复现审计（2026-11-30）

## 范围与安全边界

本次只核对公开冻结清单字段、Docker 本地镜像元数据和容器内公开 Git base commit。未调用模型、未读取 hidden/gold 补丁内容、未运行基准测试、未拉取镜像，也未读取账单或密钥。

安全分支不含原始 SWE-bench 数据、CP-2 物化器或历史运行 manifest。审计工具只投影公开任务身份、许可、base commit、公开 issue 地址和摘要；丢弃隐藏测试与 gold 字段。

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

## 五样本物料化门禁

新增 `evals/public_cases/cp2_materialization.py`：要求恰好 5 个样本，并逐样本验证 dataset 来源/SHA/split、base commit、snapshot SHA、可见测试 SHA、hidden-test patch SHA、immutable Docker image digest、Python/timeout runtime 参数，以及 hidden-test 与 Agent workspace 隔离。任何一项缺失、重复任务或 raw patch 正文都会返回 `blocked`，不跳过样本。

2026-11-30 仅对五个候选 tag 执行本地 `docker image inspect`，没有下载或启动容器。当前五个都返回未找到：Django-10924、pytest-5103、xarray-3364、seaborn-3010、scikit-learn-10508。因此本轮真实五样本清单仍 **blocked**。合成 fixture 只验证门禁行为，不是 SWE-bench 物料化证据。

`NN` 环境：`python -m pytest tests/test_cp2_materialization.py -q`，合成完整 fixture 通过；镜像缺失、split 错误、hidden-test 泄漏和内容字段均阻塞。`model_calls=0`、`downloads=0`。真实 H2 仍 strict **0/4**；基准未通过。
