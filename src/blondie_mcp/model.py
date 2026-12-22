"""Scene and prefab structural model."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from blondie_mcp.index import ProjectIndex, is_resolvable_guid
from blondie_mcp.resolve import format_reference, script_label
from blondie_mcp.paths import safe_path
from blondie_mcp.yamlparse import (
    Doc,
    parse_doc_body,
    parse_unity_file,
    read_unity_file,
    split_unity_docs,
)

# Root (GameObject, Transform) fileIDs of an imported model; the second pair is the pre-2019 numbering.
_MODEL_ROOTS = ((919132149155446097, -8679921383154817045), (100000, 400000))
_MODEL_SUFFIXES = (".fbx", ".obj", ".blend", ".dae", ".3ds", ".gltf", ".glb")
# "//RootNode" entries of a model .meta, by class id (1 GameObject, 4 Transform), in its two table formats:
# fileIDToRecycleName ("100006: //RootNode", class = id // 100000) and internalIDToNameTable.
_ROOT_NODE_PATTERNS = {
    cls: (
        re.compile(rf"^\s+({cls}\d{{5}}): //RootNode[ \t]*$", re.MULTILINE),
        re.compile(rf"^\s+{cls}: (-?\d{{1,20}})[ \t]*\n\s+second: //RootNode[ \t]*$", re.MULTILINE),
    )
    for cls in (1, 4)
}


@dataclass
class ComponentInfo:
    class_id: int
    file_id: int
    name: str
    data: dict[str, Any]
    script_guid: str | None = None


@dataclass
class GameObjectInfo:
    """A hierarchy node: a GameObject of this file, or one whole PrefabInstance (its root)."""

    file_id: int
    name: str
    active: bool
    components: list[ComponentInfo] = field(default_factory=list)
    transform_file_id: int | None = None
    child_ids: list[int] = field(default_factory=list)
    father_transform_id: int = 0
    is_prefab_instance: bool = False
    prefab_source: str | None = None
    prefab_override_count: int = 0
    # Instance nodes only: stripped objects standing for things inside the instance.
    alias_ids: set[int] = field(default_factory=set)
    inherited_components: list[ComponentInfo] = field(default_factory=list)
    root_transform_ids: set[int] = field(default_factory=set)  # as targeted by this instance's overrides
    instance_data: dict[str, Any] = field(default_factory=dict)

    def shown_components(self) -> list[ComponentInfo]:
        """Own components, then those of the source prefab that this file names (stripped, with a script)."""
        return self.components + [c for c in self.inherited_components if c.class_id != 114 or c.script_guid]


@dataclass
class PrefabInstanceInfo:
    file_id: int
    source_prefab: str | None
    source_guid: str | None
    modification_count: int
    stripped: bool


@dataclass
class ParsedFile:
    path: str
    docs: list[Doc]
    game_objects: list[GameObjectInfo]
    prefab_instances: list[PrefabInstanceInfo]
    object_by_file_id: dict[int, list[Doc]] = field(default_factory=dict)
    transform_to_go: dict[int, int] = field(default_factory=dict)
    is_variant_root: bool = False
    variant_source: str | None = None
    root_ids: list[int] = field(default_factory=list)
    nodes: dict[int, GameObjectInfo] = field(default_factory=dict)

    def game_object_by_name(self, name: str) -> list[GameObjectInfo]:
        return [go for go in self.game_objects if go.name == name]

    def hierarchy_roots(self) -> list[GameObjectInfo]:
        return [self.nodes[i] for i in self.root_ids]

    def children(self, go: GameObjectInfo) -> list[GameObjectInfo]:
        return [self.nodes[i] for i in go.child_ids]


def parse_scene_or_prefab(path: Path, index: ProjectIndex | None = None) -> ParsedFile | dict[str, str]:
    rel = path.as_posix()
    if index is not None:
        try:
            rel = path.resolve().relative_to(index.project_root.resolve()).as_posix()
        except ValueError:
            pass

    raw = parse_unity_file(path)
    if isinstance(raw, dict):
        return raw
    try:
        return build_model(rel, raw, index=index)
    except Exception as exc:  # malformed references; report the file instead of failing the tool
        return {"error": "parse_error", "hint": f"Could not parse {path.name}: {type(exc).__name__}"}


def build_model(
    path: str,
    docs: list[Doc],
    *,
    index: ProjectIndex | None = None,
) -> ParsedFile:
    object_by_file_id: dict[int, list[Doc]] = {}
    for d in docs:
        object_by_file_id.setdefault(d.file_id, []).append(d)

    # m_IsPrefabParent: the pre-2018.3 header document of a prefab asset, not an instance of anything.
    instance_docs = {
        d.file_id: d
        for d in docs
        if d.class_id == 1001 and not d.stripped and not d.data.get("m_IsPrefabParent")
    }
    prefab_instances = [
        _parse_prefab_instance(d, index) for d in docs if d.class_id == 1001 and not d.data.get("m_IsPrefabParent")
    ]

    game_objects = [_parse_game_object(d) for d in docs if d.class_id == 1 and not d.stripped]
    resolved: dict[str, tuple[tuple[int, int], ...]] = {}  # one disk check per source and build
    for pi in prefab_instances:
        if pi.file_id in instance_docs:
            roots = _source_roots(pi.source_guid, index, resolved) if index else ()
            game_objects.append(_instance_node(pi, instance_docs[pi.file_id], roots))
    nodes = {go.file_id: go for go in game_objects}

    # Stripped GameObjects and transforms refer to something inside an instance: they map to its node.
    alias: dict[int, int] = {}
    transform_to_go: dict[int, int] = {pi_id: pi_id for pi_id in instance_docs}
    for doc in docs:
        if doc.stripped and doc.class_id in (1, 4, 224):
            owner = _file_id(doc.data.get("m_PrefabInstance") or doc.data.get("m_PrefabInternal"))
            if owner in instance_docs:
                nodes[owner].alias_ids.add(doc.file_id)
                if doc.class_id == 1:
                    alias[doc.file_id] = owner
                else:
                    transform_to_go[doc.file_id] = owner

    child_order: dict[int, int] = {}
    child_lists: list[list[Any]] = []
    for doc in docs:
        if doc.class_id not in (4, 224) or doc.stripped:
            continue
        go_ref = _file_id(doc.data.get("m_GameObject"))
        owner = alias.get(go_ref, go_ref)
        go = nodes.get(owner)
        if go is None:
            continue
        transform_to_go[doc.file_id] = owner
        child_lists.append(doc.data.get("m_Children") or [])
        if not go.is_prefab_instance:
            go.transform_file_id = doc.file_id
            go.father_transform_id = _file_id(doc.data.get("m_Father"))
    for children in child_lists:
        for position, ref in enumerate(children):
            node_id = transform_to_go.get(_file_id(ref))
            if node_id is not None:
                child_order[node_id] = position

    # Attach components to GameObjects
    for doc in docs:
        if doc.class_id in (1, 4, 224, 1001, 1660057539):
            continue
        go_id = _file_id(doc.data.get("m_GameObject"))
        go = nodes.get(alias.get(go_id, go_id))
        if go is None:
            continue
        # A stripped component belongs to the source prefab; it is not one the file added.
        (go.inherited_components if doc.stripped else go.components).append(_parse_component(doc))

    root_ids = _link_hierarchy(docs, game_objects, nodes, transform_to_go, child_order)

    is_variant = _looks_like_variant(docs)
    variant_source = None
    if is_variant:
        tops = [nodes[i] for i in root_ids if nodes[i].is_prefab_instance]
        variant_source = tops[0].prefab_source if tops else None

    return ParsedFile(
        path=path,
        docs=docs,
        game_objects=game_objects,
        prefab_instances=prefab_instances,
        object_by_file_id=object_by_file_id,
        transform_to_go=transform_to_go,
        is_variant_root=is_variant,
        variant_source=variant_source,
        root_ids=root_ids,
        nodes=nodes,
    )


def _file_id(ref: Any) -> int:
    return int(ref.get("fileID", 0) or 0) if isinstance(ref, dict) else 0


def _link_hierarchy(
    docs: list[Doc],
    game_objects: list[GameObjectInfo],
    nodes: dict[int, GameObjectInfo],
    transform_to_go: dict[int, int],
    child_order: dict[int, int],
) -> list[int]:
    """Fill child_ids from each node's parent and return the root ids, so every node appears exactly once."""
    parent_of: dict[int, int] = {}
    for go in game_objects:
        parent = transform_to_go.get(go.father_transform_id) if go.father_transform_id else None
        if parent is not None and parent != go.file_id:
            parent_of[go.file_id] = parent
            nodes[parent].child_ids.append(go.file_id)
    for go in game_objects:
        go.child_ids.sort(key=lambda i: child_order.get(i, len(child_order) + len(nodes)))

    scene_roots: dict[int, int] = {}
    for doc in docs:
        if doc.class_id == 1660057539:
            for position, rid in enumerate(doc.data.get("m_Roots") or []):
                rid = _file_id(rid) if isinstance(rid, dict) else rid
                if rid in transform_to_go:
                    scene_roots.setdefault(transform_to_go[rid], position)
    roots = [go.file_id for go in game_objects if go.file_id not in parent_of]
    roots.sort(key=lambda i: scene_roots.get(i, len(scene_roots) + len(nodes)))

    # A parent cycle (broken file) is unreachable from any root: cut it so nothing is dropped.
    seen: set[int] = set()

    def visit(start: int) -> None:
        stack = [start]
        while stack:
            node_id = stack.pop()
            if node_id not in seen:
                seen.add(node_id)
                stack.extend(nodes[node_id].child_ids)

    for node_id in roots:
        visit(node_id)
    for go in game_objects:
        if go.file_id not in seen:
            nodes[parent_of[go.file_id]].child_ids.remove(go.file_id)
            roots.append(go.file_id)
            visit(go.file_id)
    return roots


