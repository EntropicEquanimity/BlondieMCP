"""Regression tests for the issues in the 0.2.2 tester report."""

from __future__ import annotations

import json
from pathlib import Path

from blondie_mcp import tools as T
from blondie_mcp.index import ProjectIndex
from blondie_mcp.tools import _json_size, _shrink
from blondie_mcp.yamlparse import parse_unity_yaml

PREFAB_GUID = "a" * 32
OTHER_GUID = "b" * 32
SCRIPT_GUID = "c" * 32
CLIP_GUID = "d" * 32
MISSING_GUID = "e" * 32

HEADER = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"


def _write(root: Path, rel: str, text: str, guid: str | None = None) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if guid:
        (root / (rel + ".meta")).write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")


def _project(tmp_path: Path) -> Path:
    for folder in ("Assets", "ProjectSettings", "Library/PackageCache"):
        (tmp_path / folder).mkdir(parents=True)
    return tmp_path


def _go(file_id: int, name: str, transform: int, father: int = 0, children: tuple[int, ...] = ()) -> str:
    kids = "".join(f"\n  - {{fileID: {c}}}" for c in children) or " []"
    return (
        f"--- !u!1 &{file_id}\nGameObject:\n  m_Name: {name}\n  m_IsActive: 1\n"
        f"--- !u!4 &{transform}\nTransform:\n  m_GameObject: {{fileID: {file_id}}}\n"
        f"  m_LocalPosition: {{x: 1, y: 2, z: 3}}\n  m_Children:{kids}\n  m_Father: {{fileID: {father}}}\n"
    )


def _instance(file_id: int, name: str, parent: int = 0, guid: str = PREFAB_GUID) -> str:
    return (
        f"--- !u!1001 &{file_id}\nPrefabInstance:\n  m_Modification:\n    m_TransformParent: {{fileID: {parent}}}\n"
        f"    m_Modifications:\n    - target: {{fileID: 5, guid: {guid}, type: 3}}\n"
        f"      propertyPath: m_Name\n      value: {name}\n"
        f"  m_SourcePrefab: {{fileID: 100100000, guid: {guid}, type: 3}}\n"
    )


def _stripped(class_id: int, kind: str, file_id: int, instance: int) -> str:
    return f"--- !u!{class_id} &{file_id} stripped\n{kind}:\n  m_PrefabInstance: {{fileID: {instance}}}\n"


def _script_component(file_id: int, owner: int, guid: str = SCRIPT_GUID) -> str:
    return (
        f"--- !u!114 &{file_id}\nMonoBehaviour:\n  m_GameObject: {{fileID: {owner}}}\n"
        f"  m_Script: {{fileID: 11500000, guid: {guid}, type: 3}}\n"
    )


# Canvas instance (two inner transforms, two inner GameObjects) with an added subtree and component,
# and a second instance nested under one of its inner transforms. No SceneRoots, as in Unity 2020.
NESTED_SCENE = (
    HEADER
    + _go(1, "Level", 2, children=(30,))
    + _instance(10, "Canvas")
    + _stripped(4, "Transform", 30, 10)
    + _stripped(4, "Transform", 31, 10)
    + _stripped(1, "GameObject", 32, 10)
    + _stripped(1, "GameObject", 33, 10)
    + _go(40, "Added", 41, father=31, children=(43,))
    + _go(42, "Grandchild", 43, father=41)
    + _script_component(50, 33)
    + _instance(20, "Inner", parent=31)
    + _instance(60, "Child", parent=2, guid=OTHER_GUID)
)


def _nested_project(tmp_path: Path) -> Path:
    root = _project(tmp_path)
    _write(root, "Assets/Menu.prefab", HEADER + _go(5, "Menu", 6), PREFAB_GUID)
    _write(root, "Assets/Other.prefab", HEADER + _go(5, "Other", 6), OTHER_GUID)
    _write(root, "Assets/Clicker.cs", "class Clicker {}", SCRIPT_GUID)
    _write(root, "Assets/S.unity", NESTED_SCENE, "1" * 32)
    return root


