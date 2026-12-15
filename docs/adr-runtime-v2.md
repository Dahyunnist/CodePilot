# ADR 运行、审批与恢复

保留 LangGraph。CLI run、Chat 确认后及 Webhook 子进程共用 start_durable_run。准备仓库在 CLI，执行节点调用 Agent，审批节点核验补丁，交付节点重新运行指定测试并原子领取写回权。再加队列框架只会增加状态副本。

SqliteSaver 的 thread_id=run_id，持有 source/workspace/base_commit、task、runtime、result、approval、delivery。仅在执行节点未返回时读取 agent_progress。agent_state 保存消息、步数、tokens、attempts、pending_model_reply 与 pending_tool_index。工具历史、last_test、elapsed_ms 和 workspace_state_sha256 随同一快照写入。done 只复用已完成结果。恢复优先核对任务与技能，未完成测试哈希缺失或变化即失效。请求前持久化 model_attempt_id，重试另发 span。未知响应停止，连接异常不自动重发。内置写操作与测试先记录 pending_effect_id，正常结果与游标同写，崩溃后核对工作区并停止人工复核。没有跨文件、模型和 SQLite 的恰好一次保证。取消在调用间检查，不能撤销已发请求。

Webhook SQLite 只管派单。保留旧 CHECK，用 running + 非空 result_json 标记 needs_approval 或 deciding，外部读取投影状态，排除过期重排。升级前停止旧 Worker，旧版本不识别暂停标记。退出 3 保留 worktree，可信本机调用 GitHubTaskRunner.decide，领取一次后恢复原数据库，批准只写任务树并生成 mock 工件，拒绝标 failed。中断于 deciding 时保留现场，人工核对写回权、任务树和工件，禁止盲重试。已有审批前不要切回旧 Worker。未提供远程审批。

P0 禁网测试 172 passed，12.92 秒。覆盖审批图与模拟恢复接口，两组分别验证，未串接真实外部服务。

98dfe37 补充串接验证。tests/test_cli_e2e.py 的 test_webhook_approval_real_graph_clean_source 使用脚本模型和本地进程适配，经过实际审批图、队列重建、复验和本地 PR 工件。未验证远程服务、真实模型或生产故障切换。
