from __future__ import annotations

import json
import sys
from pathlib import Path

from blondie_mcp.index import ProjectIndex
from blondie_mcp import tools as T

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TD = FIXTURES / "TowerDefense"
PM = FIXTURES / "PlatformerMini"


def _td() -> ProjectIndex:
    return ProjectIndex(TD)


def _pm() -> ProjectIndex:
    return ProjectIndex(PM)


def test_project_overview_tower_defense():
    out = T.project_overview(_td(), max_chars=8000)
    assert out["unity_version"]
    assert len(out["build_scenes"]) == 2
    assert out["asset_counts"]["scene"] >= 2


def test_project_overview_platformer():
    out = T.project_overview(_pm())
    assert out["asset_counts"]["scene"] == 1


def test_find_assets_by_pattern_both_fixtures():
    td = T.find_assets(_td(), name_pattern="*Enemy*", type="prefab")
    paths = {a["path"] for a in td["assets"]}
    assert "Assets/Prefabs/Enemy.prefab" in paths
    assert "Assets/Prefabs/Enemy_Fast.prefab" in paths
    pm = T.find_assets(_pm(), name_pattern="Player", type="prefab")
    assert any("Player.prefab" in a["path"] for a in pm["assets"])


def test_scene_tree_main_hierarchy():
    text = T.scene_tree(_td(), "Assets/Scenes/Main.unity")
    assert isinstance(text, str)
    assert "Level" in text and "PlacedTower" in text and "Spawner" in text


def test_scene_tree_platformer_prefab_instance():
    text = T.scene_tree(_pm(), "Assets/Scenes/Level1.unity")
    assert isinstance(text, str)
    assert "Player_Instance" in text
    assert "prefab" in text and "overrides" in text


def test_object_detail_hierarchy_path():
    out = T.object_detail(_td(), "Assets/Scenes/Main.unity", "Level/PlacedTower")
    assert out["game_object"] == "PlacedTower"
    fields = {}
    for c in out["components"]:
        if c["type"].startswith("Script TowerController"):
            fields = c.get("fields", {})
    assert fields.get("accentMaterial") == "MISSING(11111111111111111111111111111111)"


def test_prefab_info_variant_source():
    out = T.prefab_info(_td(), "Assets/Prefabs/Enemy_Fast.prefab")
    assert out["variant_of"] == "Assets/Prefabs/Enemy.prefab"
    assert out["overrides_total"] >= 2


def test_prefab_info_nested_prefab():
    out = T.prefab_info(_td(), "Assets/Prefabs/Projectile.prefab")
    sources = {n["source"] for n in out["nested_prefabs"]}
    assert "Assets/Prefabs/Core.prefab" in sources


def test_prefab_info_used_in_enemy():
    out = T.prefab_info(_td(), "Assets/Prefabs/Enemy.prefab")
    files = {u["file"] for u in out["used_in"]}
    assert "Assets/Scenes/Main.unity" in files
    assert "Assets/Prefabs/Enemy_Fast.prefab" in files


def test_scriptable_object_level_data():
    out = T.scriptable_object(_pm(), "Assets/Data/Level1Data.asset")
    assert out["script"] == "Script LevelData"
    assert out["fields"]["levelName"] == "Forest Start"


def test_scriptable_object_binary_unsupported():
    out = T.scriptable_object(_pm(), "Assets/Art/Tileset.binary.asset")
    assert out.get("unsupported") == "binary serialization"


def test_find_references_by_path_and_guid():
    by_path = T.find_references(_td(), "Assets/Prefabs/Enemy.prefab")
    guid = by_path["guid"]
    by_guid = T.find_references(_td(), guid)
    assert len(by_guid["references"]) >= 2


def test_missing_references_main_scene():
    out = T.missing_references(_td(), scene="Assets/Scenes/Main.unity")
    main = out["files"][0]
    assert main["file"] == "Assets/Scenes/Main.unity"
    assert any("PlacedTower" in str(x) for x in main["missing_scripts"])
    assert "11111111111111111111111111111111" in main["missing_guids"]


def test_script_usage_health():
    out = T.script_usage(_td(), "Health")
    assert out["script"] == "Assets/Scripts/Health.cs"
    files = {u["file"] for u in out["usages"]}
    assert "Assets/Prefabs/Enemy.prefab" in files
    enemy_use = next(u for u in out["usages"] if u["file"] == "Assets/Prefabs/Enemy.prefab")
    assert "Enemy" in enemy_use["game_objects"]


def test_size_cap_more_available():
    out = T.find_assets(_td(), max_chars=80)
    assert out.get("more_available") is True
    assert "note" in out


def test_error_bad_scene_path():
    out = T.scene_tree(_td(), "../../outside.unity")
    assert "error" in out


def test_path_escape_rejected():
    out = T.object_detail(_td(), "../../../etc/passwd", "X")
    assert out["error"] == "invalid_path"


def test_scene_tree_cap_returns_dict():
    huge = T.scene_tree(_td(), "Assets/Scenes/Main.unity", max_chars=40)
    assert isinstance(huge, dict)
    assert huge.get("more_available") is True