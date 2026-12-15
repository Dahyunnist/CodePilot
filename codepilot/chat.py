"""Conversational front end for isolated repair sessions."""
from codepilot.chat_ui import COMMANDS, Console
from codepilot.model import ModelClientError
from codepilot.schemas import ChatMessage
from codepilot.security import redact_sensitive_text


def _draft(goals: list[str]) -> str:
    """Explicit field updates supersede earlier values. Free text stays reviewable."""
    fields = {}
    notes = []
    for message in goals:
        for line in message.splitlines():
            label, sep, value = line.replace(":", "：", 1).partition("：")
            if sep and label in {"目标", "约束", "验收", "更正"} and value.strip():
                if label == "更正":
                    fields.clear()
                    notes.clear()
                    label = "目标"
                fields[label] = value.strip()
            else:
                notes.append(line)
    return "\n".join([*notes, *(f"{k}：{v}" for k, v in fields.items())])


def converse(args, model, run):
    repo = args.repo.resolve()
    if not repo.is_dir():
        raise ValueError("仓库目录不存在")
    ui = Console(repo, model, args.test_command)
    ui.header()
    system = ChatMessage(role="system", content=(
        "你是 CodePilot。使用用户的语言，像结对编程同事一样简洁交流。"
        "对话阶段看不到文件。先复述具体问题，缺信息时只问最关键的一点。"
        "只引用用户明确说明的事实。不得编造金额、单位、业务规则或默认值，不把推测当验收条件。每次最多三句话，不列举无关情况。需求明确时给出验收标准，提示输入 /fix。不要声称已执行操作。"))
    history = []
    while True:
        line = ui.ask().strip()
        if not line:
            continue
        if line == "/exit":
            return 0
        if line == "/clear":
            history.clear()
            ui.reset()
            ui.line("已清空对话，仓库保持原样。", "muted")
            continue
        if line == "/help":
            for key, label in COMMANDS.items():
                ui.line(f"  {key:<10}{label}", "cyan")
            if ui.rich:
                ui.line("  Tab 补全命令    ↑ 历史输入    Esc 再 Enter 换行")
            continue
        if line == "/status":
            ui.header()
            ui.line(ui.toolbar())
            continue
        if line.startswith("/") and line != "/fix":
            ui.line("未识别的命令。输入 /help 查看可用命令。", "amber")
            continue
        if line == "/fix":
            goals = [m.content for m in history if m.role == "user"]
            if not goals:
                print("你希望修复什么？请先描述问题。")
                continue
            # A correction replaces the draft, never silently merge conflicting instructions.
            task = _draft(goals)
            ui.line(f"目标与约束（完整更正优先）\n{task}\n验收：{args.test_command} 通过，写回另审。")
            decision = input("输入 确认 执行，或输入完整替代需求，回车取消 › ").strip()
            if decision != "确认":
                if decision and len(decision) <= 3000:
                    history[:] = [ChatMessage(role="user", content=redact_sensitive_text(decision))]
                    ui.line("已替换整个草稿。输入 /fix 复核。")
                continue
            ui.line("◇  正在隔离工作区修复并验证", "cyan")
            ui.line(task)
            ui.line(f"验证命令  {args.test_command}", "muted")
            results = []
            def render(result):
                results.append(result)
                if hasattr(result, "test_result"):
                    ui.result(result)

            code = run(["run", "--repo", str(repo), "--test-command", args.test_command,
                        "--task", task, "--apply-to-repo"], model_client=model, on_result=render)
            if not results:
                print("修复还没有完成。请检查上面的运行提示。")
                return code
            result = results[0]
            if code == 3:
                decision = input("补丁已生成。检查上面的差异后，输入 写回 或 拒绝，回车留待稍后处理 › ").strip()
                if decision not in {"写回", "拒绝"}:
                    return code
                code = run(["resume", "--run-id", result.run_id,
                            "--approve" if decision == "写回" else "--reject"], on_result=ui.result)
                if decision == "拒绝":
                    print("已请求拒绝写回。处理结果见上方。")
                elif code == 0:
                    print(f"已完成写回。可在 {repo} 运行 {args.test_command} 复核。")
                return code
            test = result.test_result
            outcome = "未运行测试" if test is None else "测试通过" if test.ok else "测试失败"
            summary = f"本轮状态 {result.status}，{outcome}。{result.failure_type or ''}"
            print(summary)
            history.append(ChatMessage(role="assistant", content=summary))
            continue
        if len(line) > 3000:
            ui.line("这段超过 3000 字符，请分段发送。尚未提交给模型。", "amber")
            continue
        question = ChatMessage(role="user", content=redact_sensitive_text(line))
        try:
            with ui.busy("正在分析问题"):
                reply = model.complete([system, *history[-11:], question], max_completion_tokens=1200)
        except ModelClientError:
            ui.line("模型连接或响应异常。已保留之前的对话，请重新发送本条消息。", "amber")
            continue
        ui.usage += getattr(reply, "input_tokens", 0) + getattr(reply, "output_tokens", 0)
        answer = redact_sensitive_text(reply.text or "能贴一下具体报错吗？")
        ui.answer(answer)
        history.extend([question, ChatMessage(role="assistant", content=answer)])
