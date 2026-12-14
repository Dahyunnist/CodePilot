"""Regression tests for CodePilot's exact patch engine on trusted local expressions."""
from pathlib import Path
import pytest

from codepilot.tools.edit import apply_patch, PatchError
from evals.repair100 import CASES, passes


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_repair_example(case, tmp_path):
    path = Path("solution.py")
    source = tmp_path / path
    prefix = "# 演示\ndef solve(x):\n    return "
    source.write_bytes((prefix + case.broken + "\n").encode())
    assert not passes(case, case.broken)
    apply_patch(tmp_path, str(path), case.broken, case.reference)
    assert source.read_bytes() == (prefix + case.reference + "\n").encode()
    assert passes(case, case.reference)


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_multiline_patch_preserves_encoding(tmp_path, eol, bom):
    source = tmp_path / "sample.py"
    source.write_bytes(bom + eol.join(["# demo", "a=0", "b=0", ""]).encode())
    apply_patch(tmp_path, source.name, "a=0\nb=0", "a=1\nb=2")
    assert source.read_bytes() == bom + eol.join(["# demo", "a=1", "b=2", ""]).encode()


def test_ambiguous_overlapping_patch(tmp_path):
    source = tmp_path / "data.txt"
    source.write_bytes(b"aaa")
    with pytest.raises(PatchError):
        apply_patch(tmp_path, source.name, "aa", "Z")
    assert source.read_bytes() == b"aaa"
