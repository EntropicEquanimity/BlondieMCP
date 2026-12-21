from blondie_mcp.model import parse_scene_or_prefab

SCENE = """%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!1 &1
GameObject:
  m_Name: Level
  m_IsActive: 1
--- !u!4 &2
Transform:
  m_GameObject: {fileID: 1}
  m_Children:
  - {fileID: 30}
  m_Father: {fileID: 0}
--- !u!1001 &10
PrefabInstance:
  m_Modification:
    m_TransformParent: {fileID: 0}
    m_Modifications:
    - target: {fileID: 5, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}
      propertyPath: m_Name
      value: Menus
  m_SourcePrefab: {fileID: 100100000, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}
--- !u!1001 &20
PrefabInstance:
  m_Modification:
    m_TransformParent: {fileID: 2}
    m_Modifications:
    - target: {fileID: 5, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}
      propertyPath: m_Name
      value: Coin
  m_SourcePrefab: {fileID: 100100000, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}
--- !u!4 &30 stripped
Transform:
  m_PrefabInstance: {fileID: 20}
--- !u!1660057539 &9223372036854775807
SceneRoots:
  m_Roots:
  - {fileID: 2}
  - {fileID: 10}
"""


def test_prefab_instances_without_stripped_objects_are_listed(tmp_path):
    path = tmp_path / "S.unity"
    path.write_text(SCENE, encoding="utf-8")
    parsed = parse_scene_or_prefab(path)

    assert [g.name for g in parsed.hierarchy_roots()] == ["Level", "Menus"]
    coin = parsed.game_object_by_name("Coin")[0]
    assert coin.is_prefab_instance and coin.father_transform_id == 2
