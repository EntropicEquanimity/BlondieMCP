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


def test_library_meta_not_indexed():
    index = ProjectIndex(FIXTURES / "TowerDefense")
    assert not any("Library/" in p for p in index.path_to_guid)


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