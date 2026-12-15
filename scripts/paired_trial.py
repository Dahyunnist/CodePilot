"""Single frozen offline/paid pair. Never send logs, tests, or repository paths."""
import hashlib
import io
import re
import json
import math
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT.parent / "codepilot-release-cp4-next-20261130/reports/cp12-budget-ledger.local.json"
SOURCE = ROOT.parent / "codepilot-safe-validation/evals/public_cases/cp2/cases/pytest-dev__pytest-5495/repo/src/_pytest/assertion/util.py"
IMAGE = "sha256:63ab657a3fb781be42c7b5955c3a63b0fd395c938c16d359bbe56bdf861ae9a5"
REVS = ("3cfe06035fdc039839363acb498e1f00f06f4907", "98dfe372f224bd38ecc0583fcf310a9322eea56f")
CMD = ["python", "-m", "pytest", "-q"]
TRIAL = "paired-public-1215-v1"
OUT = ROOT / "reports/upgrade-evaluation"
RESERVE = 1.296


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(ok):
    if not ok:
        raise ValueError("trial gate")


def git(root, *args):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args],
                                   cwd=root, stderr=subprocess.PIPE, timeout=30)


def inputs():
    raw = SOURCE.read_bytes()
    check(digest(raw) == "a1f7f7e19fff1fcab21e1157214be976026f2af5904d8fcb2322cdbd111ef021")
    return {
        "pytest-5495": (
            {"util.py": raw},
            "公开 pytest 5495。修复 util.py 第256-285行 _compare_eq_sequence，bytes 对比时首处差异和多余元素不应显示十进制序号，应显示单字节 repr。保持普通列表行为。",
            "from util import _compare_eq_sequence as explain\ndef test_extra():\n    assert \"b'4'\" in str(explain(b'', b'42'))\n",
            "def test_index():\n    assert \"b'x'\" in str(explain(b'x',b'y'))\n    assert \"b'z'\" in str(explain(b'az',b'a'))\n    assert '52' in str(explain([], [52]))\n"),
        "parcel": (
            {"weight.py": b"def units(grams):\n    return grams // 250\n",
             "billing.py": b"from weight import units\n\ndef fee(grams, rate):\n    return units(grams) + rate\n"},
            "修复 weight.py 和 billing.py。非负整数克数每250克算一单位，不足一单位向上取整，零克免费。按单位数乘整数单价计费。",
            "from billing import fee\nfrom weight import units\ndef test_fee():\n    assert units(251)==2 and fee(500,7)==14\n",
            "def test_edges():\n    for n in (0,1,249,250,750,751,10**20+1):\n        assert units(n)==-(-n//250) and fee(n,3)==3*units(n)\n")
    }


def freeze():
    return dict(image=IMAGE, versions=list(REVS), source_commit="1aefb24b37c30fba8fd79a744829ca16e252f340",
                script=digest(Path(__file__).read_bytes().replace(b"\r\n", b"\n")),
                cases={k: [digest(v) for v in [*files.values(), issue.encode(), test.encode(), extra.encode()]]
                       for k, (files, issue, test, extra) in inputs().items()})


def save(path, obj):
    with path.open("x", encoding="utf8") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")


