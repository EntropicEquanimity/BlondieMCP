from __future__ import annotations

import time
from pathlib import Path

from blondie_mcp.index import ProjectIndex

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_guid_map_tower_defense():
    index = ProjectIndex(FIXTURES / "TowerDefense")
    assert index.guid_to_path["f1e1a1c1000000010000000000000001"] == "Assets/Scripts/Health.cs"
    assert index.guid_to_path["aabb0011000000010000000000000001"] == "Assets/Prefabs/Tower.prefab"
    assert "fa11deadc0de00000000000000000001" not in index.guid_to_path


def test_library_meta_not_indexed_except_package_cache():
    index = ProjectIndex(FIXTURES / "TowerDefense")
    library_paths = [p for p in index.path_to_guid if p.startswith("Library/")]
    assert all(p.startswith("Library/PackageCache/") for p in library_paths)
    assert "fa11deadc0de00000000000000000001" not in index.guid_to_path


def test_package_cache_guid_resolvable_not_in_find_assets():
    from blondie_mcp import tools as T

    index = ProjectIndex(FIXTURES / "TowerDefense")
    pkg_guid = "cccc0001000000010000000000000001"
    assert pkg_guid in index.guid_to_path
    assert index.guid_source[pkg_guid] == "package"
    assert "PackageDiagnostics" in index.guid_to_path[pkg_guid]
    assets = T.find_assets(index, type="script")["assets"]
    assert not any(pkg_guid == a["guid"] for a in assets)


def test_builtin_shader_guid_not_missing_in_material_scan():
    from blondie_mcp import tools as T

    index = ProjectIndex(FIXTURES / "TowerDefense")
    out = T.missing_references(index, scene=None, max_chars=20000)
    all_missing = []
    for entry in out.get("files", []):
        all_missing.extend(entry.get("missing_guids", []))
    assert "0000000000000000f000000000000000" not in all_missing


def test_asset_type_lists():
    index = ProjectIndex(FIXTURES / "TowerDefense")
    scenes = index.assets_by_type["scene"]
    assert "Assets/Scenes/Main.unity" in scenes
    assert "Assets/Scenes/Menu.unity" in scenes


def test_cache_refresh_after_touch(tmp_path: Path):
    project = tmp_path / "FakeUnity"
    (project / "Assets").mkdir(parents=True)
    (project / "ProjectSettings").mkdir()
    script = project / "Assets" / "Foo.cs"
    script.write_text("// foo", encoding="utf-8")
    meta = project / "Assets" / "Foo.cs.meta"
    meta.write_text(
        "fileFormatVersion: 2\nguid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n",
        encoding="utf-8",
    )

    index = ProjectIndex(project)
    assert index.guid_to_path["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"] == "Assets/Foo.cs"

    meta.write_text(
        "fileFormatVersion: 2\nguid: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n",
        encoding="utf-8",
    )
    time.sleep(0.01)
    index.refresh()
    assert "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" not in index.guid_to_path
    assert index.guid_to_path["bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"] == "Assets/Foo.cs"