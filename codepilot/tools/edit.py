"""Precise repository editing and diff tools."""

import re
import subprocess
from pathlib import Path

from codepilot.tools.repo import RepositoryToolError, resolve_repo_path


class PatchError(RepositoryToolError):
    """Raised when an exact replacement cannot be applied safely."""


def apply_patch(repo_root: Path, path: str, old_text: str, new_text: str) -> str:
    """Replace exactly one matching text block in a UTF-8 file."""
    if not old_text:
        raise PatchError("old_text must not be empty")
    target = resolve_repo_path(repo_root, path)
    if not target.is_file():
        raise PatchError("path is not a file")

    try:
        content = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchError("file is not UTF-8 text") from exc

    # Map normalized match offsets to original bytes without rewriting unrelated lines.
    newline = re.compile(r"\r\n?|\n")
    needle = newline.sub("\n", old_text)
    normalized = newline.sub("\n", content)
    start = normalized.find(needle)
    if start < 0 or normalized.find(needle, start + 1) >= 0:
        matches = max(2, normalized.count(needle)) if start >= 0 else 0
        raise PatchError(f"old_text must match exactly once; found {matches}")
    end = start + len(needle)
    if "\r\n" in content:
        offsets = [m.start() - i for i, m in enumerate(re.finditer("\r\n", content))]
        start += sum(pos < start for pos in offsets)
        end += sum(pos < end for pos in offsets)
    separator = newline.search(content, start) or newline.search(content)
    replacement = newline.sub(separator.group() if separator else "\n", new_text)
    target.write_bytes((content[:start] + replacement + content[end:]).encode("utf-8"))
    return f"updated {path}"


def git_diff(repo_root: Path, max_chars: int = 20_000) -> str:
    """Return the current unstaged Git diff without external diff drivers."""
    root = repo_root.resolve(strict=True)
    if not (root / ".git").exists():
        raise RepositoryToolError("repository has no .git directory")

    completed = subprocess.run(
        [
            "git",
            "diff",
            "--no-ext-diff",
            "--no-color",
            "--",
            ".",
            ":(exclude,icase).env",
            ":(exclude,icase)**/.env",
            ":(exclude,icase).env.*",
            ":(exclude,icase)**/.env.*",
            ":(exclude,icase)*.key",
            ":(exclude,icase)**/*.key",
            ":(exclude,icase)*.pem",
            ":(exclude,icase)**/*.pem",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    if completed.returncode != 0:
        raise RepositoryToolError(completed.stderr.strip() or "git diff failed")
    if len(completed.stdout) <= max_chars:
        return completed.stdout
    return completed.stdout[:max_chars] + "\n... diff truncated"

