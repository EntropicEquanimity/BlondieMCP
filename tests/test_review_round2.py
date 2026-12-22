"""Regression tests for the findings of the second code review round (numbered as in the review)."""

from __future__ import annotations

import json
from pathlib import Path
import os

import pytest

from blondie_mcp import tools as T
from blondie_mcp.index import ProjectIndex
from blondie_mcp.server import _format_result
from test_review_round1 import A, B, C, HEADER, S, _go, _junction, _mb, _project, _ref, _scripted_scene, _write, windows_only


def _size(result) -> int:
    return len(_format_result(result))


@windows_only
@pytest.mark.parametrize("link", ["Assets/Linked", "Assets", "Packages"])
def test_01_junctions_leading_outside_are_reported(tmp_path, link):
    root = _project(tmp_path)
    outside = tmp_path / "outside"
    _write(outside, "Foo.cs", "class Foo {}", S)
    if (root / link).is_dir():
        (root / link).rmdir()
    _junction(root / link, outside)
    scene = "Assets/s.unity" if link != "Assets" else "ProjectSettings/s.unity"
    _write(root, scene, _scripted_scene(S), A)
    index = ProjectIndex(root)

    assert index.skipped_links == [link]
    assert link in T.project_overview(index)["warning"]
    assert link in T.missing_references(index)["warning"]
    if link != "Assets":
        assert f"MISSING({S})" in T.scene_tree(index, scene)
        assert "link to outside" in T.scene_tree(index, scene)
        assert "link to outside" in T.object_detail(index, scene, "Obj")["warning"]


def test_01_outside_file_symlinks_are_reported(tmp_path):
    root = _project(tmp_path)
    _write(tmp_path / "outside", "Foo.cs", "class Foo {}", S)
    try:
        os.symlink(tmp_path / "outside" / "Foo.cs.meta", root / "Assets" / "Foo.cs.meta")
    except OSError:
        pytest.skip("symlinks need extra rights here")
    _write(root, "Assets/p.prefab", _scripted_scene(S), A)
    _write(root, "Assets/so.asset", _mb("", _ref(S)), B)
    index = ProjectIndex(root)

    assert index.skipped_links == ["Assets/Foo.cs.meta"]
    assert "link to outside" in T.prefab_info(index, "Assets/p.prefab")["warning"]
    assert "link to outside" in T.scriptable_object(index, "Assets/so.asset")["warning"]


def test_02_prefab_is_not_listed_as_using_itself(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/p.prefab", HEADER + _go(1, "P") + f"  # {{fileID: 1, guid: {A}, type: 3}}\n", A)
    assert T.prefab_info(ProjectIndex(root), "Assets/p.prefab")["used_in"] == []


def test_03_unmatched_filter_and_negative_depth(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/s.unity", HEADER + _go(1, "Obj"), A)
    index = ProjectIndex(root)
    assert "matches" in T.scene_tree(index, "Assets/s.unity", path_filter="nothing")
    assert "Obj" in T.scene_tree(index, "Assets/s.unity", depth=-1)


@pytest.mark.parametrize("folder", ["Scenes", "assets/scenes", "./Assets/Scenes", ".\\Assets\\Scenes\\"])
def test_04_folder_spellings(tmp_path, folder):
    root = _project(tmp_path)
    _write(root, "Assets/Scenes/s.unity", HEADER, A)
    _write(root, "Assets/ScenesOld/t.unity", HEADER, B)
    found = T.find_assets(ProjectIndex(root), folder=folder)["assets"]
    assert [a["path"] for a in found] == ["Assets/Scenes/s.unity"]


def test_05_outputs_stay_within_max_chars(tmp_path):
    root = _project(tmp_path)
    many = "".join(_go(i, f'"o{i}"') for i in range(1, 1500))
    _write(root, "Assets/s.unity", HEADER + many, A)
    component = f"--- !u!114 &9000\nMonoBehaviour:\n  m_GameObject: {{fileID: 1}}\n  m_Script: {_ref(S)}\n"
    _write(root, "Assets/m.unity", HEADER + many + component, B)
    _write(root, "Assets/p.prefab", HEADER + _go(1, "P"), C)
    for i in range(300):
        _write(root, f"Assets/uses/u{i:03}.asset", _mb("", _ref(C)), f"{i + 1:032x}")
    index = ProjectIndex(root)  # no PackageCache, so a package warning applies to m.unity
    (root / "Packages" / "manifest.json").write_text('{"dependencies": {"com.x": "1.0.0"}}', encoding="utf-8")

    for limit in (1000, 3000, 6000):
        for scene in ("Assets/s.unity", "Assets/m.unity"):
            assert _size(T.scene_tree(index, scene, max_chars=limit)) <= limit
    assert "warning" in T.scene_tree(index, "Assets/m.unity")
    for limit in range(600, 6200, 397):
        assert _size(T.prefab_info(index, "Assets/p.prefab", max_chars=limit)) <= limit

    huge = "x" * 100_000
    for result in (
        T.find_assets(index, type=huge),
        T.find_references(index, huge),
        T.find_references(index, "Assets/" + "y/" * 5000),
        T.script_usage(index, huge),
        T.scene_tree(index, "Assets/s.unity", path_filter=huge),
        T.object_detail(index, "Assets/s.unity", huge),
        T.scriptable_object(index, huge),
    ):
        assert _size(result) < 700, json.dumps(result)[:100]


@pytest.mark.parametrize("name", ["s.unity", "p.prefab"])
def test_06_scriptable_object_refuses_scenes_and_prefabs(tmp_path, name):
    root = _project(tmp_path)
    _write(root, f"Assets/{name}", _scripted_scene(S), A)
    assert T.scriptable_object(ProjectIndex(root), f"Assets/{name}")["error"] == "not_scriptable"


def test_07_script_usage_accepts_a_file_name(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Sub/Health.cs", "class Health {}", S)
    assert T.script_usage(ProjectIndex(root), "health.cs")["script"] == "Assets/Sub/Health.cs"


def test_08_a_path_the_file_system_rejects_is_an_error_not_a_crash(tmp_path, monkeypatch):
    index = ProjectIndex(_project(tmp_path))

    def too_long(self):
        raise OSError(36, "File name too long")

    monkeypatch.setattr(Path, "is_symlink", too_long)
    assert T.find_references(index, "Assets/y/z")["error"] == "invalid_path"
