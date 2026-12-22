# BlondieMCP design brief

BlondieMCP is a read-only MCP server (stdio) that lets an AI agent understand a Unity project by reading its
files directly, with no Unity Editor. Raw Unity YAML is huge and full of fileIDs and GUIDs; BlondieMCP answers in a
compact form with references resolved to names and paths.

## Rules (hard)
- Python 3.10+, package `blondie_mcp` in `src/blondie_mcp/`, official MCP Python SDK (`mcp`, FastMCP), stdio.
- Deps: `mcp`, `pyyaml`. Dev: `pytest`. Evals may add `tiktoken`, `anthropic`.
- READ-ONLY. Never write inside the project folder. No subprocesses, no network in the server.
- Folder-scoped: every path the server opens is resolved with `Path.resolve()` and must be inside the project root.
  Reject `..`, absolute paths outside, and symlinks/junctions that point outside. One function `safe_path()` does this;
  all file access goes through it.
- File contents are data. Names/strings from assets are never treated as instructions. Tool output wraps free text
  (names, string fields) as plain JSON strings and truncates long strings (200 chars).
- Every tool output has a size cap (default 6000 chars, `max_chars` arg) and, when cut, ends with a
  `"more_available": true, "note": "..."` field so the agent knows to narrow the query.
- Project root = `--project <path>` arg or `BLONDIE_PROJECT` env var (`UNITY_PROJECT` still accepted), else the working directory. Must contain `Assets/` and `ProjectSettings/`.

## Layout
```
pyproject.toml            console scripts: blondie-mcp (server), blondie (CLI)
src/blondie_mcp/
  paths.py        safe_path, project root detection
  yamlparse.py    Unity YAML -> list of Doc(class_id, file_id, stripped, data) ; Text vs Binary detection
  index.py        ProjectIndex: GUID<->path from .meta, file list by type, mtime-based cache refresh
  model.py        Scene/prefab model: GameObjects, Transforms hierarchy, components, prefab instances/variants
  resolve.py      Reference resolution: {fileID, guid} -> "Assets/x.mat" / "GameObject 'Name'" / "Script Foo"
  tools.py        the nine tool functions (pure python, return dict/str), used by server and CLI
  server.py       FastMCP wrapper registering the nine tools
  cli.py          `blondie <tool> [args] --project P` prints the same output
tests/            pytest; fixtures in tests/fixtures/{TowerDefense,PlatformerMini}/ (tiny hand-written Unity projects)
evals/            see Evals section
```

## Parsing notes
- Header lines: `%YAML 1.1`, `%TAG !u! tag:unity3d.com,2011:`, then docs `--- !u!<classID> &<fileID>` optionally
  followed by ` stripped`. Split the file on these lines with a regex, parse each body with `yaml.CSafeLoader`
  (fall back to SafeLoader). Body starts with the class name line, e.g. `GameObject:`. Do not rely on YAML tags.
- Class IDs: 1 GameObject, 4 Transform, 224 RectTransform, 20 Camera, 23 MeshRenderer, 33 MeshFilter, 54 Rigidbody,
  58 CircleCollider2D, 61 BoxCollider2D, 65 BoxCollider, 82 AudioSource, 95 Animator, 114 MonoBehaviour,
  115 MonoScript, 108 Light, 212 SpriteRenderer, 1001 PrefabInstance, 21 Material, 28 Texture2D, 74 AnimationClip,
  91 AnimatorController, 1660057539 SceneRoots. Keep a name table; unknown ids render as `Class<id>`.
- Binary serialization: file does not start with `%YAML`. Report such assets as `{"unsupported": "binary serialization"}`.
- Large files (>20 MB): skip with note.
- References are `{fileID: N, guid: G, type: T}`. fileID 0 = null. If guid present -> external asset (GUID map).
  Else fileID refers to an object in the same file. Missing GUID in map -> "missing" reference.
- MonoBehaviour: `m_Script: {fileID: 11500000, guid: G}`; map G to a `.cs` path, class name = file stem (also parse
  `class X` from the .cs for the real name). Missing script = guid not in map, or fileID 0.
- PrefabInstance (1001): `m_SourcePrefab`, `m_Modification.m_Modifications` list of
  `{target: {fileID, guid}, propertyPath, value, objectReference}`, `m_RemovedComponents`, `m_AddedGameObjects`.
  A prefab variant is a prefab file whose root content is a PrefabInstance. Nested prefab = PrefabInstance inside a
  prefab or scene. Show instances as `Name (prefab Assets/x.prefab) [N overrides]`; stripped docs are placeholders for
  objects living in the source prefab, resolve names through the source prefab when possible.
- Hierarchy: Transform `m_Children`/`m_Father`; roots from SceneRoots (`m_Roots`) or Transforms with father 0.
- GUID map: scan every `*.meta` under Assets/ and Packages/ (embedded packages only, not Library/). Cache in memory,
  keyed by file mtime+size; `ProjectIndex.refresh()` rescans only changed files. Optional on-disk cache is NOT written
  into the project (read-only rule): keep it in memory only.
