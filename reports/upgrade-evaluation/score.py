"""Offline synthetic calibration only. Run inside an isolated, disposable container."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from codepilot.agent import Agent
from codepilot.schemas import ModelReply, Task, ToolCall
from codepilot.tools.registry import ToolRegistry

ROOT = Path(__file__).parent
COMMAND = ["python", "-m", "pytest", "-q"]
SCRIPTS = {
    "inventory": [("stock.py", "total + held", "total - held"),
                  ("order.py", ") + price", ") * price")],
    "expiry": [("clockrule.py", "<=", "<"), ("session.py", "valid(ms,", "valid(ms // 1000,")],
}
CHECKS = {"inventory": "from order import quote; assert quote(13, 4, 5) == 45",
          "expiry": "from session import active; assert active(4999, 5) and not active(5000, 5)"}


def run(root, args, data=None, check=True):
    return subprocess.run(args, cwd=root, input=data, capture_output=True, timeout=30, check=check)


def score(case, config):
    fields = {k: v for k, v in case.items() if k != "sha256"}
    if hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest() != case["sha256"]:
        raise ValueError("fixture hash mismatch")
    key = case["id"]
    start = time.monotonic()
    base = Path(tempfile.mkdtemp())
    repo = base / "source"
    repo.mkdir()
    for name, body in case["files"].items():
        if Path(name).name != name or not name.endswith(".py"):
            raise ValueError("unexpected fixture path")
        (repo / name).write_text(body)
    run(repo, ["git", "init"])
    run(repo, ["git", "add", "."])
    run(repo, ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-m", "base"])
    red = run(repo, COMMAND, check=False).returncode
    if red != 1:
        raise ValueError("baseline must fail a test")
    registry = ToolRegistry(repo, COMMAND, host_tests_approved=True)
    test = next(name for name in case["files"] if name.startswith("test_"))
    actions = [("find_references", {"symbol": case["symbol"]})]
    actions += [("apply_patch", dict(path=p, old_text=a, new_text=b)) for p, a, b in SCRIPTS[key]]
    actions += [("suggest_tests", {}), ("run_selected_tests", {"paths": [test]}), ("run_tests", {})]
    trace = []

    class Script:
        calls = 0

        def complete(self, *args, **kwargs):
            self.calls += 1
            if self.calls > len(actions):
                return ModelReply(text="完成")
            name, params = actions[self.calls-1]
            return ModelReply(tool_calls=[ToolCall(id=str(self.calls), name=name, arguments=params)])

    execute = registry.execute

    def record(call):
        result = execute(call)
        trace.append(dict(tool=call.name, ok=result.ok, exit=result.exit_code, error=result.error_type,
                          ms=result.duration_ms, reference_found=case["symbol"] in result.stdout
                          if call.name == "find_references" else None))
        return result

    registry.execute = record
    script = Script()
    result = Agent(script, registry).run(Task(repo_path=repo, instruction=case["issue"],
        test_command=COMMAND, **{k: config[k] for k in ("max_steps", "max_total_tokens", "max_elapsed_seconds")}))
    patch = run(repo, ["git", "diff", "HEAD"]).stdout
    files = run(repo, ["git", "diff", "--name-only", "HEAD"]).stdout.decode().splitlines()
    clean = base / "accept"
    run(base, ["git", "clone", "--no-local", str(repo), str(clean)])
    safe = set(files) == {p for p, _, _ in SCRIPTS[key]}
    accepted = safe and run(clean, ["git", "apply", "-"], patch, False).returncode == 0
    visible = accepted and run(clean, COMMAND, check=False).returncode == 0
    independent = visible and run(clean, ["python", "-c", CHECKS[key]], check=False).returncode == 0
    return dict(id=key, baseline_exit=red, status=result.status, failure=result.failure_type,
                visible=visible, independent=independent, hidden=None, changed_files=files,
                first_pass=independent and result.status == "success", script_calls=script.calls,
                invalid_calls=sum(not t["ok"] for t in trace), scope_violations=int(not safe),
                provider_calls=0, tokens=0, cost=0, elapsed_ms=round((time.monotonic()-start)*1000),
                trace=trace, patch=patch.decode(), patch_sha256=hashlib.sha256(patch).hexdigest())


if __name__ == "__main__":
    raw = (ROOT / "manifest.json").read_bytes()
    config = json.loads(raw)
    rows = []
    for case in config["tasks"]:
        try:
            rows.append(score(case, config))
        except Exception as exc:
            rows.append(dict(id=case["id"], first_pass=False, failure=type(exc).__name__))
    print(json.dumps(dict(kind=config["split"], command=COMMAND, commit=sys.argv[1],
        image=sys.argv[2], manifest_sha256=hashlib.sha256(raw).hexdigest(),
        scorer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        python=sys.version.split()[0], dependencies={name: importlib.metadata.version(name)
        for name in ("langgraph", "pytest", "pydantic")}, cases=rows), indent=2))
    sys.exit(int(not all(r["first_pass"] for r in rows)))
