"""Opt-in offline control. Never loads credentials or starts a model."""
import os
from types import SimpleNamespace

import pytest

from codepilot.schemas import ModelReply, ToolCall
from scripts import readiness_eval as runner


@pytest.mark.skipif(os.getenv("CP_OFFLINE_CONTROL") != "1", reason="needs local public fixture and Docker")
def test_early_text_then_real_patch(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    (tmp_path / ".tmp").mkdir()
    files = runner.sources(runner.CASES, "5413")
    root, verify = runner.prepare("5413", files)
    name = "exception_info.py"
    before = files[name]
    cfg = SimpleNamespace(max_completion_tokens=1024)

    class Script:
        config = cfg
        calls = 0

        def complete(self, messages, tools, **kwargs):
            self.calls += 1
            if self.calls == 1:
                assert name in str(messages)
                call = ("read_file", dict(path="./" + name, reason="定位异常显示逻辑"))
            elif self.calls == 2:
                assert "entry = self.traceback" in messages[-1].content
                return ModelReply(text="已定位", input_tokens=100, output_tokens=10)
            elif self.calls == 3:
                call = ("apply_patch", dict(path=name,
                    old_text=before[before.index("        entry ="):],
                    new_text="        return str(self.value)\n"))
            elif self.calls == 4:
                assert messages[-1].role == "tool"
                call = ("run_tests", {})
            else:
                return ModelReply(text="已验证", input_tokens=100, output_tokens=10)
            tool = ToolCall(id=str(self.calls), name=call[0], arguments=call[1])
            return ModelReply(tool_calls=[tool], input_tokens=100, output_tokens=10)

    script = Script()
    monkeypatch.setattr(runner.budget, "ModelClient", lambda _: script)
    row = runner.attempt("5413", files, root, verify, cfg)
    assert row["trace"][0]["ok"]
    assert row["status"] == "success" and row["agent"] == "success"
    assert row["visible_exit"] == row["independent_exit"] == 0
    assert row["changed"] == [name] and row["patch_sha256"] != runner.digest(b"")
    assert (root.parent / "change.diff").stat().st_size > 0
    assert script.calls == 5 and not row["local_block"]


@pytest.mark.parametrize("path", ["../x.py", "./../x.py", "/x.py", "./.env", "other.py", [], None])
def test_reject_non_members(path):
    assert runner.allowed_path(path, {"x.py": ""}) is None
