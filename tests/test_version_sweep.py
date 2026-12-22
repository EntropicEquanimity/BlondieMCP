"""Regression tests for the bugs found by running the tools across public repos and Unity versions."""

from __future__ import annotations

from pathlib import Path

from blondie_mcp import tools as T
from blondie_mcp.index import ProjectIndex

HEADER = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"


def _write(root: Path, rel: str, text: str, guid: str | None = None, meta: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if guid:
        (root / (rel + ".meta")).write_text(f"fileFormatVersion: 2\nguid: {guid}\n{meta}", encoding="utf-8")


def _project(tmp_path: Path) -> Path:
    for folder in ("Assets", "ProjectSettings", "Library/PackageCache"):
        (tmp_path / folder).mkdir(parents=True)
    return tmp_path


def _go(file_id: int, name: str, extra: str = "") -> str:
    return (
        f"--- !u!1 &{file_id}\nGameObject:\n  m_Name: {name}\n  m_IsActive: 1\n"
        f"--- !u!4 &{file_id + 1}\nTransform:\n  m_GameObject: {{fileID: {file_id}}}\n  m_Father: {{fileID: 0}}\n{extra}"
    )


def _mb(file_id: int, guid: str, name: str) -> str:
    return (
        f"--- !u!114 &{file_id}\nMonoBehaviour:\n"
        f"  m_Script: {{fileID: 11500000, guid: {guid}, type: 3}}\n  m_Name: {name}\n  value_{name}: 1\n"
    )


def test_library_folder_inside_assets_is_indexed(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Prefabs/Library/Shelf.prefab", HEADER + _go(1, "Shelf"), "1" * 32)
    _write(root, "Packages/com.x/Runtime/Library/A.cs", "class A {}", "2" * 32)
    _write(root, "Packages/com.x/Library/Cached.cs", "class Cached {}", "3" * 32)
    index = ProjectIndex(root)
    assert "Assets/Prefabs/Library/Shelf.prefab" in index.path_to_guid
    assert "Packages/com.x/Runtime/Library/A.cs" in index.path_to_guid
    assert "Packages/com.x/Library/Cached.cs" not in index.path_to_guid


def test_folder_reference_is_not_missing_and_folders_are_not_counted(tmp_path):
    root = _project(tmp_path)
    (root / "Assets/Art").mkdir()
    (root / "Assets/Art.meta").write_text(f"fileFormatVersion: 2\nguid: {'2' * 32}\nfolderAsset: yes\n")
    ref = f"  folder: {{fileID: 102900000, guid: {'2' * 32}, type: 3}}\n"
    _write(root, "Assets/Refs.asset", HEADER + _mb(11400000, "a" * 32, "Refs") + ref, "3" * 32)
    _write(root, "Assets/Main.cs", "class Main {}", "a" * 32)
    for index in (ProjectIndex(root), ProjectIndex(root)):  # second one loads the disk cache
        assert T.scriptable_object(index, "Assets/Refs.asset")["fields"]["folder"] == "Assets/Art"
        assert T.missing_references(index)["files"] == []
        assert T.project_overview(index)["asset_counts"]["other"] == 0
        assert "Assets/Art" not in [a["path"] for a in T.find_assets(index)["assets"]]


def _model_root_name(tmp_path: Path, table: str, root_id: int, children=((100000, "Geom_LOD0"),)) -> str:
    root = _project(tmp_path)
    _write(root, "Assets/Rock.fbx", "", "d" * 32, "ModelImporter:\n" + table)
    mods = "".join(
        f"    - target: {{fileID: {fid}, guid: {'d' * 32}, type: 3}}\n"
        f"      propertyPath: m_Name\n      value: {name}\n      objectReference: {{fileID: 0}}\n"
        for fid, name in children + ((root_id, "Rock"),)
    )
    prefab = (
        "--- !u!1001 &7985\nPrefabInstance:\n  m_Modification:\n    m_TransformParent: {fileID: 0}\n"
        f"    m_Modifications:\n{mods}  m_SourcePrefab: {{fileID: 100100000, guid: {'d' * 32}, type: 3}}\n"
    )
    _write(root, "Assets/Rock.prefab", HEADER + prefab, "e" * 32)
    return T.prefab_info(ProjectIndex(root), "Assets/Rock.prefab")["root_name"]


def test_model_root_from_internal_id_table(tmp_path):
    table = (
        "  internalIDToNameTable:\n  - first:\n      1: 100000\n    second: Geom_LOD0\n"
        "  - first:\n      1: 100006\n    second: //RootNode\n"
    )
    assert _model_root_name(tmp_path, table, 100006) == "Rock"


def test_model_root_from_recycle_names(tmp_path):
    table = "  fileIDToRecycleName:\n    100000: Geom_LOD0\n    100006: //RootNode\n    400006: //RootNode\n"
    assert _model_root_name(tmp_path, table, 100006) == "Rock"


def test_model_root_falls_back_without_a_table(tmp_path):
    assert _model_root_name(tmp_path, "  internalIDToNameTable: []\n", 919132149155446097, children=()) == "Rock"


def test_scriptable_object_prefers_the_main_object(tmp_path):
    root = _project(tmp_path)
    text = HEADER + _mb(-8964208677139223352, "b" * 32, "Sub") + _mb(11400000, "a" * 32, "Profile")
    _write(root, "Assets/Profile.asset", text, "c" * 32)
    out = T.scriptable_object(ProjectIndex(root), "Assets/Profile.asset")
    assert out["name"] == "Profile"


def test_object_name_containing_a_slash(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/S.unity", HEADER + _go(1, "TMP SubMesh [TMPro/Sprite]"), "f" * 32)
    out = T.object_detail(ProjectIndex(root), "Assets/S.unity", "TMP SubMesh [TMPro/Sprite]")
    assert out["game_object"] == "TMP SubMesh [TMPro/Sprite]"


def test_unknown_component_is_named_from_its_document(tmp_path):
    root = _project(tmp_path)
    collider = "--- !u!64 &9\nMeshCollider:\n  m_GameObject: {fileID: 1}\n"
    _write(root, "Assets/S.unity", HEADER + _go(1, "Wall", collider), "f" * 32)
    index = ProjectIndex(root)
    assert "Wall [MeshCollider]" in T.scene_tree(index, "Assets/S.unity")
    assert T.object_detail(index, "Assets/S.unity", "Wall")["components"][0]["type"] == "MeshCollider"


def test_same_named_scripts_are_reported_and_selectable_by_path(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/A/Dup.cs", "class Dup {}", "4" * 32)
    _write(root, "Assets/B/Dup.cs", "class Dup {}", "5" * 32)
    _write(root, "Assets/UseB.asset", HEADER + _mb(11400000, "5" * 32, "UseB"), "6" * 32)
    index = ProjectIndex(root)
    first = T.script_usage(index, "Dup")
    assert first["script"] == "Assets/A/Dup.cs"
    assert first["other_scripts"] == ["Assets/B/Dup.cs"]
    picked = T.script_usage(index, "Assets\\B\\Dup.cs")
    assert [u["file"] for u in picked["usages"]] == ["Assets/UseB.asset"]
    assert "other_scripts" not in picked
