"""Static checks for the optional webhook server dependency contract."""

import tomllib
from pathlib import Path


def test_server_extra_declares_fastapi_and_uvicorn_without_importing_them():
    project_file = Path(__file__).resolve().parents[1] / "pyproject.toml"
    project = tomllib.loads(project_file.read_text(encoding="utf-8"))
    server_dependencies = project["project"]["optional-dependencies"]["server"]

    assert any(item.startswith("fastapi>=") for item in server_dependencies)
    assert any(item.startswith("uvicorn>=") for item in server_dependencies)
    assert "server*" in project["tool"]["setuptools"]["packages"]["find"]["include"]