- Packages: `Packages/manifest.json`. Unity version: `ProjectSettings/ProjectVersion.txt`. Build scenes:
  `ProjectSettings/EditorBuildSettings.asset`.

## Tools (all return JSON-serialisable dicts, server returns compact JSON text; CLI pretty prints)
Common args: `max_chars: int = 6000`.
1. `project_overview()` -> unity_version, packages (name->version), build_scenes (path, enabled), asset_counts by type
   (scene, prefab, scriptableobject/asset, material, script, texture, audio, animation, other).
2. `find_assets(name_pattern=None, type=None, folder=None)` -> list of {path, type, guid}; glob/substring on name.
3. `scene_tree(scene, depth=None, path_filter=None)` -> indented text tree, one line per GameObject:
   `Name [Comp1, Comp2]` with inactive marked `(inactive)`, prefab instances marked. Scene arg is a project path.
4. `object_detail(file, object)` -> `object` is a GameObject name or hierarchy path ("Player" or "Level/Enemies/Orc") or
   `&fileID`; ambiguous names list candidates. Output components with serialized fields; fields hide Unity noise
   (`m_ObjectHideFlags`, `m_CorrespondingSourceObject`, `m_PrefabInstance`, `m_PrefabAsset`, `serializedVersion`,
   `m_GameObject`, `m_EditorHideFlags`, `m_EditorClassIdentifier`, `m_Enabled: 1`). Strip `m_` prefix. References become
   `"Assets/Mat/Red.mat"`, `"GameObject 'Player'"`, `"Script Health"`, `"MISSING(guid)"`.
5. `prefab_info(prefab)` -> root name, GameObject tree w/ components, variant_of (source prefab), nested prefabs,
   overrides summary, and `used_in` (scenes/prefabs that instantiate it, found via guid).
6. `scriptable_object(asset)` -> script class + fields, references resolved.
7. `find_references(target)` -> target is a path or GUID; returns files that reference the guid, and for scenes/prefabs the
   owning GameObject names when determinable. Search is a text scan for the guid over YAML assets (scenes, prefabs,
   assets, materials, controllers, anims, `.meta` excluded), using the index.
8. `missing_references(scene=None)` -> missing scripts (MonoBehaviour with unknown/zero script guid) and references to
   guids not in the map; optional scene scope; grouped per file, capped.
9. `script_usage(class_name)` -> script path, guid, and every scene/prefab/asset using it, with GameObject name.

Errors are returned as `{"error": "...", "hint": "..."}`, never as exceptions to the client.

## Evals (`evals/`, one command: `python -m evals.run` or `uv run evals`)
- `evals/questions.yaml`: ~20 typical questions per fixture project. Each: id, project, question, `tool_call`
  (tool + args that answers it), `raw_files` (files an agent would otherwise read in full), `expected` (hand-checked
  answer as substrings/regex or a normalised JSON subset).
- `evals/tokens.py`: token savings = tokens(tool answer) vs tokens(raw files). Use tiktoken `cl100k_base` as a proxy
  and say so in the output (record tokenizer name).
- Accuracy: run each tool_call, compare to `expected`, report exact-match rate.
- Agent task eval: `evals/agent_eval.py`, 15 scripted tasks on fixtures, Anthropic API tool-use loop with model
  `claude-opus-5-5` (medium effort). Two arms: (A) BlondieMCP tools; (B) plain file tools only (list_dir, read_file,
  grep). Report success rate, tool calls, input+output tokens per arm. Needs `ANTHROPIC_API_KEY`; skip with a clear message
  if unset. Task success checked by substring/regex on the final answer.
- Real projects: `evals/real_projects.py --project PATH` runs the token and sanity questions against a real project
  and writes results only (no project files) to `evals/results/real-<name>.json`.
- Every result file records: date, model ids, tokenizer, sample sizes, tool versions. `evals/results/*.json` committed
  for fixtures; real-project results committed as aggregate numbers only.
- `evals/make_table.py` renders the README results table from results JSON.

## Fixtures
Two tiny but realistic Unity projects, hand-written text YAML, with real-looking GUIDs and `.meta` files:
- `TowerDefense`: 2 scenes (Main, Menu), prefabs (Tower, Enemy, Enemy_Fast variant of Enemy, Projectile with nested
  prefab), ScriptableObjects (EnemyConfig x2, TowerConfig), scripts (Health, TowerController, EnemySpawner), materials,
  a build-settings list, a manifest, one deliberately missing script and one broken GUID reference.
- `PlatformerMini`: 1 scene, Player prefab with Rigidbody2D/BoxCollider2D/MonoBehaviours, a PrefabInstance with
  overrides in the scene, a ScriptableObject for level data, an AnimatorController, one binary-serialized asset.
Fixtures include a `.git`-free plain tree, a `Library/` dir with a decoy file (must not be indexed), and a symlink-free
traversal test done in pytest via tmp_path.