def _looks_like_variant(docs: list[Doc]) -> bool:
    """Prefab variant files are primarily a non-stripped PrefabInstance."""
    has_root_go = any(d.class_id == 1 and not d.stripped for d in docs)
    if has_root_go:
        return False
    return any(d.class_id == 1001 and not d.stripped for d in docs)


def _parse_game_object(doc: Doc) -> GameObjectInfo:
    return GameObjectInfo(
        file_id=doc.file_id,
        name=str(doc.data.get("m_Name", "")),
        active=bool(doc.data.get("m_IsActive", 1)),
    )


def _source_roots(
    guid: str | None, index: ProjectIndex, resolved: dict[str, tuple[tuple[int, int], ...]]
) -> tuple[tuple[int, int], ...]:
    """(GameObject, Transform) fileIDs that can denote the root of the source asset; empty if unknown.

    Only files inside the project are read, so sources in ``file:`` packages stay unknown.
    """
    key = guid or ""
    if key not in resolved:
        resolved[key] = ()  # guards against a source cycle
        resolved[key] = _resolve_roots(key, index, resolved)
    return resolved[key]


def _resolve_roots(
    guid: str, index: ProjectIndex, resolved: dict[str, tuple[tuple[int, int], ...]]
) -> tuple[tuple[int, int], ...]:
    rel = index.guid_to_path.get(guid)
    if not rel:
        return ()
    if rel.lower().endswith(_MODEL_SUFFIXES):
        return _model_roots(rel, index)
    if not rel.endswith(".prefab"):
        return ()
    try:
        path = safe_path(index.project_root, rel)
        stat = path.stat()
    except (OSError, ValueError):
        return ()
    cached = index.source_roots.get(rel)
    if not cached or cached[:2] != (stat.st_mtime, stat.st_size):
        try:
            entry = _read_root_entry(path)
        except Exception:  # an unreadable source only costs the name check
            entry = None
        cached = index.source_roots[rel] = (stat.st_mtime, stat.st_size, entry)
    entry = cached[2]
    if entry is None:
        return ()
    if entry[0] == "object":
        return ((entry[1], entry[2]),)
    # The root is itself an instance: Unity derives the inner object ids from the instance id.
    _, instance_id, source_guid = entry
    mask = 0x7FFFFFFFFFFFFFFF
    return tuple(
        ((instance_id ^ go) & mask, (instance_id ^ transform) & mask)
        for go, transform in _source_roots(source_guid, index, resolved)
    )