def test_prefab_instance_hierarchy_lists_everything_once(tmp_path):
    index = ProjectIndex(_nested_project(tmp_path))
    lines = T.scene_tree(index, "Assets/S.unity").split("\n")
    names = [(len(line) - len(line.lstrip()), line.split()[0]) for line in lines]
    assert names == [
        (0, "Level"),
        (2, "Child"),
        (0, "Canvas"),
        (2, "Added"),
        (4, "Grandchild"),
        (2, "Inner"),
    ]
    canvas = next(line for line in lines if line.startswith("Canvas"))
    assert "(prefab Assets/Menu.prefab) [1 overrides]" in canvas and "Clicker" in canvas
    # stripped ids still resolve to the instance node
    detail = T.object_detail(index, "Assets/S.unity", "&33")
    assert detail["game_object"] == "Canvas" and detail["components"][0]["type"] == "Script Clicker"
    assert T.object_detail(index, "Assets/S.unity", "Canvas/Added/Grandchild")["game_object"] == "Grandchild"


def test_game_objects_lists_only_real_referrers(tmp_path):
    index = ProjectIndex(_nested_project(tmp_path))
    hits = T.find_references(index, "Assets/Other.prefab")["references"]
    assert hits == [{"file": "Assets/S.unity", "game_objects": ["Child"]}]
    hits = T.find_references(index, "Assets/Menu.prefab")["references"]
    assert hits[0]["game_objects"] == ["Canvas", "Inner"]
    assert T.script_usage(index, "Clicker")["usages"][0]["game_objects"] == ["Canvas"]


