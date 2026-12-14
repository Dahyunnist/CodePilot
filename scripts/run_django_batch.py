"""Run paid, selected SWE-bench Django regressions in separate Git workspaces."""
import argparse
import json
import shutil
import subprocess
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from codepilot.agent import Agent
from codepilot.model import ModelClient, ModelConfig
from codepilot.schemas import Task
from codepilot.tools.registry import ToolRegistry
from codepilot.tools.execute import run_tests

IMAGE = "swebench/sweb.eval.x86_64.django_1776_django-10924:latest"
DIGEST = "sha256:d41b289ea27a92ef6346702388e5ea0b8c8f48c41d83466a72c2dffb934007a1"


def run_one(folder, out, work):
    case = json.loads((folder / "case.json").read_text(encoding="utf-8-sig"))
    root = work / folder.name
    report = out / (folder.name + ".json")
    data = dict(instance_id=folder.name, base=case["source_commit"], image=DIGEST,
                test_command=case["test_command"], status="setup", official_harness=False)

    def save(status):
        data["status"] = status
        report.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")
        print(folder.name, status, flush=True)

    def git(*args):
        return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args],
                                       cwd=root, text=True, encoding="utf8", timeout=300)

    try:
        save("preparing")
        if root.exists():
            if git("status","--porcelain").strip():
                raise ValueError("dirty workspace")
        else:
            shutil.copytree(folder/"repo", root, ignore=shutil.ignore_patterns(".git","__pycache__"))
            for f in case["visible_test_files"]:
                target = (root/f).resolve()
                if not target.is_relative_to(root/"tests"):
                    raise ValueError("unexpected test path")
                shutil.copyfile(folder/"visible_tests"/f, target)
            git("init","-q")
            git("add",".")
            git("-c","user.name=Fixture","-c","user.email=test@example.invalid","commit","-qm","public regression")
        kw = dict(execution_mode="docker",docker_image=IMAGE,docker_python="/opt/miniconda3/envs/testbed/bin/python")
        cmd = case["test_command"]
        baseline = run_tests(root,cmd,timeout_seconds=120,**kw)
        log = baseline.stderr + baseline.stdout
        data["baseline"] = log[-2400:]
        if baseline.ok or "FAILED (" not in log or not all(t.split(".")[-1] in log for t in cmd[2:]):
            return save("baseline_unverified")
        save("baseline_failed_as_expected")
        task = Task(repo_path=root,instruction=case["instruction"]+"\nDo not modify tests. Run the specified full test command after fixing.",
                    test_command=cmd,baseline_test_observation=log[-2000:],max_steps=12)
        agent = Agent(ModelClient(ModelConfig.from_env().model_copy(update={"max_completion_tokens":2048})),ToolRegistry(root,cmd,test_timeout_seconds=120,**kw))
        result = agent.run(task)
        data["tools"] = [[r.tool_name, r.ok, r.error_type] for r in result.tool_results]
        data.update(agent_status=result.status,steps=result.steps,tokens=result.tokens,error=result.error)
        files = git("diff","--name-only","HEAD").splitlines()
        data["files"] = files
        if not files or not all(f.startswith("django/") and f.endswith(".py") for f in files):
            return save("invalid_or_missing_patch")
        data["model_patch"] = git("diff","HEAD")
        verify = run_tests(root,cmd,timeout_seconds=120,**kw)
        data["verification"] = (verify.stderr+verify.stdout)[-1200:]
        save("passed" if verify.ok and result.status=="success" else "failed")
    except Exception as exc:
        data["exception"] = type(exc).__name__
        save("error")


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("cases",type=Path)
    parser.add_argument("ids",nargs="+",choices=["10924","11001","11099","11133"])
    parser.add_argument("--execute",action="store_true",required=True)
    args=parser.parse_args()
    digest=subprocess.check_output(["docker","image","inspect",IMAGE,"--format","{{.Id}}"],text=True).strip()
    if digest != DIGEST:
        raise SystemExit("Unexpected Django image")
    batch="swe-"+uuid.uuid4().hex[:10]
    out=Path("reports")/batch
    out.mkdir(parents=True)
    print(out,flush=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[pool.submit(run_one,args.cases/("django__django-"+i),out,Path(".tmp").resolve()/batch)
              for i in dict.fromkeys(args.ids)]
        for job in jobs:
            job.result()
    raise SystemExit(int(any(json.loads(p.read_text(encoding="utf8"))["status"]!="passed" for p in out.glob("*.json"))))
