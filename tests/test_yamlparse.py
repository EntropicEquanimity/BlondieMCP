from __future__ import annotations

from pathlib import Path

from blondie_mcp.yamlparse import (
    CLASS_NAMES,
    is_text_serialization,
    parse_unity_file,
    parse_unity_yaml,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_binary_detection_platformer():
    path = FIXTURES / "PlatformerMini" / "Assets" / "Art" / "Tileset.binary.asset"
    raw = path.read_bytes()
    assert not is_text_serialization(raw)
    result = parse_unity_file(path)
    assert result == {"unsupported": "binary serialization"}


def test_parse_tower_prefab_docs():
    path = FIXTURES / "TowerDefense" / "Assets" / "Prefabs" / "Tower.prefab"
    docs = parse_unity_file(path)
    assert isinstance(docs, list)
    class_ids = {d.class_id for d in docs}
    assert 1 in class_ids
    assert 4 in class_ids
    assert 114 in class_ids
    go = next(d for d in docs if d.class_id == 1)
    assert go.data["m_Name"] == "Tower"


def test_stripped_prefab_variant():
    path = FIXTURES / "TowerDefense" / "Assets" / "Prefabs" / "Enemy_Fast.prefab"
    docs = parse_unity_yaml(path.read_text(encoding="utf-8"))
    inst = next(d for d in docs if d.class_id == 1001)
    assert not inst.stripped
    assert inst.file_id == 100000
    stripped = [d for d in docs if d.stripped]
    assert len(stripped) >= 2


def test_class_name_table_includes_prefab_instance():
    assert CLASS_NAMES[1001] == "PrefabInstance"