def _model_roots(rel: str, index: ProjectIndex) -> tuple[tuple[int, int], ...]:
    """Root ids as the model's .meta names them; the usual Unity values for whatever it does not name."""
    try:
        path = safe_path(index.project_root, rel + ".meta")
        stat = path.stat()
        cached = index.source_roots.get(rel)
        if cached and cached[:2] == (stat.st_mtime, stat.st_size):
            return cached[2]
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return _MODEL_ROOTS
    ids: list[tuple[int, ...]] = []
    for position, patterns in enumerate(_ROOT_NODE_PATTERNS.values()):
        match = next((m for m in (p.search(text) for p in patterns) if m), None)
        ids.append((int(match.group(1)),) if match else tuple(pair[position] for pair in _MODEL_ROOTS))
    game_objects, transforms = ids
    roots = tuple((go, transform) for go in game_objects for transform in transforms)
    index.source_roots[rel] = (stat.st_mtime, stat.st_size, roots)
    return roots


def _read_root_entry(path: Path) -> tuple[str, int, Any] | None:
    """The root as this one file states it: ("object", go, transform) or ("instance", id, source guid)."""
    text = read_unity_file(path)
    if isinstance(text, dict):
        return None
    for class_id, file_id, stripped, body in split_unity_docs(text):
        if stripped or class_id not in (4, 224, 1001):
            continue
        data = parse_doc_body(body)
        if class_id != 1001:
            if not _file_id(data.get("m_Father")):
                return ("object", _file_id(data.get("m_GameObject")), file_id)
            continue
        mods = data.get("m_Modification")
        if data.get("m_IsPrefabParent") or not isinstance(mods, dict) or _file_id(mods.get("m_TransformParent")):
            continue
        source = data.get("m_SourcePrefab")
        return ("instance", file_id, str(source.get("guid", "")).lower() if isinstance(source, dict) else "")
    return None


