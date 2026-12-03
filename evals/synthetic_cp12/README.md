# CP12 合成题集

此套件校验冻结题目、基线测试和人工 oracle 修复流程。它是公开、非盲、合成校准集；不测 CodePilot，也不代表 live-model 成绩。

`cases.json` 保存 12 道合成 issue、缺陷源码和测试。`freeze_synthetic_cp12.py` 生成公开题面、仓库副本和哈希 manifest。`private_gold/` 是本机忽略目录，保存人工 oracle 修复源码；不提交、不发送模型。

运行：`python evals/synthetic_cp12/freeze_synthetic_cp12.py`，然后 `python scripts/run_cp12_scripted.py`。runner 要求 12/12 基线有失败，且 12/12 oracle 修复后通过；缺物料即失败关闭。

报告仅记录 fixture 校准结果、模型调用为 0、真实 agent 指标为 null。公共题集和 oracle 可被查看，因此不是盲测。真实 12-fixture 模型评测需另行冻结隔离 gold、核对当前预算并获用户授权。
