import hashlib
import hmac
import os
import uuid
from types import SimpleNamespace

import httpx
import pytest




def test_chat_clarifies_before_dispatch(tmp_path, monkeypatch):
    from codepilot.chat import converse
    lines = iter(["订单舍入有误", "以分为单位", "/fix", "确认"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    model = SimpleNamespace(complete=lambda *a, **kw: SimpleNamespace(text="请补充单位"))
    calls = []
    args = SimpleNamespace(repo=tmp_path, test_command="python -m pytest -q")
    assert converse(args, model, lambda argv, **kw: calls.append(argv) or 3) == 3
    assert calls[0][calls[0].index("--task")+1] == "订单舍入有误\n以分为单位"
    assert "--auto-approve-writeback" not in calls[0]


@pytest.mark.skipif(not os.getenv("CP_TEST_WEBHOOK_URL"), reason="requires remote test receiver")
def test_remote_signed_webhook():
    url = os.environ["CP_TEST_WEBHOOK_URL"]
    assert url.startswith("https://")
    check_delivery(url, os.environ['CP_TEST_WEBHOOK_SECRET'].encode())


def check_delivery(url, secret):
    body = b'{"action":"opened","repository":{"full_name":"example/repo"},"issue":{"title":"synthetic smoke","body":"test only"}}'

    assert secret
    headers = {"X-GitHub-Delivery": str(uuid.uuid4()), "X-GitHub-Event":"issues",
               "Content-Type":"application/json", "X-Hub-Signature-256":"sha256="+"0"*64}
    with httpx.Client(timeout=10, trust_env=False) as client:
        assert client.post(url, content=body, headers=headers).status_code == 401
        headers["X-Hub-Signature-256"] = "sha256="+hmac.new(secret,body,hashlib.sha256).hexdigest()
        response = client.post(url, content=body, headers=headers)
        assert response.status_code == 202 and response.json()["accepted"] is True

        repeat = client.post(url, content=body, headers=headers)
        assert repeat.status_code == 202 and repeat.json()["duplicate_delivery"] is True
        assert repeat.json()["task"]["task_id"] == response.json()["task"]["task_id"]


def test_webhook_tcp(tmp_path):
    import socket
    import threading
    import time
    import uvicorn
    from codepilot.webhook import TaskStore
    from server.app import create_app

    secret = uuid.uuid4().hex
    app = create_app(secret=secret, task_store=TaskStore(tmp_path / "queue.sqlite"),
                     repositories={"example/repo": tmp_path})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            check_delivery(f"http://127.0.0.1:{sock.getsockname()[1]}/webhooks/github", secret.encode())
        finally:
            server.should_exit = True
            thread.join(5)
        assert not thread.is_alive()


@pytest.mark.skipif(os.getenv("CP_PAID_CART") != "1", reason="explicit paid model opt-in")
def test_paid_cart_repair(tmp_path):
    import subprocess
    from codepilot.cli import main

    repo = tmp_path / "cart"
    repo.mkdir()
    for name, source in {
        "pricing.py": "def total(items):\n    return sum(price for price, qty in items)\n",
        "shipping.py": "def fee(amount):\n    return 0 if amount > 100 else 5\n",
        "test_cart.py": ("from pricing import total\nfrom shipping import fee\n"
                         "def test_qty():\n    assert total([(30, 3), (10, 1)]) == 100\n"
                         "def test_threshold():\n    assert fee(100)==0 and fee(99)==5\n"),
    }.items():
        (repo / name).write_text(source, encoding="utf8")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True)
    git("init")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "cart")
    root = tmp_path / "work"
    assert main(["run", "--repo", str(repo), "--skill", "synthetic-repair-eval",
                 "--task", "Fix quantity totals and the free shipping boundary. Do not change tests. Run full tests.",
                 "--test-command", "python -m pytest -q", "--execution", "docker",
                 "--workspace-root", str(root), "--reports-root", str(tmp_path / "reports"),
                 "--state-db", str(tmp_path / "state.sqlite")]) == 0
    assert not git("status", "--porcelain")
    fixed, = root.glob("*/pricing.py")
    assert fixed.read_bytes() != (repo / fixed.name).read_bytes()
    assert fixed.with_name("shipping.py").read_bytes() != (repo / "shipping.py").read_bytes()
    assert fixed.with_name("test_cart.py").read_bytes() == (repo / "test_cart.py").read_bytes()


@pytest.mark.parametrize("decision,flag", [("写回", "--approve"), ("拒绝", "--reject"), ("", None)])
def test_chat_writeback_requires_explicit_decision(tmp_path, monkeypatch, decision, flag):
    from codepilot.chat import converse
    lines = iter(["修复数量计算", "/fix", "确认", decision])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[0] == "run":
            kw["on_result"](SimpleNamespace(run_id="current"))
            return 3
        return 0

    model = SimpleNamespace(complete=lambda *a, **kw: SimpleNamespace(text="请核对预期"))
    args = SimpleNamespace(repo=tmp_path, test_command="python -m pytest -q")
    assert converse(args, model, run) == (0 if flag else 3)
    assert calls[1:] == ([["resume", "--run-id", "current", flag]] if flag else [])
