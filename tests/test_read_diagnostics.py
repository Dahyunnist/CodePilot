import subprocess

import pytest

from codepilot.schemas import ToolCall
from codepilot.tools.registry import ToolRegistry


@pytest.mark.parametrize("args,category,retry", [
    ({"path": "missing.py", "reason": "定位"}, "missing", True),
    ({"path": "bad.py", "reason": "定位"}, "encoding", False),
    ({"path": "../outside", "reason": "定位"}, "boundary", False),
    ({"path": ".env", "reason": "定位"}, "boundary", False),
    ({"path": "SECRET_SENTINEL.py"}, "validation", True),
])
def test_safe_read_failure(tmp_path, args, category, retry):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "bad.py").write_bytes(b"\xff")
    tools = ToolRegistry(tmp_path, ["python", "-m", "pytest"])
    result = tools.execute(ToolCall(id="read", name="read_file", arguments=args))
    assert not result.ok
    assert result.evidence["category"] == category
    assert result.evidence["retry_after_correction"] == int(retry)
    assert result.evidence["valid_arguments"] == int(category != "validation")
    assert len(result.evidence["path_digest"]) == 16
    assert args["path"] not in result.model_dump_json()
    assert "SECRET_SENTINEL" not in result.model_dump_json()
