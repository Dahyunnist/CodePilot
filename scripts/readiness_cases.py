"""Local scoring only. Public MIT pytest snapshots, never load private tests."""
import hashlib
from pathlib import Path

SOURCES = {
    "5413": ("450d2646233c670654744d3d24330b69895bb9d2", {
        "_code/code.py": "36d2ffe9fa804c47c02f282d1da722b706dc2f39f36eb3c507152d27c0df4525"}),
    "5221": ("4a2fdce62b73944030cff9b3e52862868ca9584d", {
        "fixtures.py": "36617727b117c24b4726a3ddc7d8fcf7a0e36263668c07ecfb7b9cc4d6e275a0",
        "python.py": "1b6445f85145f9ab6c281c3bab16a4aead0c378ee35b4eb5b98b16511630cedc"}),
}
ISSUES = {
    "5413": "pytest 5413。exception_info.py 的 ExceptionInfo.__str__ 对已捕获异常应像直接捕获异常一样显示消息，保留未填充值的行为。",
    "5221": "pytest 5221。请检查 fixtures.py 中 FixtureDef 的作用域数据，并修复 display.py 的 _showfixtures_main，让非默认作用域在普通及详细输出中按 [scope] 显示，默认 function 仍省略。",
}


def sources(root: Path, case: str):
    original = {}
    repo = root / f"pytest-dev__pytest-{case}" / "repo"
    if "MIT License" not in (repo / "LICENSE").read_text(encoding="utf8")[:80]:
        raise ValueError("license")
    for name, expected in SOURCES[case][1].items():
        data = (repo / "src/_pytest" / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("source hash")
        original[name] = data.decode().splitlines(keepends=True)
    if case == "5413":
        return {"exception_info.py": "class ExceptionInfo:\n" + "".join(
            original["_code/code.py"][420:425] + original["_code/code.py"][536:542])}
    return {"fixtures.py": "".join(original["fixtures.py"][810:840]),
            "display.py": "".join(original["python.py"][1302:1355])}


VISIBLE = {
    "5413": """from exception_info import ExceptionInfo
from types import SimpleNamespace as NS
import exception_info as module
module.ReprFileLocation = lambda path, line, message: f"{path}:{line}: {message}"
def captured(error):
    obj = object.__new__(ExceptionInfo)
    obj._excinfo = (type(error), error, None)
    obj.traceback = [NS(path='sample.py', lineno=0)]
    obj.exconly = lambda: type(error).__name__ + ': ' + str(error)
    return obj
def test_message():
    assert str(captured(ValueError('invalid'))) == 'invalid'
""",
    "5221": """import display, fixtures, _pytest.config
from types import SimpleNamespace as NS
def render(scope, verbose):
    lines = []
    fixtures.scope2index = lambda *a, **kw: 0
    fixtures.getfuncargnames = lambda *a, **kw: ()
    fixture = fixtures.FixtureDef(None, '', 'client', lambda: None, scope, None)
    manager = NS(_arg2fixturedefs={'client': [fixture]})
    session = NS(perform_collect=lambda: None, _fixturemanager=manager)
    display.py = NS(path=NS(local=lambda: NS(bestrelpath=lambda loc: loc)))
    display.getlocation = lambda *a: 'file.py:1'
    writer = NS(line=lambda text='', **kw: lines.append(text), sep=lambda *a: None)
    from unittest.mock import patch
    with patch.object(_pytest.config, 'create_terminal_writer', lambda cfg: writer):
        display._showfixtures_main(NS(getvalue=lambda name: verbose), session)
    return next(line for line in lines if 'client' in line)
def test_output():
    assert '[session]' in render('session', 0)
""",
}
EXTRA = {
    "5413": """def test_other():
    for exc in (RuntimeError(), KeyError('key'), ValueError('a\\\\nb')):
        assert str(captured(exc)) == str(exc)
    empty = object.__new__(ExceptionInfo)
    empty._excinfo = None
    assert str(empty) == repr(empty)
""",
    "5221": """def test_other():
    assert render('function', 0) == 'client'
    assert '[module]' in render('module', 1)
    assert 'file.py:1' in render('module', 1)
""",
}
