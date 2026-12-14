"""Interactive terminal behavior, with no provider or persistent input history."""
import sys
from types import SimpleNamespace

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.application import create_app_session

from codepilot.chat_ui import Console, clean, diff_style
from codepilot.chat import converse


def test_terminal_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        ui = Console(tmp_path, object(), "pytest")
        assert ui.rich
        ui.header()
        ui.answer("看一下 **金额**。\n```python\nx=2\n```")
        pipe.send_text("/help\r")
        assert ui.ask() == "/help"
        old = ui.session
        ui.reset()
        assert ui.session is not old
        assert not ui.session.history.get_strings()


@pytest.mark.parametrize("line,style", [("+a","green"),("-a","red"),("@@ x","cyan"),
                                       ("+++ src","bold"),(" old","muted")])
def test_diff_styles(line, style):
    assert diff_style(line) == style


def test_escape_removal():
    assert clean("a\x1b[2Jb\r\n\u202e") == "a[2Jb\n"


def test_commands_never_call_model(tmp_path, monkeypatch, capsys):
    lines = iter(["/status", "/unknown", "/help", "/clear", "/fix", "x"*3001, "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    args = SimpleNamespace(repo=tmp_path, test_command="pytest")
    assert converse(args, object(), None) == 0
    captured = capsys.readouterr().out
    assert "3000" in captured and "未识别" in captured and "已清空" in captured
