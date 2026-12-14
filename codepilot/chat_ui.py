"""Console rendering and keyboard handling for CodePilot chat."""
import os
import re
import shutil
import sys
import threading
import time
from contextlib import contextmanager

from codepilot.security import redact_sensitive_text

COMMANDS = {
    "/fix": "按当前需求修复并运行测试",
    "/status": "查看仓库、模型与对话用量",
    "/clear": "清空对话与输入历史",
    "/help": "查看命令与快捷键",
    "/exit": "结束会话",
}
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text):
    return CONTROL.sub("", str(text).replace("\r\n", "\n"))


def diff_style(line):
    if line.startswith(("diff --git", "+++ ", "--- ")):
        return "bold"
    if line.startswith("@@"):
        return "cyan"
    if line.startswith("+"):
        return "green"
    if line.startswith("-"):
        return "red"
    return "muted"


class Console:
    def __init__(self, repo, model, command):
        self.repo = repo
        self.command = command
        self.model = getattr(getattr(model, "config", None), "model", "已配置模型")
        self.usage = 0
        self.rich = sys.stdin.isatty() and sys.stdout.isatty() and os.getenv("TERM") != "dumb"
        self.session = None
        if self.rich:
            try:
                from prompt_toolkit.styles import Style
                from prompt_toolkit import print_formatted_text
                self.output = print_formatted_text
                self.style = Style.from_dict({
                    "cyan": "#54cdda bold", "bold": "bold", "muted": "#909baa",
                    "green": "#65d89b", "red": "#ff8585", "amber": "#edbd72",
                    "bottom-toolbar": "bg:#222b37 #c6d3df",
                    "completion-menu.completion.current": "bg:#245862 #ffffff",
                })
                self.reset()
            except ImportError:
                self.rich = False

    def reset(self):
        if not self.rich:
            return
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import WordCompleter
        from prompt_toolkit.key_binding import KeyBindings
        keys = KeyBindings()

        @keys.add("escape", "enter")
        def newline(event):
            event.current_buffer.insert_text("\n")

        self.session = PromptSession(
            style=self.style, key_bindings=keys, complete_while_typing=False,
            completer=WordCompleter(list(COMMANDS), sentence=True, meta_dict=COMMANDS),
            bottom_toolbar=lambda: self.toolbar(),
            prompt_continuation=lambda width, *_: " " * width,
            reserve_space_for_menu=5,
        )

    def toolbar(self):
        return f"  {clean(self.model)}   ·   Docker   ·   对话 {self.usage:,} tokens   ·   /help"

    def line(self, text="", style=""):
        text = clean(text)
        if self.rich:
            from prompt_toolkit.formatted_text import FormattedText
            self.output(FormattedText([("class:" + style if style else "", text)]),
                        style=self.style, color_depth=None, include_default_pygments_style=False)
        else:
            print(text)

    def ask(self):
        if self.rich:
            from prompt_toolkit.formatted_text import FormattedText
            return self.session.prompt(FormattedText([("class:cyan","\n› ")]))
        return input("\n你 › ")

    def header(self):
        self.line()
        self.line("  ◇  CodePilot    /    代码修复", "cyan")
        self.line("  " + "─" * min(68, max(12, shutil.get_terminal_size().columns - 5)), "muted")
        self.line(f"  仓库    {self.repo}", "bold")
        self.line(f"  模型    {self.model}    ·    Docker 隔离    ·    写回前确认")
        self.line(f"  验证    {self.command}", "muted")
        self.line()
        self.line("  描述实际行为和预期结果。对话会发给模型，请勿粘贴密钥。")
        self.line("  /fix 开始修复    /clear 清空    /help 帮助    /exit 退出", "muted")

    def answer(self, text):
        self.line("\n● CodePilot", "cyan")
        code = False
        for line in redact_sensitive_text(text).splitlines():
            if line.strip().startswith("```"):
                code = not code
                continue
            if code:
                self.line("  │ " + line, "green")
            else:
                self.line("  " + re.sub(r"\*\*(.+?)\*\*", r"\1", line))

    @contextmanager
    def busy(self, label):
        if not self.rich:
            self.line(label)
            yield
            return
        stop = threading.Event()
        start = time.monotonic()

        def animate():
            frame = 0
            while not stop.wait(.15):
                sys.stdout.write(f"\r  {'◐◓◑◒'[frame % 4]}  {label}  {time.monotonic()-start:.0f}s  ")
                sys.stdout.flush()
                frame += 1

        worker = threading.Thread(target=animate, daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            worker.join()
            sys.stdout.write("\r" + " " * 40 + "\r")
            sys.stdout.flush()

    def result(self, result):
        test = result.test_result
        title = "未运行测试" if test is None else "测试通过" if test.ok else "测试失败"
        self.line(f"\n  {title}    {result.steps} 步  ·  {result.tokens:,} tokens  ·  {result.elapsed_ms/1000:.1f}s",
                  "green" if test and test.ok else "amber")
        if result.final_text:
            self.answer(result.final_text)
        if result.error:
            self.line("  " + redact_sensitive_text(result.error), "amber")
        if test and not test.ok:
            self.line(redact_sensitive_text(test.stderr or test.stdout)[-1500:], "red")
        if result.diff:
            for line in redact_sensitive_text(result.diff).splitlines():
                self.line("  " + line, diff_style(line))
        self.line(f"  记录    {result.report_file}", "muted")
