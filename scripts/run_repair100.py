"""Batched expression repair diagnostic, independent of end-to-end Agent scores."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import ast
import json
import subprocess
import time
import uuid
from pathlib import Path

from evals.repair100 import CASES


def evaluate(expression_map):
    payload = {}
    for name, expression in expression_map.items():
        if not isinstance(expression, str) or len(expression) > 1200:
            continue
        try:
            tree = ast.parse(expression, mode="eval")
        except (ValueError, SyntaxError):
            continue
        if any(isinstance(n, ast.NamedExpr)
               or isinstance(n, ast.Attribute) and n.attr.startswith("_")
               or isinstance(n, ast.Name) and n.id.startswith("_") and n.id != "_" for n in ast.walk(tree)):
            continue
        payload[name] = expression
    fixture = Path("evals/repair100.py").resolve()
    runner = """import json, sys
from repair100 import passes, CASES
items=json.load(sys.stdin)
print(json.dumps([case.name for case in CASES if case.name in items and passes(case, items[case.name])]))"""
    result = subprocess.run(["docker","run","--rm","-i","--network","none","--read-only",
                             "--cap-drop","ALL","--security-opt","no-new-privileges",
                             "--memory","128m","--pids-limit","32","--cpus","1","--user","10001:10001",
                             "-v",f"{fixture}:/suite/repair100.py:ro","-w","/suite",
                             "codepilot-runner:0.1","python","-B","-c",runner],
                            input=json.dumps(payload),capture_output=True,text=True,check=True,timeout=30)
    return set(json.loads(result.stdout))


def main():
    from codepilot.model import ModelClient, ModelConfig
    from codepilot.schemas import ChatMessage
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", required=True, action="store_true")
    parser.add_argument("--only", nargs="+", choices=[case.name for case in CASES])
    args = parser.parse_args()
    cases = [c for c in CASES if not args.only or c.name in args.only]
    if evaluate({"even":"x%2==0"}) != {"even"}:
        raise RuntimeError("sandbox smoke failed")
    model = ModelClient(ModelConfig.from_env())
    report = Path("reports") / ("repair100-" + uuid.uuid4().hex[:10] + ".jsonl")
    report.parent.mkdir(exist_ok=True)
    print(report,flush=True)

    def score(job):
        group, retry = job
        problems = {c.name:[c.issue,c.broken,repr(c.examples[0][0])] for c in group}
        prompt = ("Repair each Python 3.12 expression using only variable x and builtins, no imports, "
                  "no I/O, no assignment. Preserve required return types. Reply ONLY as one JSON object "
                  "mapping each supplied key to its corrected expression string. "
                  "No double-underscore names or imports. Use single quotes in Python. Each input is [requirement,buggy expression,example input repr].\n" + json.dumps(problems))
        record = dict(cases=list(problems), phase="recovery" if retry else "direct")
        before = time.monotonic()
        try:
            reply = model.complete([ChatMessage(role="user",content=prompt)],max_completion_tokens=5500 if retry else 1800, direct_json=not retry)
            record.update(input_tokens=reply.input_tokens,output_tokens=reply.output_tokens)
            answers = json.loads((reply.text or "").strip().removeprefix("```json").removesuffix("```"))
            answers = {k:answers[k] for k in problems if k in answers}
            passed = evaluate(answers)
            record.update(answers=answers,passed=sorted(passed),failed=sorted(set(problems)-passed))
        except Exception as error:
            record.update(error=type(error).__name__,failed=list(problems))
        record["seconds"]=round(time.monotonic()-before,3)
        return record

    started = time.monotonic()
    pending = {c.name for c in cases}
    retryable = set()
    calls = 0
    with ThreadPoolExecutor(max_workers=3) as pool, report.open("x",encoding="utf8") as stream:
        batches = [(cases[i:i+3], False) for i in range(0,len(cases),3)]
        for phase in ("direct", "recovery"):
            if phase == "recovery":
                # One bounded second attempt per miss. Never retry provider or Docker errors.
                batches = [([c], True) for c in cases if c.name in retryable][:12]
            for record in pool.map(score, batches):
                calls += 1
                print(json.dumps(record),file=stream,flush=True)
                pending.difference_update(record.get("passed", []))
                if record.get("error") in (None, "JSONDecodeError"):
                    retryable.update(record["failed"])
            print(phase, "calls", calls, "remaining", sorted(pending),
                  "elapsed", round(time.monotonic()-started,2), flush=True)
    raise SystemExit(int(bool(pending)))


if __name__ == "__main__":
    main()
