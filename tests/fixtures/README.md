# Test fixture quirks

Hand-checked expectations for evals and unit tests reference this list.

## TowerDefense (`tests/fixtures/TowerDefense/`)

| Quirk | File | Details |
|-------|------|---------|
| Missing script | `Assets/Scenes/Main.unity` | `PlacedTower` has a `MonoBehaviour` (`&500022`) with `m_Script.guid` = `00000000deadbeef00000000deadbeef` (not in the GUID map). |
| Broken GUID reference | `Assets/Scenes/Main.unity` | `PlacedTower` `TowerController` (`&500023`) field `accentMaterial` references guid `11111111111111111111111111111111` (not in map). |
| Prefab variant | `Assets/Prefabs/Enemy_Fast.prefab` | Root is `PrefabInstance` sourcing `Assets/Prefabs/Enemy.prefab` (`aabb0011000000010000000000000002`); 2 property overrides (`m_Name`, `moveSpeed`). |
| Nested prefab | `Assets/Prefabs/Projectile.prefab` | Child `CoreVisual` is a `PrefabInstance` of `Assets/Prefabs/Core.prefab` (`aabb0011000000010000000000000005`). |
| Library decoy (not indexed) | `Library/ScriptAssemblies/Decoy.dll.meta` | guid `fa11deadc0de00000000000000000001` must **not** appear in `ProjectIndex`. |
| Scene hierarchy | `Assets/Scenes/Main.unity` | `Level` → `Spawner`, `PlacedTower`; roots via `SceneRoots` (`&600000`) on transforms `500001`, `510001`. |
| Build scenes | `ProjectSettings/EditorBuildSettings.asset` | `Main.unity`, `Menu.unity` enabled. |

## PlatformerMini (`tests/fixtures/PlatformerMini/`)

| Quirk | File | Details |
|-------|------|---------|
| Prefab instance + overrides | `Assets/Scenes/Level1.unity` | `Player_Instance` from `Assets/Prefabs/Player.prefab` (`b3000000000000010000000000000001`); 3 overrides (`m_Name`, position, `runSpeed`). |
| Player physics/components | `Assets/Prefabs/Player.prefab` | `Rigidbody2D`, `BoxCollider2D`, `PlayerMovement` script. |
| ScriptableObject | `Assets/Data/Level1Data.asset` | `LevelData` (`b2000000000000010000000000000002`), `levelName` = `Forest Start`. |
| AnimatorController | `Assets/Animation/PlayerAnimator.controller` | Single layer state machine, `Speed` float parameter. |
| Binary serialization | `Assets/Art/Tileset.binary.asset` | Does **not** start with `%YAML`; parser reports `unsupported: binary serialization`. |
| Library decoy | `Library/shader_cache_decoy.txt` | Plain text only; no asset indexing under `Library/`. |