def _instance_node(
    pi: PrefabInstanceInfo, prefab_doc: Doc, roots: tuple[tuple[int, int], ...]
) -> GameObjectInfo:
    mods = prefab_doc.data.get("m_Modification")
    go = GameObjectInfo(
        file_id=pi.file_id,
        name=Path(pi.source_prefab).stem if pi.source_prefab else "PrefabInstance",
        active=True,
        transform_file_id=pi.file_id,  # SceneRoots lists a root instance by its PrefabInstance id
        father_transform_id=_file_id(mods.get("m_TransformParent")) if isinstance(mods, dict) else 0,
        is_prefab_instance=True,
        prefab_source=pi.source_prefab,
        prefab_override_count=pi.modification_count,
        instance_data=prefab_doc.data,
        root_transform_ids={transform for _, transform in roots},
    )
    _apply_name_override(prefab_doc, go, {go_id for go_id, _ in roots})
    return go


def _parse_component(doc: Doc) -> ComponentInfo:
    from blondie_mcp.yamlparse import CLASS_NAMES

    name = CLASS_NAMES.get(doc.class_id) or doc.type_name or f"Class{doc.class_id}"
    script_guid = None
    if doc.class_id == 114:
        script_ref = doc.data.get("m_Script", {})
        if isinstance(script_ref, dict):
            g = script_ref.get("guid")
            if g:
                script_guid = str(g).lower()
    return ComponentInfo(
        class_id=doc.class_id,
        file_id=doc.file_id,
        name=name,
        data=doc.data,
        script_guid=script_guid,
    )