def one(rev, name, live):
    base = Path(tempfile.mkdtemp(dir=ROOT / ".tmp"))
    with zipfile.ZipFile(io.BytesIO(git(ROOT, "archive", "--format=zip", rev, "codepilot"))) as z:
        z.extractall(base)
    sys.path[:0] = [str(base), str(ROOT)]
    from codepilot.agent import Agent
    from codepilot.model import ModelClient, ModelClientError, _input_token_upper_bound
    from codepilot.schemas import Task, ToolResult
    from codepilot.tools.builtins import ReadFileTool, ApplyPatchTool, RunTestsTool, GitDiffTool
    from codepilot.tools.registry import ToolRegistry
    from codepilot.tools.execute import run_tests
    from scripts import run_cp12_real_model as budget

    files, issue, test, extra = inputs()[name]
    root = base / "repo"
    root.mkdir()
    for path, data in files.items():
        (root / path).write_bytes(data)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")

    def verify(source, independent=False):
        folder = Path(tempfile.mkdtemp(dir=base))
        for path in files:
            (folder / path).write_bytes((source / path).read_bytes())
        (folder / "test_case.py").write_text(test + (extra if independent else ""), encoding="utf8")
        return run_tests(folder, CMD, timeout_seconds=40, execution_mode="docker", docker_image=IMAGE)

    red = verify(root)
    check(red.exit_code == 1 and "1 failed" in red.stdout and "AssertionError" in red.stdout + red.stderr
          or red.exit_code == 1 and "1 failed" in red.stdout and "assert " in red.stdout)
    if not live:
        return dict(baseline_exit=1, revision=rev, case=name)
    trace = []
    registry = ToolRegistry(root, CMD, execution_mode="docker", docker_image=IMAGE,
                            tool_types=[ReadFileTool, ApplyPatchTool, RunTestsTool, GitDiffTool])
    execute = registry.execute

    def safe(call):
        if call.name == "run_tests" and not call.arguments:
            r = verify(root)
            result = ToolResult(tool_name=call.name, ok=r.ok, exit_code=r.exit_code,
                                stdout="通过" if r.ok else "未通过")
        elif call.name in ("read_file", "apply_patch") and call.arguments.get("path") not in files:
            result = ToolResult(tool_name="denied", ok=False)
        else:
            result = execute(call)
        trace.append([call.name if call.name in {"read_file","apply_patch","run_tests","git_diff"} else "other",
                      result.ok, result.exit_code])
        return result.model_copy(update={"stderr": "", "stdout": result.stdout if result.ok else "未通过"})
    registry.execute = safe

    class Meter:
        calls = used = incoming = outgoing = 0
        uncertain = False

        def complete(self, messages, tools=(), *, max_completion_tokens=None):
            limit = min(max_completion_tokens or 1536, 1536)
            payload = dict(messages=[m.to_api_dict() for m in messages], tools=[t.model_dump() for t in tools])
            body = json.dumps(payload, ensure_ascii=False).lower()
            bound = _input_token_upper_bound(payload)
            if (re.search(r"sk-[A-Za-z0-9]{16}", body) or self.calls >= 6 or self.uncertain or self.used + bound + limit > 36000
                    or any(s in body for s in ("users\\\\", "e:\\\\", "e:/job", "test_case.py"))):
                raise ModelClientError("local gate")
            self.calls += 1
            self.uncertain = True
            reply = client.complete(messages, tools, max_completion_tokens=limit)
            check(0 < reply.input_tokens <= bound and 0 < reply.output_tokens <= limit)
            self.incoming += reply.input_tokens
            self.outgoing += reply.output_tokens
            self.used = self.incoming + self.outgoing
            self.uncertain = False
            return reply

    cfg = budget.ModelConfig.from_env(ROOT / ".env")
    check(cfg.base_url.rstrip("/") in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
          and cfg.model in budget.ALLOWED_MODELS)
    client = ModelClient(cfg)
    meter = Meter()
    meter.config = cfg
    start = time.monotonic()
    result = Agent(meter, registry).run(Task(repo_path=root, instruction=issue+" 请用 read_file 读取相关行，apply_patch 修改源码，run_tests 通过后结束。",
                                            test_command=CMD, max_steps=6, max_total_tokens=36000,
                                            max_elapsed_seconds=180))
    patch = git(root, "diff", "HEAD")
    changed = git(root, "diff", "--name-only", "HEAD").decode().splitlines()
    check(set(changed) <= files.keys())
    clean = base / "clean"
    git(base, "clone", "--no-local", "-q", str(root), str(clean))
    if patch:
        (base / "change.diff").write_bytes(patch)
        git(clean, "apply", str(base / "change.diff"))
    visible = verify(clean).ok
    independent = verify(clean, True).ok
    return dict(case=name, revision=rev, baseline_exit=1, agent=result.status, steps=result.steps,
                visible=visible, independent=independent, first_pass=bool(patch and independent and visible and result.status=="success"),
                patch_sha256=digest(patch), changed=changed, trace=trace, requests=meter.calls,
                input_tokens=meter.incoming, output_tokens=meter.outgoing, uncertain=meter.uncertain,
                charge_bound=0.324 if meter.uncertain else round(meter.incoming*0.00000225+meter.outgoing*0.000009,8),
                elapsed_ms=round((time.monotonic()-start)*1000))



