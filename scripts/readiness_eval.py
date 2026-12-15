"""One candidate pass per public module. No network unless explicitly requested."""
import importlib.metadata
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scripts import run_cp12_real_model as budget
from scripts.paired_trial import CMD, IMAGE, check, digest, git, save
from scripts.readiness_cases import EXTRA, ISSUES, SOURCES, VISIBLE, sources
from codepilot.schemas import Task, ToolResult
from codepilot.tools.builtins import ApplyPatchTool, ReadFileTool, RunTestsTool, GitDiffTool
from codepilot.tools.execute import run_tests
from codepilot.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/resume-readiness"
CASES = Path(os.environ.get("CP_PUBLIC_CASES", "evals/public_cases/cp2/cases"))
RUN = "readiness-1215-pytest-decoded"
LIMIT = 36000
RESERVE = 0.648
TOOLS = [ReadFileTool, ApplyPatchTool, RunTestsTool, GitDiffTool]


def request_text(value):
    """Inspect decoded fields, including JSON tool arguments, before transport escaping."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            if key == "arguments" and isinstance(item, str):
                item = json.loads(item)
            yield from request_text(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from request_text(item)
    elif isinstance(value, str):
        yield value


class Guard(budget.BudgetedModel):
    uncertain = blocked = False

    def complete(self, messages, tools=(), *, max_completion_tokens=None):
        limit = min(max_completion_tokens or 1536, 1536)
        request = dict(messages=[m.to_api_dict() for m in messages], tools=[t.model_dump() for t in tools])
        bound = budget._input_token_upper_bound(request)
        body = "\n".join(request_text(request)).lower()
        if (self.uncertain or self.provider_requests >= 6
                or self.total_input_tokens + self.total_output_tokens + bound + limit > LIMIT
                or re.search(r"sk-[a-z0-9]{16}|[a-z]:[\\/]|/users/|test_case\.py", body)):
            self.blocked = True
            raise budget.ModelClientError("local guard")
        self.uncertain = True
        reply = super().complete(messages, tools, max_completion_tokens=limit)
        check(0 < reply.input_tokens <= bound and 0 < reply.output_tokens <= limit)
        self.uncertain = False
        return reply


def prepare(key, files):
    base = Path(tempfile.mkdtemp(dir=ROOT / ".tmp"))
    root = base / "source"
    root.mkdir()
    for name, body in files.items():
        (root / name).write_bytes(body.encode())
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=Trial", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

    def verify(source, extra=False):
        dst = Path(tempfile.mkdtemp(dir=base))
        for name in files:
            (dst / name).write_bytes((source / name).read_bytes())
        (dst / "test_case.py").write_bytes((VISIBLE[key] + (EXTRA[key] if extra else "")).encode())
        return run_tests(dst, CMD, timeout_seconds=45, execution_mode="docker", docker_image=IMAGE)

    red = verify(root)
    check(red.exit_code == 1 and "1 failed" in red.stdout and "assert " in red.stdout)
    return root, verify


def allowed_path(raw, files):
    if not isinstance(raw, str):
        return None
    name = raw.removeprefix("./")
    return name if name in files else None


def attempt(key, files, root, verify, cfg):
    start = time.monotonic()
    registry = ToolRegistry(root, CMD, execution_mode="docker", docker_image=IMAGE, tool_types=TOOLS)
    dispatch = registry.execute
    trace = []

    def safe(call):
        name = None
        if call.name in ("read_file", "apply_patch"):
            name = allowed_path(call.arguments.get("path"), files)
            if name is not None:
                call = call.model_copy(update={"arguments": {**call.arguments, "path": name}})
        if call.name == "run_tests" and not call.arguments:
            r = verify(root)
            result = ToolResult(tool_name="run_tests", ok=r.ok, exit_code=r.exit_code,
                                stdout="通过" if r.ok else "未通过")
        elif call.name in ("read_file", "apply_patch") and name is None:
            result = ToolResult(tool_name=call.name, ok=False, error_type="policy",
                                stderr="仅可使用这些相对路径：" + ", ".join(files))
        else:
            result = dispatch(call)
        tool = call.name if call.name in {t.name for t in TOOLS} else "unknown"
        trace.append(dict(tool=tool, ok=result.ok, exit=result.exit_code,
                          diagnostic=result.evidence if tool == "read_file" and not result.ok else {},
                          category=result.error_type if result.error_type in
                          {"validation","policy","PathPolicyError","FileNotFoundError","ValueError"} else None))
        if not result.ok and tool != "read_file":
            return result.model_copy(update={"stderr":"未通过，请核对参数或源码。","stdout":""})
        return result

    registry.execute = safe
    model = Guard(budget.ModelClient(cfg), cap_cny=RESERVE/2)
    model.select_fixture(key)
    task = Task(repo_path=root, instruction=ISSUES[key] + " 可用路径：" + ", ".join(files) +
                "。先 read_file，提供 path 与中文 reason。用 apply_patch 修改，run_tests 验证后结束。",
                baseline_test_observation="隔离基线 pytest 退出码 1，一项断言失败。",
                test_command=CMD, max_steps=6, max_total_tokens=LIMIT, max_elapsed_seconds=180)
    result = budget.Agent(model, registry).run(task)
    patch = git(root, "diff", "HEAD")
    changed = git(root, "diff", "--name-only", "HEAD").decode().splitlines()
    check(set(changed) <= files.keys())
    clean = root.parent / "clean"
    git(root.parent, "clone", "--no-local", "-q", str(root), str(clean))
    if patch:
        path = root.parent / "change.diff"
        path.write_bytes(patch)
        git(clean, "apply", str(path))
    visible = verify(clean)
    independent = verify(clean, True)
    success = bool(patch and visible.ok and independent.ok and result.status=="success" and not model.uncertain)
    status = ("success" if success else "error" if model.uncertain else "budget_blocked"
              if result.status=="budget_exceeded" else "partial" if patch else "error")
    return dict(case=key, status=status, agent=result.status, steps=result.steps, baseline_exit=1,
                visible_exit=visible.exit_code, independent_exit=independent.exit_code, changed=changed,
                patch_sha256=digest(patch), trace=trace, requests=model.provider_requests,
                known_input=model.total_input_tokens, known_output=model.total_output_tokens,
                uncertain=model.uncertain, local_block=model.blocked,
                estimate_or_reserve=RESERVE/2 if model.uncertain else round(model.total_cost_cny,8),
                elapsed_ms=round((time.monotonic()-start)*1000))


def main(mode):
    (ROOT / ".tmp").mkdir(exist_ok=True)
    check(mode in ("freeze","execute"))
    check(subprocess.check_output(["docker","image","inspect","codepilot-runner:0.1","--format","{{.Id}}"]).decode().strip()==IMAGE)
    files = {k:sources(CASES,k) for k in SOURCES}
    freeze = dict(image=IMAGE, command=CMD, sources=SOURCES,
                  modules={k:{n:digest(s.encode()) for n,s in v.items()} for k,v in files.items()},
                  code={f:digest((ROOT/f).read_bytes().replace(b"\r\n",b"\n")) for f in
                        ("scripts/readiness_cases.py","scripts/readiness_eval.py","scripts/run_cp12_real_model.py")},
                  runtime=git(ROOT,"rev-parse","HEAD:codepilot").decode().strip(),
                  dependencies={n:importlib.metadata.version(n) for n in ("openai","langgraph","pydantic")},
                  tokens_per_case=LIMIT, requests_per_case=6, reserve_cny=RESERVE)
    check(not git(ROOT,"status","--porcelain","--","codepilot","scripts/run_cp12_real_model.py"))
    prepared = {k: prepare(k,v) for k,v in files.items()}
    freeze["baseline_exit"] = {k:1 for k in prepared}
    manifest = OUT / "decoded-freeze.json"
    if mode=="freeze":
        return save(manifest,freeze)
    check(json.loads(manifest.read_text())==json.loads(json.dumps(freeze)))
    check(not git(ROOT,"status","--porcelain"))
    path = OUT / "targeted.json"
    LEDGER = Path(os.environ["CP_PROJECT_LEDGER"])
    CONFIG = Path(os.environ["CODEPILOT_DOTENV"])
    first = json.loads((OUT / "first.json").read_text(encoding="utf8"))
    check(len(first["rows"]) == 2 and all(
        r["local_block"] and not r["uncertain"] and not r["changed"] for r in first["rows"]))
    prior = json.loads(LEDGER.read_text(encoding="utf8"))
    original = (OUT / "first.json").read_bytes()
    check(any(r["run_id"]=="readiness-1215-pytest" and r["sha256"] == digest(original)
              for r in prior["completed_runs"]))
    check(not path.exists() and all(row["run_id"]!=RUN for row in prior["completed_runs"]))
    check(budget.CAP_CNY==30 and budget.load_budget_ledger(LEDGER, required_reserve_cny=RESERVE)["remaining_cap_cny"]>=RESERVE)
    cfg = budget.ModelConfig.from_env(CONFIG)
    check(cfg.model in budget.ALLOWED_MODELS and cfg.base_url.rstrip("/") in
          ("https://api.deepseek.com","https://api.deepseek.com/v1"))
    balance = budget.check_provider_balance(cfg,required_balance_cny=RESERVE)
    check(math.isfinite(balance) and balance>=RESERVE)
    (ROOT/".tmp"/(RUN+".lock")).touch(exist_ok=False)
    budget.reserve_budget_run(LEDGER,RUN,path.name,RESERVE)
    rows = []
    for key in files:
        if rows and rows[-1].get("uncertain"):
            rows.append(dict(case=key,status="not_run",requests=0,estimate_or_reserve=0))
            continue
        row = attempt(key,files[key],*prepared[key],cfg)
        save(ROOT/".tmp"/f"{RUN}-{key}.json",row)
        rows.append(row)
        print(key,row["status"],row["requests"],flush=True)
    save(path,dict(commit=git(ROOT,"rev-parse","HEAD").decode().strip(),dirty=False,
                   model=cfg.model, rows=rows))
    budget.settle_budget_run(LEDGER,RUN,path,round(sum(r["estimate_or_reserve"] for r in rows),8))


if __name__=="__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        import traceback
        print(type(exc).__name__,[f.lineno for f in traceback.extract_tb(exc.__traceback__)])
        sys.exit(1)