def test_equals_scalar_and_bad_file_do_not_fail_project_tools(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Eq.prefab", HEADER + _go(1, "=", 2) + "--- !u!114 &3\nMonoBehaviour:\n  m_text: =\n", "1" * 32)
    _write(root, "Assets/Bad.prefab", HEADER + "--- !u!1 &1\nGameObject:\n  m_Name: [unclosed\n", "2" * 32)
    index = ProjectIndex(root)
    assert T.object_detail(index, "Assets/Eq.prefab", "=")["game_object"] == "="
    out = T.missing_references(index)
    assert out["skipped"] == [{"file": "Assets/Bad.prefab", "reason": "parse_error"}]
    assert T.prefab_info(index, "Assets/Bad.prefab")["error"] == "parse_error"


def test_find_references_scans_playables_and_project_settings(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Clip.anim", HEADER, CLIP_GUID)
    ref = f"--- !u!114 &1\nMonoBehaviour:\n  m_Clip: {{fileID: 1, guid: {CLIP_GUID}, type: 2}}\n"
    _write(root, "Assets/Cut.playable", HEADER + ref, "1" * 32)
    _write(root, "ProjectSettings/QualitySettings.asset", HEADER + ref)
    _write(root, "Assets/Gone.playable", HEADER + ref.replace(CLIP_GUID, MISSING_GUID), "2" * 32)
    index = ProjectIndex(root)
    out = T.find_references(index, "Assets/Clip.anim")
    assert [h["file"] for h in out["references"]] == ["Assets/Cut.playable", "ProjectSettings/QualitySettings.asset"]
    empty = T.find_references(index, "f" * 32)
    assert empty["references"] == []
    assert ".playable" in empty["scanned"] and "ProjectSettings/*.asset" in empty["scanned"]
    assert [f["file"] for f in T.missing_references(index)["files"]] == ["Assets/Gone.playable"]


def test_nonexistent_paths_say_file_not_found(tmp_path):
    index = ProjectIndex(_project(tmp_path))
    for out in (
        T.scene_tree(index, "Assets/No.unity"),
        T.prefab_info(index, "Assets/No.prefab"),
        T.scriptable_object(index, "Assets/No.asset"),
        T.object_detail(index, "Assets/No.unity", "X"),
    ):
        assert out["error"] == "file_not_found"


def test_git_lfs_pointer_is_reported(tmp_path):
    root = _project(tmp_path)
    pointer = "version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 1\n"
    _write(root, "Assets/L.unity", pointer, "1" * 32)
    index = ProjectIndex(root)
    out = T.scene_tree(index, "Assets/L.unity")
    assert out["error"] == "git_lfs_pointer" and "git lfs pull" in out["hint"]
    assert T.find_references(index, "f" * 32)["skipped"] == [{"file": "Assets/L.unity", "reason": "git_lfs_pointer"}]


def test_missing_package_cache_warning(tmp_path):
    root = _project(tmp_path)
    (root / "Library" / "PackageCache").rmdir()
    _write(root, "Packages/manifest.json", json.dumps({"dependencies": {"com.example.ui": "1.0.0"}}))
    _write(root, "Assets/S.unity", HEADER + _go(1, "A", 2) + _script_component(3, 1, MISSING_GUID), "1" * 32)
    _write(root, "Assets/Clean.unity", HEADER + _go(1, "A", 2), "2" * 32)
    index = ProjectIndex(root)
    assert "warning: Packages are not downloaded" in T.scene_tree(index, "Assets/S.unity")
    assert "Packages" in T.object_detail(index, "Assets/S.unity", "A")["warning"]
    assert "warning" not in T.scene_tree(index, "Assets/Clean.unity")
    assert "warning" not in T.object_detail(index, "Assets/Clean.unity", "A")


def test_yes_no_on_off_names_stay_strings(tmp_path):
    root = _project(tmp_path)
    names = ["On", "Off", "Yes", "No", "true"]
    text = HEADER + "".join(_go(10 + i, name, 20 + i) for i, name in enumerate(names))
    _write(root, "Assets/S.unity", text, "1" * 32)
    lines = T.scene_tree(ProjectIndex(root), "Assets/S.unity").split("\n")
    assert [line.split()[0] for line in lines] == names


def test_scriptable_object_integer_keys(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/D.asset", HEADER + "--- !u!114 &1\nMonoBehaviour:\n  table:\n    1: a\n    2: b\n", "1" * 32)
    out = T.scriptable_object(ProjectIndex(root), "Assets/D.asset")
    assert out["fields"]["table"] == {1: "a", 2: "b"}


def _size(out: object) -> int:
    return len(json.dumps(out, separators=(",", ":"), ensure_ascii=False))


def test_nested_fields_respect_max_chars(tmp_path):
    root = _project(tmp_path)
    rows = "".join(f"\n    - {{id: {i}, text: {'x' * 50}}}" for i in range(500))
    data = f"  m_Name: Big\n  first: keep\n  table:\n    rows:{rows}\n  last: keep\n"
    _write(root, "Assets/Big.asset", HEADER + "--- !u!114 &1\nMonoBehaviour:\n" + data, "1" * 32)
    comp = "--- !u!114 &3\nMonoBehaviour:\n  m_GameObject: {fileID: 1}\n" + data
    _write(root, "Assets/P.prefab", HEADER + _go(1, "P", 2) + comp, PREFAB_GUID)
    for i in range(60):
        _write(root, f"Assets/Uses{i:02}.unity", HEADER + _instance(10, "P"), f"{i:032x}")
    index = ProjectIndex(root)

    out = T.scriptable_object(index, "Assets/Big.asset", max_chars=1500)
    assert _size(out) <= 1600 and out["more_available"]
    assert out["fields"]["first"] == "keep" and out["fields"]["last"] == "keep"

    out = T.object_detail(index, "Assets/P.prefab", "P", max_chars=1500)
    assert _size(out) <= 1600 and out["more_available"] and out["components"]

    out = T.prefab_info(index, "Assets/P.prefab", max_chars=600)
    assert _size(out) <= 700 and out["tree"] and len(out["used_in"]) < 60


def test_object_detail_shows_transform(tmp_path):
    root = _project(tmp_path)
    rect = (
        "--- !u!1 &7\nGameObject:\n  m_Name: UI\n"
        "--- !u!224 &8\nRectTransform:\n  m_GameObject: {fileID: 7}\n  m_AnchorMin: {x: 0, y: 0}\n"
        "  m_SizeDelta: {x: 10, y: 20}\n  m_Father: {fileID: 0}\n"
    )
    mods = "".join(
        f"    - target: {{fileID: 6, guid: {PREFAB_GUID}, type: 3}}\n      propertyPath: m_Local{kind}.{axis}\n"
        f"      value: 4\n"
        for kind, axes in (("Position", "xyz"), ("Rotation", "wxyz"))
        for axis in axes
    )
    inst = _instance(10, "Inst").replace("    m_Modifications:\n", "    m_Modifications:\n" + mods)
    _write(root, "Assets/Src.prefab", HEADER + _go(5, "Src", 6), PREFAB_GUID)
    _write(root, "Assets/S.unity", HEADER + _go(1, "A", 2) + rect + inst, "1" * 32)
    index = ProjectIndex(root)
    a = T.object_detail(index, "Assets/S.unity", "A")
    assert a["transform"]["position"] == {"x": 1, "y": 2, "z": 3}
    ui = T.object_detail(index, "Assets/S.unity", "UI")["transform"]
    assert ui["type"] == "RectTransform" and ui["size_delta"] == {"x": 10, "y": 20}
    overrides = T.object_detail(index, "Assets/S.unity", "Inst")["transform_overrides"]
    assert overrides["position"] == {"x": 4, "y": 4, "z": 4}


def test_name_override_of_a_child_does_not_rename_the_instance(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Button.prefab", HEADER + _go(5, "Button", 6, children=(8,)) + _go(7, "Label", 8, father=6), PREFAB_GUID)
    # Button variant: its root is an instance, so the root ids are instance id XOR inner id.
    _write(root, "Assets/Variant.prefab", HEADER + _instance(1000, "Variant"), OTHER_GUID)

    def child_first(text: str, guid: str) -> str:
        child = f"    - target: {{fileID: 7, guid: {guid}, type: 3}}\n      propertyPath: m_Name\n      value: Cost\n"
        return text.replace("    m_Modifications:\n", "    m_Modifications:\n" + child)

    plain = child_first(_instance(10, "Buy"), PREFAB_GUID)
    only_child = child_first(_instance(11, "x").replace("fileID: 5,", "fileID: 99,"), PREFAB_GUID)
    nested = child_first(_instance(12, "Sell", guid=OTHER_GUID).replace("fileID: 5,", f"fileID: {1000 ^ 5},"), OTHER_GUID)
    _write(root, "Assets/S.unity", HEADER + plain + only_child + nested, "1" * 32)
    lines = T.scene_tree(ProjectIndex(root), "Assets/S.unity").split("\n")
    assert [line.split()[0] for line in lines] == ["Buy", "Button", "Sell"]


def test_spec_matches_readme():
    spec = (Path(__file__).resolve().parents[1] / "docs" / "SPEC.md").read_text(encoding="utf-8")
    assert "Python 3.10+" in spec and "BLONDIE_PROJECT" in spec


def test_legacy_prefab_header_is_not_an_instance(tmp_path):
    root = _project(tmp_path)
    header = "--- !u!1001 &100100000\nPrefab:\n  m_Modification:\n    m_TransformParent: {fileID: 0}\n  m_IsPrefabParent: 1\n"
    _write(root, "Assets/Old.prefab", HEADER + header + _go(1, "Old", 2), "1" * 32)
    assert T.prefab_info(ProjectIndex(root), "Assets/Old.prefab")["tree"] == ["Old"]


def test_many_skipped_files_do_not_crowd_out_results(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/T.mat", HEADER, PREFAB_GUID)
    ref = f"--- !u!114 &1\nMonoBehaviour:\n  m: {{fileID: 1, guid: {PREFAB_GUID}, type: 2}}\n"
    for i in range(5):
        _write(root, f"Assets/Use{i}.asset", HEADER + ref, f"{i + 1:032x}")
    pointer = "version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 1\n"
    for i in range(150):
        _write(root, f"Assets/Art/Lfs{i:03}.asset", pointer, f"{i + 100:032x}")
    out = T.find_references(ProjectIndex(root), "Assets/T.mat")
    assert len(out["references"]) == 5
    assert out["skipped_total"] == 150 and len(out["skipped"]) <= 5


def test_variant_root_follows_base_changes(tmp_path):
    root = _project(tmp_path)
    _write(root, "Assets/Var.prefab", HEADER + _instance(1000, "Var"), OTHER_GUID)
    child = f"    - target: {{fileID: {1000 ^ 7}, guid: {OTHER_GUID}, type: 3}}\n      propertyPath: m_Name\n      value: Cost\n"

    def scene(base_root: int) -> str:
        inst = _instance(12, "Sell", guid=OTHER_GUID).replace("fileID: 5,", f"fileID: {1000 ^ base_root},")
        return HEADER + inst.replace("    m_Modifications:\n", "    m_Modifications:\n" + child)

    _write(root, "Assets/S.unity", scene(5), "1" * 32)
    index = ProjectIndex(root)
    T.scene_tree(index, "Assets/S.unity")  # base not there yet
    _write(root, "Assets/Base.prefab", HEADER + _go(5, "Base", 6), PREFAB_GUID)
    assert T.scene_tree(index, "Assets/S.unity").startswith("Sell ")
    _write(root, "Assets/Base.prefab", HEADER + _go(55, "Base", 66) + "\n", PREFAB_GUID)
    _write(root, "Assets/S.unity", scene(55), "1" * 32)
    assert T.scene_tree(index, "Assets/S.unity").startswith("Sell ")


def test_source_is_checked_once_per_build(tmp_path, monkeypatch):
    import blondie_mcp.model as M

    root = _project(tmp_path)
    _write(root, "Assets/Src.prefab", HEADER + _go(5, "Src", 6), PREFAB_GUID)
    _write(root, "Assets/S.unity", HEADER + "".join(_instance(100 + i, f"n{i}") for i in range(50)), "1" * 32)
    index = ProjectIndex(root)
    checked: list[str] = []
    real = M.safe_path
    monkeypatch.setattr(M, "safe_path", lambda *a: (checked.append(a[1]), real(*a))[1])
    T.scene_tree(index, "Assets/S.unity")
    assert checked == ["Assets/Src.prefab"]


def test_stripped_components_are_shown_on_the_instance(tmp_path):
    root = _nested_project(tmp_path)
    stripped = (
        "--- !u!114 &50 stripped\nMonoBehaviour:\n  m_PrefabInstance: {fileID: 10}\n  m_GameObject: {fileID: 32}\n"
        f"  m_Script: {{fileID: 1, guid: {SCRIPT_GUID}, type: 3}}\n"
    )
    scene = HEADER + _instance(10, "Inst") + _stripped(1, "GameObject", 32, 10) + stripped
    _write(root, "Assets/T.unity", scene, "3" * 32)
    index = ProjectIndex(root)
    assert "[Clicker]" in T.scene_tree(index, "Assets/T.unity")
    components = T.object_detail(index, "Assets/T.unity", "Inst")["components"]
    assert components == [{"type": "Script Clicker", "from_source_prefab": True}]


def test_escaped_strings_respect_max_chars(tmp_path):
    root = _project(tmp_path)
    rows = "".join(f"\n  k{i}: '{chr(34) * 200}'" for i in range(40))
    _write(root, "Assets/D.asset", HEADER + "--- !u!114 &1\nMonoBehaviour:" + rows + "\n", "1" * 32)
    index = ProjectIndex(root)
    for limit in (600, 1500, 3000):
        assert _size(T.scriptable_object(index, "Assets/D.asset", max_chars=limit)) <= limit + 100


def test_names_that_look_like_other_yaml_types_stay_as_written():
    names = ["null", "Null", "~", "007", "1_000", "1.50", "0x1F", "+5", "12:30"]
    for name in names:
        docs = parse_unity_yaml(f"{HEADER}--- !u!1 &1\nGameObject:\n  m_Name: {name}\n")
        assert docs[0].data["m_Name"] == name


def test_one_large_field_does_not_drop_all_the_others():
    fields = {"glyphs": [{"i": i, "pad": "x" * 40} for i in range(300)]}
    fields.update({f"setting{i}": i for i in range(400)})
    out = _shrink(fields, 6000)
    assert "glyphs" in out and "setting100" in out
    assert _json_size(out) <= 6000
