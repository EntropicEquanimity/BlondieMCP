"""Scene and prefab structural model."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from blondie_mcp.index import ProjectIndex, is_resolvable_guid
from blondie_mcp.resolve import format_reference, script_label
from blondie_mcp.yamlparse import Doc, parse_unity_file, parse_unity_yaml


@dataclass
class ComponentInfo:
    class_id: int
    file_id: int
    name: str
    data: dict[str, Any]
    script_guid: str | None = None


@dataclass
class GameObjectInfo:
    file_id: int
    name: str
    active: bool
    components: list[ComponentInfo] = field(default_factory=list)
    transform_file_id: int | None = None
    children_transform_ids: list[int] = field(default_factory=list)
    father_transform_id: int = 0
    is_prefab_instance: bool = False
    prefab_source: str | None = None
    prefab_override_count: int = 0
    stripped: bool = False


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

    def game_object_by_name(self, name: str) -> list[GameObjectInfo]:
        return [go for go in self.game_objects if go.name == name]

    def hierarchy_roots(self) -> list[GameObjectInfo]:
        roots: list[GameObjectInfo] = []
        scene_roots: list[int] = []
        for doc in self.docs:
            if doc.class_id == 1660057539:
                scene_roots = list(doc.data.get("m_Roots", []))
        root_transforms = {rid for rid in scene_roots if isinstance(rid, int)}
        for go in self.game_objects:
            if go.stripped and not go.is_prefab_instance:
                continue
            if root_transforms:
                if go.transform_file_id in root_transforms:
                    roots.append(go)
            elif go.father_transform_id == 0:
                roots.append(go)
        return roots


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
    docs = raw
    return build_model(rel, docs, index=index)


def build_model(
    path: str,
    docs: list[Doc],
    *,
    index: ProjectIndex | None = None,
) -> ParsedFile:
    object_by_file_id: dict[int, list[Doc]] = {}
    for d in docs:
        object_by_file_id.setdefault(d.file_id, []).append(d)

    transform_to_go: dict[int, int] = {}
    for doc in docs:
        if doc.class_id in (4, 224):
            go_ref = doc.data.get("m_GameObject", {})
            if isinstance(go_ref, dict):
                gid = int(go_ref.get("fileID", 0))
                if gid:
                    transform_to_go[doc.file_id] = gid
    _link_stripped_transforms(docs, transform_to_go)

    game_objects: list[GameObjectInfo] = []
    prefab_instances: list[PrefabInstanceInfo] = []

    for doc in docs:
        if doc.class_id == 1:
            game_objects.append(_parse_game_object(doc, docs, transform_to_go))
        elif doc.class_id == 1001:
            prefab_instances.append(_parse_prefab_instance(doc, index))

    # Attach components to GameObjects
    go_by_id = {go.file_id: go for go in game_objects}
    for doc in docs:
        if doc.class_id == 1:
            continue
        if doc.class_id in (4, 224):
            continue
        if doc.class_id == 1001:
            continue
        if doc.class_id == 1660057539:
            continue
        go_id = _component_owner(doc)
        if go_id is None:
            continue
        go = go_by_id.get(go_id)
        if go is None:
            continue
        comp = _parse_component(doc)
        go.components.append(comp)

    # Hierarchy from transforms
    for doc in docs:
        if doc.class_id not in (4, 224):
            continue
        go_id = transform_to_go.get(doc.file_id)
        if go_id is None:
            continue
        go = go_by_id.get(go_id)
        if go is None:
            continue
        children = doc.data.get("m_Children", [])
        father = doc.data.get("m_Father", {})
        go.children_transform_ids = [
            int(c.get("fileID", 0))
            for c in children
            if isinstance(c, dict)
        ]
        if isinstance(father, dict):
            go.father_transform_id = int(father.get("fileID", 0) or 0)

    is_variant = bool(prefab_instances) and not any(
        d.class_id == 1 and not d.stripped for d in docs
    ) and len(game_objects) == sum(1 for g in game_objects if g.stripped)

    variant_source = None
    if prefab_instances and (is_variant or _looks_like_variant(docs)):
        variant_source = prefab_instances[0].source_prefab
        for pi in prefab_instances:
            if not pi.stripped:
                variant_source = pi.source_prefab
                break

    # Mark prefab instance roots on GameObjects
    for pi in prefab_instances:
        _link_prefab_instance(pi, docs, go_by_id, transform_to_go, game_objects)

    return ParsedFile(
        path=path,
        docs=docs,
        game_objects=game_objects,
        prefab_instances=prefab_instances,
        object_by_file_id=object_by_file_id,
        transform_to_go=transform_to_go,
        is_variant_root=_looks_like_variant(docs),
        variant_source=variant_source,
    )


def _link_stripped_transforms(docs: list[Doc], transform_to_go: dict[int, int]) -> None:
    """Map stripped transforms to stripped GameObjects via shared PrefabInstance."""
    go_by_pi: dict[int, int] = {}
    for doc in docs:
        if doc.class_id != 1 or not doc.stripped:
            continue
        inst = doc.data.get("m_PrefabInstance", {})
        if isinstance(inst, dict):
            pi_fid = int(inst.get("fileID", 0))
            if pi_fid:
                go_by_pi[pi_fid] = doc.file_id
    for doc in docs:
        if doc.class_id not in (4, 224) or not doc.stripped:
            continue
        if doc.file_id in transform_to_go:
            continue
        inst = doc.data.get("m_PrefabInstance", {})
        if isinstance(inst, dict):
            pi_fid = int(inst.get("fileID", 0))
            go_id = go_by_pi.get(pi_fid)
            if go_id:
                transform_to_go[doc.file_id] = go_id


def _looks_like_variant(docs: list[Doc]) -> bool:
    """Prefab variant files are primarily a non-stripped PrefabInstance."""
    has_root_go = any(d.class_id == 1 and not d.stripped for d in docs)
    if has_root_go:
        return False
    return any(d.class_id == 1001 and not d.stripped for d in docs)


def _parse_game_object(
    doc: Doc,
    docs: list[Doc],
    transform_to_go: dict[int, int],
) -> GameObjectInfo:
    name = str(doc.data.get("m_Name", ""))
    active = bool(doc.data.get("m_IsActive", 1))
    transform_fid = None
    for tid, gid in transform_to_go.items():
        if gid == doc.file_id:
            transform_fid = tid
            break
    return GameObjectInfo(
        file_id=doc.file_id,
        name=name,
        active=active,
        transform_file_id=transform_fid,
        stripped=doc.stripped,
    )


def _parse_component(doc: Doc) -> ComponentInfo:
    from blondie_mcp.yamlparse import CLASS_NAMES

    name = CLASS_NAMES.get(doc.class_id, f"Class{doc.class_id}")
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


def _component_owner(doc: Doc) -> int | None:
    go_ref = doc.data.get("m_GameObject")
    if isinstance(go_ref, dict):
        fid = int(go_ref.get("fileID", 0))
        return fid if fid else None
    return None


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


def _link_prefab_instance(
    pi: PrefabInstanceInfo,
    docs: list[Doc],
    go_by_id: dict[int, GameObjectInfo],
    transform_to_go: dict[int, int],
    game_objects: list[GameObjectInfo],
) -> None:
    prefab_doc = next(
        (d for d in docs if d.file_id == pi.file_id and d.class_id == 1001), None
    )
    if prefab_doc is None:
        return
    root_go_id: int | None = None
    for doc in docs:
        if doc.class_id == 1:
            inst_ref = doc.data.get("m_PrefabInstance", {})
            if isinstance(inst_ref, dict) and int(inst_ref.get("fileID", 0)) == pi.file_id:
                root_go_id = doc.file_id
                break
    if root_go_id is None:
        for doc in docs:
            if doc.class_id not in (4, 224):
                continue
            inst_ref = doc.data.get("m_PrefabInstance", {})
            if isinstance(inst_ref, dict) and int(inst_ref.get("fileID", 0)) == pi.file_id:
                root_go_id = transform_to_go.get(doc.file_id)
                break
    go = go_by_id.get(root_go_id) if root_go_id else None
    if go is None:
        if prefab_doc.stripped:
            return
        go = _placeholder_for_instance(pi, prefab_doc, docs, transform_to_go)
        go_by_id[go.file_id] = go
        game_objects.append(go)
    go.is_prefab_instance = True
    go.prefab_source = pi.source_prefab
    go.prefab_override_count = pi.modification_count
    _apply_name_override(prefab_doc, go)


def _placeholder_for_instance(
    pi: PrefabInstanceInfo,
    prefab_doc: Doc,
    docs: list[Doc],
    transform_to_go: dict[int, int],
) -> GameObjectInfo:
    """Stand-in for a prefab instance that has no stripped GameObject in this file.

    Unity writes stripped objects only when something refers to them, so an untouched
    instance exists as a PrefabInstance document alone.
    """
    mods = prefab_doc.data.get("m_Modification", {})
    parent = mods.get("m_TransformParent", {}) if isinstance(mods, dict) else {}
    # SceneRoots lists a root instance by its PrefabInstance id; a child is listed by its stripped transform.
    transform_fid = pi.file_id
    for doc in docs:
        if doc.class_id in (4, 224) and doc.stripped:
            ref = doc.data.get("m_PrefabInstance", {})
            if isinstance(ref, dict) and int(ref.get("fileID", 0)) == pi.file_id:
                transform_fid = doc.file_id
                break
    transform_to_go[transform_fid] = pi.file_id
    go = GameObjectInfo(
        file_id=pi.file_id,
        name=Path(pi.source_prefab).stem if pi.source_prefab else "PrefabInstance",
        active=True,
        transform_file_id=transform_fid,
        stripped=False,
    )
    if isinstance(parent, dict):
        go.father_transform_id = int(parent.get("fileID", 0) or 0)
    return go


def _apply_name_override(prefab_doc: Doc, go: GameObjectInfo) -> None:
    mods = prefab_doc.data.get("m_Modification", {})
    if not isinstance(mods, dict):
        return
    modifications = mods.get("m_Modifications", [])
    if not isinstance(modifications, list):
        return
    for mod in modifications:
        if not isinstance(mod, dict):
            continue
        if mod.get("propertyPath") == "m_Name" and mod.get("value") is not None:
            go.name = str(mod["value"])
            break


def format_go_line(go: GameObjectInfo, index: ProjectIndex | None = None) -> str:
    """One-line summary: ``Name [Comp1, Comp2]`` with inactive / prefab markers."""
    parts = []
    for c in go.components:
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
        for comp in go.components:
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
    go = next((g for g in parsed.game_objects if g.file_id == go_id), None)
    if go is None:
        return []
    rows: list[tuple[int, GameObjectInfo]] = [(depth, go)]
    for child_tid in go.children_transform_ids:
        rows.extend(
            walk_hierarchy(
                parsed,
                child_tid,
                depth=depth + 1,
                max_depth=max_depth,
                index=index,
            )
        )
    return rows