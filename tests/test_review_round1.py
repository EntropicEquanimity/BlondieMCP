"""Regression tests for the findings of the first code review round (numbered as in the review)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from blondie_mcp import tools as T
from blondie_mcp.index import ProjectIndex
from blondie_mcp.server import _format_result

HEADER = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
A, B, C, S = "a" * 32, "b" * 32, "c" * 32, "5" * 32

windows_only = pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")


def _write(root: Path, rel: str, text: str | bytes, guid: str | None = None, meta: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    if guid:
        (root / (rel + ".meta")).write_text(f"fileFormatVersion: 2\nguid: {guid}\n{meta}", encoding="utf-8")


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "game"
    for folder in ("Assets", "ProjectSettings", "Packages"):
        (root / folder).mkdir(parents=True)
    return root


def _go(file_id: int, name: str, father: int = 0) -> str:
    return (
        f"--- !u!1 &{file_id}\nGameObject:\n  m_Name: {name}\n  m_IsActive: 1\n"
        f"--- !u!4 &{file_id + 100000}\nTransform:\n  m_GameObject: {{fileID: {file_id}}}\n"
        f"  m_Father: {{fileID: {father}}}\n"
    )


def _mb(fields: str, script: str = "{fileID: 0}") -> str:
    return HEADER + f"--- !u!114 &11400000\nMonoBehaviour:\n  m_Script: {script}\n  m_Name: x\n{fields}"


def _ref(guid: str) -> str:
    return f"{{fileID: 11500000, guid: {guid}, type: 3}}"


def _scripted_scene(guid: str) -> str:
    component = f"--- !u!114 &3\nMonoBehaviour:\n  m_GameObject: {{fileID: 1}}\n  m_Script: {_ref(guid)}\n"
    return HEADER + _go(1, "Obj") + component


def _move(root: Path, src: str, dst: str) -> None:
    (root / dst).parent.mkdir(parents=True, exist_ok=True)
    (root / src).rename(root / dst)
    (root / (src + ".meta")).rename(root / (dst + ".meta"))


def _junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def test_01_moved_and_duplicated_assets_stay_resolvable(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Foo.cs", "class Foo {}", S)
    _write(root, "Assets/s.unity", _scripted_scene(S), A)
    _write(root, "Assets/B.cs", "x", B)
    _write(root, "Assets/B copy.cs", "x", B)
    index = ProjectIndex(root)

    _move(root, "Assets/Foo.cs", "Assets/Sub/Foo.cs")
    assert T.missing_references(index)["files"] == []
    assert index.guid_to_path[S] == "Assets/Sub/Foo.cs"

    winner = index.guid_to_path[B]
    (root / winner).unlink()
    (root / (winner + ".meta")).unlink()
    index.refresh()
    assert index.guid_to_path[B] != winner

    _move(root, "Assets/Sub/Foo.cs", "Assets/Other/Foo.cs")  # between sessions, through the disk cache
    again = ProjectIndex(root)
    assert again.guid_to_path[S] == "Assets/Other/Foo.cs"
    assert T.missing_references(again)["files"] == []


def test_02_package_samples_do_not_take_over_project_files(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Foo.cs", "class Foo {}", S)
    _write(root, "Assets/Samples/s.unity", _scripted_scene(S), A)
    _write(root, "Library/PackageCache/com.x@1/Samples~/s.unity", _scripted_scene(S), A)
    _write(root, "Library/PackageCache/com.x@1/Runtime/Copy.cs", "class Copy {}", S)
    _write(root, "Assets/.hidden/H.cs", "x", B)
    index = ProjectIndex(root)

    assert [a["path"] for a in T.find_assets(index, type="scene")["assets"]] == ["Assets/Samples/s.unity"]
    assert index.guid_to_path[S] == "Assets/Foo.cs"
    assert [r["file"] for r in T.find_references(index, "Assets/Foo.cs")["references"]] == ["Assets/Samples/s.unity"]
    assert B not in index.guid_to_path


@windows_only
def test_03_junctions_stay_inside_the_project_and_cycles_end(tmp_path):
    root = _project(tmp_path)
    outside = tmp_path / "outside"
    _write(outside, "Secret.cs", "x", C)
    _write(root, "Assets/A.cs", "x", A)
    _write(root, "Shared/In.cs", "x", B)
    _junction(root / "Assets/Out", outside)
    _junction(root / "Assets/In", root / "Shared")
    _junction(root / "Assets/J1", root / "Assets")
    _junction(root / "Assets/J2", root / "Assets")

    index = ProjectIndex(root)

    assert C not in index.guid_to_path
    assert index.guid_to_path[A] == "Assets/A.cs"
    assert index.guid_to_path[B] == "Assets/In/In.cs"


def test_04_binary_files_are_listed_as_skipped(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Tree.prefab", HEADER + _go(1, "Tree"), B)
    _write(root, "Assets/Terrain.asset", b"\x00\x00\x00\x16binary\x00", C)
    index = ProjectIndex(root)
    expected = [{"file": "Assets/Terrain.asset", "reason": "binary_serialization"}]

    assert T.find_references(index, "Assets/Tree.prefab")["skipped"] == expected
    assert T.missing_references(index)["skipped"] == expected


def test_05_prefab_used_in_is_complete_or_says_it_is_not(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/P.prefab", HEADER + _go(1, "P"), B)
    for n in range(150):
        _write(root, f"Assets/Levels/World/Level_{n:03}.asset", _mb(f"  p: {_ref(B)}\n"), f"{n + 1000:032x}")
    _write(root, "Assets/s.unity", "version https://git-lfs.github.com/spec/v1\noid x\n", A)
    index = ProjectIndex(root)

    full = T.prefab_info(index, "Assets/P.prefab", max_chars=10**6)
    assert len(full["used_in"]) == full["used_in_total"] == 150 and "more_available" not in full
    assert full["skipped"] == [{"file": "Assets/s.unity", "reason": "git_lfs_pointer"}]

    short = T.prefab_info(index, "Assets/P.prefab", max_chars=1500)
    assert short["more_available"] and short["used_in_total"] == 150
    assert 0 < len(short["used_in"]) < 150 and short["tree"] == ["P"]
    assert len(json.dumps(short)) < 1900


def test_06_other_asset_types_metas_and_local_packages_are_searched(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/m.mat", HEADER + "--- !u!21 &2100000\nMaterial:\n  m_Name: m\n", B)
    ref = f"{{fileID: 2100000, guid: {B}, type: 2}}"
    _write(root, "Assets/t.terrainlayer", HEADER + f"--- !u!1953259897 &1\nTerrainLayer:\n  m: {ref}\n", A)
    escaped = json.dumps({"m_Value": json.dumps({"texture": {"fileID": 1, "guid": B}})})
    _write(root, "Assets/g.shadergraph", escaped, C)
    _write(root, "Assets/model.fbx", "x", "e" * 32, f"ModelImporter:\n  externalObjects:\n  - second: {ref}\n")
    renderer = f"--- !u!23 &5\nMeshRenderer:\n  m: {ref}\n"
    _write(root, "Local/com.in/package.json", "{}")
    _write(root, "Local/com.in/In.prefab", HEADER + renderer, "1" * 32)
    outside = tmp_path / "com.out"
    _write(outside, "package.json", "{}")
    _write(outside, "Out.prefab", HEADER + renderer, "2" * 32)
    _write(outside, "Out.fbx", "x", "3" * 32, f"ModelImporter:\n  x: {ref}\n")
    deps = {"com.in": "file:../Local/com.in", "com.out": "file:../../com.out"}
    _write(root, "Packages/manifest.json", json.dumps({"dependencies": deps}))

    out = T.find_references(ProjectIndex(root), "Assets/m.mat")

    assert {r["file"] for r in out["references"]} == {
        "Assets/t.terrainlayer",
        "Assets/g.shadergraph",
        "Assets/model.fbx.meta",
        "Packages/com.in/In.prefab",
        "Packages/com.out/Out.fbx.meta",  # outside the project only .meta files are read
    }
    assert "com.out" in out["not_scanned"]


def test_07_missing_references_covers_materials_and_empty_scripts(tmp_path):
    root = _project(tmp_path)
    ref = f"{{fileID: 1, guid: {'d' * 32}, type: 3}}"
    for name, guid in (("m.mat", A), ("c.controller", B), ("a.anim", C), ("o.overrideController", S)):
        _write(root, f"Assets/{name}", HEADER + f"--- !u!21 &1\nMaterial:\n  t: {ref}\n", guid)
    _write(root, "Assets/so.asset", _mb(""), "1" * 32)
    mixer = HEADER + f"--- !u!241 &24100000\nAudioMixerController:\n  m_ExposedParameters:\n  - guid: {'f' * 32}\n"
    _write(root, "Assets/x.mixer", mixer, "2" * 32)

    out = T.missing_references(ProjectIndex(root))

    by_file = {f["file"]: f for f in out["files"]}
    assert set(by_file) == {"Assets/m.mat", "Assets/c.controller", "Assets/a.anim", "Assets/o.overrideController", "Assets/so.asset"}
    assert by_file["Assets/so.asset"]["missing_scripts"] == [{"reason": "zero_guid", "count": 1}]
    assert ".overrideController" in out["scanned"]


def test_08_variant_with_an_added_child_is_still_a_variant(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Base.prefab", HEADER + _go(1, "Base"), B)
    variant = (
        "--- !u!1001 &100\nPrefabInstance:\n  m_Modification:\n    m_TransformParent: {fileID: 0}\n"
        f"    m_Modifications: []\n  m_SourcePrefab: {{fileID: 100100000, guid: {B}, type: 3}}\n"
        "--- !u!4 &101 stripped\nTransform:\n  m_PrefabInstance: {fileID: 100}\n"
    )
    _write(root, "Assets/V.prefab", HEADER + variant + _go(200, "Extra", father=101), A)

    out = T.prefab_info(ProjectIndex(root), "Assets/V.prefab")

    assert out["variant_of"] == "Assets/Base.prefab"


def test_09_surrogates_can_be_sent(tmp_path):
    root = _project(tmp_path)
    fields = '  pair: "\\uD83D\\uDE00"\n  lone: "\\uD83D!"\n'
    _write(root, "Assets/X.asset", _mb(fields), A)
    _write(root, "Assets/s.unity", HEADER + _go(1, '"\\uD83D\\uDE00"'), B)
    index = ProjectIndex(root)

    out = T.scriptable_object(index, "Assets/X.asset")
    assert out["fields"]["pair"] == "\U0001f600" and out["fields"]["lone"] == "\ufffd!"
    _format_result(out).encode("utf-8")
    assert "\U0001f600" in T.scene_tree(index, "Assets/s.unity")
    assert _format_result({"x": "\ud83d\ude00 \udc00"}).encode("utf-8")


@pytest.mark.parametrize(
    "value",
    [
        "&a [*a]",
        "\n    - &a0 [x,x,x,x,x,x,x,x,x]\n"
        + "".join(f"    - &a{i} [{','.join([f'*a{i - 1}'] * 9)}]\n" for i in range(1, 9)),
    ],
    ids=["self_reference", "bomb"],
)
def test_10_yaml_aliases_are_a_parse_error(tmp_path, value):
    root = _project(tmp_path)
    _write(root, "Assets/X.asset", _mb(f"  f: {value}\n"), A)
    assert T.scriptable_object(ProjectIndex(root), "Assets/X.asset")["error"] == "parse_error"


def test_10_ampersands_and_stars_in_text_are_not_aliases(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/X.asset", _mb("  f: Tom & Jerry *\n"), A)
    assert T.scriptable_object(ProjectIndex(root), "Assets/X.asset")["fields"]["f"] == "Tom & Jerry *"


@pytest.mark.parametrize(
    "manifest", [b"[]", b'{"dependencies":[]}', b'{"dependencies":{"a":"\xe9"}}', b"[" * 100000]
)
def test_11_a_bad_manifest_does_not_break_the_tools(tmp_path, manifest):
    root = _project(tmp_path)
    _write(root, "Packages/manifest.json", manifest)
    assert T.project_overview(ProjectIndex(root))["packages"] == {}


def test_11_bom_manifest_and_damaged_cache(tmp_path):
    root = _project(tmp_path)
    _write(root, "Packages/manifest.json", b'\xef\xbb\xbf{"dependencies":{"a":"1"}}')
    _write(root, "Assets/A.cs", "x", A)
    index = ProjectIndex(root)
    assert T.project_overview(index)["packages"] == {"a": "1"}
    for damaged in ("[]", '{"version":2,"entries":[]}', '{"version":2,"entries":{"k":[1,2,3,4,5,6]}}', "{"):
        index._cache_file().write_text(damaged, encoding="utf-8")
        assert ProjectIndex(root).guid_to_path == {A: "Assets/A.cs"}


def test_12_ambiguous_names_are_capped_and_addressable(tmp_path):
    root = _project(tmp_path)
    scene = HEADER + _go(1, "Root") + "".join(_go(i, "Cube", 100001) for i in range(2, 302))
    _write(root, "Assets/s.unity", scene, A)
    index = ProjectIndex(root)

    out = T.object_detail(index, "Assets/s.unity", "Cube")
    assert out["candidates_total"] == 300 and len(out["candidates"]) == 20
    assert out["candidates"][0] == "&2 Root/Cube"
    assert len(json.dumps(T.object_detail(index, "Assets/s.unity", "Cube", max_chars=300))) < 450
    assert T.object_detail(index, "Assets/s.unity", "&2")["game_object"] == "Cube"


def test_13_redirected_cli_output_holds_any_name(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/\u732b.cs", "x", A)
    run = subprocess.run(
        [sys.executable, "-c", "from blondie_mcp.cli import main; main()", "find_assets", "-p", str(root)],
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"},
    )
    assert run.returncode == 0, run.stderr
    assert "\u732b" in run.stdout.decode("utf-8")


def test_14_deep_hierarchy_and_odd_values(tmp_path):
    root = _project(tmp_path)
    scene = HEADER + _go(1, "n") + "".join(_go(i, "n", i - 1 + 100000) for i in range(2, 1501))
    _write(root, "Assets/s.unity", scene, A)
    fields = "  b: !!binary aGVsbG8=\n  s: !!set {a: null}\n  r: {fileID: abc}\n  t: !!timestamp 2020-01-01\n"
    _write(root, "Assets/X.asset", _mb(fields), B)
    odd = "--- !u!1 &1\nGameObject:\n  m_Name: O\n--- !u!4 &2\nTransform:\n  m_GameObject: {fileID: 1}\n"
    _write(root, "Assets/o.unity", HEADER + odd + "  m_LocalPosition: !!set {a: null}\n  m_Father: {fileID: abc}\n", C)
    index = ProjectIndex(root)

    assert T.scene_tree(index, "Assets/s.unity")["more_available"]
    assert T.scene_tree(index, "Assets/s.unity", max_chars=10**8).count("\n") == 1499
    assert T.scene_tree(index, "Assets/s.unity", depth=1) == "n\n  n"
    json.dumps(T.scriptable_object(index, "Assets/X.asset"))
    assert T.object_detail(index, "Assets/o.unity", "O")["transform"]["position"] == ["a"]


@pytest.mark.parametrize("changed", ["manifest.json", "packages-lock.json"])
def test_15_package_cache_is_rescanned_when_the_manifest_changes(tmp_path, changed):
    root = _project(tmp_path)
    _write(root, "Library/PackageCache/com.x@1/P.cs", "x", A)
    index = ProjectIndex(root)

    shutil.rmtree(root / "Library/PackageCache/com.x@1")
    _write(root, "Library/PackageCache/com.x@2/P.cs", "x", B)
    index.refresh()
    assert B not in index.guid_to_path  # nothing says the packages changed

    _write(root, f"Packages/{changed}", '{"dependencies":{}}')
    index.refresh()
    assert B in index.guid_to_path and A not in index.guid_to_path