def main(mode):
    check(mode in ("freeze", "offline", "execute"))
    check(subprocess.check_output(["docker","image","inspect","codepilot-runner:0.1","--format","{{.Id}}"]).decode().strip()==IMAGE)
    manifest = OUT / "trial-freeze.json"
    if mode == "freeze":
        return save(manifest, freeze())
    check(freeze() == json.loads(manifest.read_text()))
    live = mode == "execute"
    report = OUT / ("trial-paid.json" if live else "trial-offline.json")
    check(not report.exists())
    if live:
        sys.path.insert(0,str(ROOT))
        from scripts import run_cp12_real_model as b
        prior = json.loads(LEDGER.read_text(encoding="utf8"))
        check(not any(x["run_id"] == TRIAL for x in prior["completed_runs"]))
        check(b.CAP_CNY == 30 and b.load_budget_ledger(LEDGER,required_reserve_cny=RESERVE)["remaining_cap_cny"] >= RESERVE)
        check(len(json.loads((OUT/"trial-offline.json").read_text())["rows"])==4)
        balance = b.check_provider_balance(b.ModelConfig.from_env(ROOT/".env"), required_balance_cny=RESERVE)
        check(math.isfinite(balance) and balance>=RESERVE)
        b.reserve_budget_run(LEDGER, TRIAL, report.name, RESERVE)
    rows = []
    for name in inputs():
        for rev in REVS:
            r = subprocess.run([sys.executable,"-I",__file__,"child",mode,rev,name],capture_output=True,timeout=360)
            if r.returncode:
                print("child blocked",name,rev[:7],r.returncode, r.stdout[-140:] if not live else "")
                return 2
            row = json.loads(r.stdout)
            rows.append(row)
            print(name, rev[:7], row.get("agent","red"), row.get("requests",0),flush=True)
            if live:
                save(OUT/f"trial-{name}-{rev[:7]}.json",row)
                if row["uncertain"]:
                    break
        if rows[-1].get("uncertain"):
            break
    save(report,dict(rows=rows, manifest=digest(manifest.read_bytes())))
    if live:
        total = round(sum(x["charge_bound"] for x in rows),8)
        check(total <= RESERVE)
        b.settle_budget_run(LEDGER,TRIAL,report,total)
        print("charged upper",total)


if __name__ == "__main__":
    try:
        if sys.argv[1]=="child":
            check(sys.argv[3] in REVS)
            if sys.argv[2]=="execute":
                check(freeze()==json.loads((OUT/"trial-freeze.json").read_text()))
                check(sys.argv[4] in inputs())
                pending=json.loads(LEDGER.read_text())["pending_run"]
                check(pending["run_id"]==TRIAL and pending["reserve_cny"]==RESERVE)
                (LEDGER.parent/f"{TRIAL}-{sys.argv[3][:7]}-{sys.argv[4]}.lock").touch(exist_ok=False)
            print(json.dumps(one(sys.argv[3],sys.argv[4],sys.argv[2]=="execute")))
        else:
            sys.exit(main(sys.argv[1]))
    except Exception as e:
        import traceback
        print(type(e).__name__, [f.lineno for f in traceback.extract_tb(e.__traceback__)])
        sys.exit(1)