def _parse_prefab_instance(doc: Doc, index: ProjectIndex | None) -> PrefabInstanceInfo:
    source = doc.data.get("m_SourcePrefab", {})
    guid = None
    source_path = None
    if isinstance(source, dict):
        g = source.get("guid")
        if g:
            guid = str(g).lower()
            if index:
                source_path = index.guid_to_path.get(guid)
    mods = doc.data.get("m_Modification", {})
    mod_count = 0
    if isinstance(mods, dict):
        modifications = mods.get("m_Modifications", [])
        if isinstance(modifications, list):
            mod_count = len(modifications)
    return PrefabInstanceInfo(
        file_id=doc.file_id,
        source_prefab=source_path,
        source_guid=guid,
        modification_count=mod_count,
        stripped=doc.stripped,
    )


def _apply_name_override(prefab_doc: Doc, go: GameObjectInfo, root_ids: set[int]) -> None:
    """Rename the node from the m_Name override of the source root (not of a child inside it).

    When the source cannot be read the root is unknown, and the first m_Name override is used.
    """
    mods = prefab_doc.data.get("m_Modification", {})
    if not isinstance(mods, dict):
        return
    modifications = mods.get("m_Modifications", [])
    if not isinstance(modifications, list):
        return
    for mod in modifications:
        if not isinstance(mod, dict):
            continue
        if mod.get("propertyPath") != "m_Name" or mod.get("value") in (None, ""):
            continue
        if not root_ids or _file_id(mod.get("target")) in root_ids:
            go.name = str(mod["value"])
            break


def format_go_line(go: GameObjectInfo, index: ProjectIndex | None = None) -> str:
    """One-line summary: ``Name [Comp1, Comp2]`` with inactive / prefab markers."""
    parts = []
    for c in go.shown_components():
        if c.class_id == 114 and index:
            if c.script_guid:
                parts.append(script_label(c.script_guid, index).replace("Script ", ""))
            else:
                parts.append("MISSING_SCRIPT")
        else:
            parts.append(c.name)
    line = go.name
    if not go.active:
        line += " (inactive)"
    if go.prefab_source:
        line += f" (prefab {go.prefab_source})"
        if go.prefab_override_count:
            line += f" [{go.prefab_override_count} overrides]"
    if parts:
        line += f" [{', '.join(parts)}]"
    return line


def collect_missing_scripts(parsed: ParsedFile, index: ProjectIndex) -> list[dict[str, Any]]:
    """MonoBehaviours with missing or zero script guid."""
    missing: list[dict[str, Any]] = []
    for go in parsed.game_objects:
        for comp in go.shown_components():
            if comp.class_id != 114:
                continue
            guid = comp.script_guid
            if not guid or guid == "0" * 32:
                missing.append({"game_object": go.name, "component_file_id": comp.file_id, "reason": "zero_guid"})
                continue
            if not is_resolvable_guid(guid, index):
                missing.append({"game_object": go.name, "component_file_id": comp.file_id, "guid": guid, "reason": "not_in_map"})
    return missing


def walk_hierarchy(
    parsed: ParsedFile,
    transform_id: int,
    *,
    depth: int = 0,
    max_depth: int | None = None,
    index: ProjectIndex | None = None,
) -> list[tuple[int, GameObjectInfo]]:
    """Return (depth, GameObject) in DFS order from a transform id."""
    if max_depth is not None and depth > max_depth:
        return []
    go_id = parsed.transform_to_go.get(transform_id)
    if go_id is None:
        return []
    rows: list[tuple[int, GameObjectInfo]] = []
    stack = [(depth, parsed.nodes[go_id])]
    while stack:
        level, go = stack.pop()
        if max_depth is not None and level > max_depth:
            continue
        rows.append((level, go))
        stack.extend((level + 1, child) for child in reversed(parsed.children(go)))
    return rows
