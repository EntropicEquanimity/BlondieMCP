from __future__ import annotations

from pathlib import Path

from blondie_mcp.index import ProjectIndex
from blondie_mcp.model import (
    collect_missing_scripts,
    parse_scene_or_prefab,
    walk_hierarchy,
)
from blondie_mcp.resolve import format_reference, script_label

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _td_index() -> ProjectIndex:
    return ProjectIndex(FIXTURES / "TowerDefense")


def test_main_scene_hierarchy():
    index = _td_index()
    path = FIXTURES / "TowerDefense" / "Assets" / "Scenes" / "Main.unity"
    parsed = parse_scene_or_prefab(path, index)
    assert isinstance(parsed, object)
    roots = parsed.hierarchy_roots()
    names = {r.name for r in roots}
    assert "Level" in names
    assert "Directional Light" in names
    level = next(r for r in roots if r.name == "Level")
    rows = walk_hierarchy(parsed, level.transform_file_id or 0)
    child_names = {go.name for _d, go in rows if _d == 1}
    assert "Spawner" in child_names
    assert "PlacedTower" in child_names


def test_placed_tower_components_and_missing_script():
    index = _td_index()
    path = FIXTURES / "TowerDefense" / "Assets" / "Scenes" / "Main.unity"
    parsed = parse_scene_or_prefab(path, index)
    missing = collect_missing_scripts(parsed, index)
    assert any(m["game_object"] == "PlacedTower" and m["reason"] == "not_in_map" for m in missing)
    tower = next(g for g in parsed.game_objects if g.name == "PlacedTower")
    script_guids = [c.script_guid for c in tower.components if c.class_id == 114]
    assert "00000000deadbeef00000000deadbeef" in script_guids


def test_broken_material_reference_resolves_missing():
    index = _td_index()
    path = FIXTURES / "TowerDefense" / "Assets" / "Scenes" / "Main.unity"
    parsed = parse_scene_or_prefab(path, index)
    tower = next(g for g in parsed.game_objects if g.name == "PlacedTower")
    ctrl = next(c for c in tower.components if c.script_guid == "f1e1a1c1000000010000000000000002")
    ref = ctrl.data.get("accentMaterial", {})
    label = format_reference(ref, index=index, parsed=parsed)
    assert label == "MISSING(11111111111111111111111111111111)"


def test_enemy_fast_variant_source():
    index = _td_index()
    path = FIXTURES / "TowerDefense" / "Assets" / "Prefabs" / "Enemy_Fast.prefab"
    parsed = parse_scene_or_prefab(path, index)
    assert parsed.is_variant_root
    assert parsed.variant_source == "Assets/Prefabs/Enemy.prefab"
    assert len(parsed.prefab_instances) >= 1
    assert parsed.prefab_instances[0].modification_count == 2


def test_projectile_nested_prefab_instance():
    index = _td_index()
    path = FIXTURES / "TowerDefense" / "Assets" / "Prefabs" / "Projectile.prefab"
    parsed = parse_scene_or_prefab(path, index)
    nested = [pi for pi in parsed.prefab_instances if pi.source_guid == "aabb0011000000010000000000000005"]
    assert len(nested) == 1
    assert nested[0].source_prefab == "Assets/Prefabs/Core.prefab"


def test_script_label_uses_class_keyword():
    index = ProjectIndex(FIXTURES / "PlatformerMini")
    label = script_label("b2000000000000010000000000000001", index)
    assert label == "Script PlayerMovement"


def test_platformer_prefab_instance_in_scene():
    index = ProjectIndex(FIXTURES / "PlatformerMini")
    path = FIXTURES / "PlatformerMini" / "Assets" / "Scenes" / "Level1.unity"
    parsed = parse_scene_or_prefab(path, index)
    pi = next(pi for pi in parsed.prefab_instances if pi.source_guid == "b3000000000000010000000000000001")
    assert pi.modification_count == 3