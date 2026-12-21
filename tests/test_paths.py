from __future__ import annotations

import os
from pathlib import Path

import pytest

from blondie_mcp.paths import find_project_root, safe_path

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_find_project_root_tower_defense():
    root = find_project_root(FIXTURES / "TowerDefense")
    assert (root / "Assets").is_dir()
    assert (root / "ProjectSettings").is_dir()


def test_safe_path_relative_inside():
    root = FIXTURES / "TowerDefense"
    p = safe_path(root, "Assets/Scenes/Main.unity")
    assert p.name == "Main.unity"
    assert root.resolve() in p.parents


def test_safe_path_rejects_parent_escape():
    root = FIXTURES / "TowerDefense"
    with pytest.raises(PermissionError):
        safe_path(root, "..")


def test_safe_path_rejects_absolute_outside(tmp_path: Path):
    root = FIXTURES / "TowerDefense"
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")
    with pytest.raises(PermissionError):
        safe_path(root, outside)


def test_safe_path_rejects_symlink_escape(tmp_path: Path):
    if not hasattr(os, "symlink"):
        pytest.skip("os.symlink not available")
    try:
        project = tmp_path / "proj"
        (project / "Assets").mkdir(parents=True)
        (project / "ProjectSettings").mkdir()
        secret = tmp_path / "secret.txt"
        secret.write_text("secret", encoding="utf-8")
        link = project / "Assets" / "escape.link"
        os.symlink(secret, link)
    except OSError:
        pytest.skip("symlink not permitted")

    with pytest.raises(PermissionError):
        safe_path(project, "Assets/escape.link")

def test_resolve_project_order(monkeypatch, tmp_path):
    from blondie_mcp.paths import resolve_project

    proj = tmp_path / "P"
    (proj / "Assets" / "Sub").mkdir(parents=True)
    (proj / "ProjectSettings").mkdir()
    other = tmp_path / "O"
    (other / "Assets").mkdir(parents=True)
    (other / "ProjectSettings").mkdir()
    monkeypatch.delenv("BLONDIE_PROJECT", raising=False)
    monkeypatch.delenv("UNITY_PROJECT", raising=False)

    monkeypatch.chdir(proj / "Assets" / "Sub")
    assert resolve_project(None) == (proj.resolve(), "working directory")
    monkeypatch.setenv("BLONDIE_PROJECT", str(other))
    assert resolve_project(None)[0] == other.resolve()
    assert resolve_project(str(proj))[1] == "--project"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BLONDIE_PROJECT")
    assert resolve_project(None) == (None, "none")
    with pytest.raises(ValueError):
        resolve_project(str(tmp_path))
