"""Nine read-only Unity project tools (pure functions over ProjectIndex)."""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from blondie_mcp.index import AssetType, ProjectIndex, is_resolvable_guid
from blondie_mcp.model import (
    ParsedFile,
    collect_missing_scripts,
    format_go_line,
    parse_scene_or_prefab,
)
from blondie_mcp.paths import safe_path, safe_paths
from blondie_mcp.resolve import resolve_field_values, script_label
from blondie_mcp.yamlparse import parse_unity_file

DEFAULT_MAX_CHARS = 6000
STRING_LIMIT = 200
SKIPPED_SAMPLES = 5
OTHER_SCRIPTS = 10

# The reference form only: an AudioMixer's exposed parameters have a plain "guid:" key that names no asset.
_GUID_IN_TEXT = re.compile(r"\bfileID:\s*-?\d+,\s*guid:\s*([0-9a-f]{32})\b", re.IGNORECASE)

_HIDE_KEYS = {
    "m_ObjectHideFlags",
    "m_CorrespondingSourceObject",
    "m_PrefabInstance",
    "m_PrefabAsset",
    "serializedVersion",
    "m_GameObject",
    "m_EditorHideFlags",
    "m_EditorClassIdentifier",
    "m_Name",
    "m_Script",
}

_SCAN_SUFFIXES = (
    ".unity",
    ".prefab",
    ".asset",
    ".mat",
    ".controller",
    ".anim",
    ".overrideController",
    ".playable",
    ".terrainlayer",
    ".spriteatlas",
    ".spriteatlasv2",
    ".mixer",
    ".fontsettings",
    ".preset",
    ".shadergraph",
    ".shadersubgraph",
)
# Shader Graph files are JSON, often with references as escaped JSON inside a string.
_JSON_SUFFIXES = (".shadergraph", ".shadersubgraph")
_GUID_IN_JSON = re.compile(r'\bguid\\*"\s*:\s*\\*"([0-9a-f]{32})', re.IGNORECASE)
_ZERO_SCRIPT = re.compile(r"^  m_Script: \{fileID: 0\}", re.MULTILINE)
AMBIGUOUS_CANDIDATES = 20

_SUFFIXES_LOWER = tuple(s.lower() for s in _SCAN_SUFFIXES)
_TRUNCATED = {"more_available": True, "note": "Output truncated; narrow the query or increase max_chars."}

# Stated in find_references output so an empty result is not read as "unused".
_SCANNED_NOTE = " ".join(_SCAN_SUFFIXES) + " ProjectSettings/*.asset .meta"
_MISSING_SCANNED_NOTE = " ".join(_SCAN_SUFFIXES) + " .meta"
_MISSING_GUID = re.compile(r"MISSING\([0-9a-f]{32}\)")


def project_overview(index: ProjectIndex, max_chars: int = DEFAULT_MAX_CHARS) -> dict[str, Any]:
    index.refresh()
    counts = {k: len(v) for k, v in index.assets_by_type.items()}
    out: dict[str, Any] = {
        "unity_version": index.unity_version(),
        "packages": index.read_manifest(),
        "build_scenes": _build_scenes(index),
        "asset_counts": counts,
    }
    warning = index.links_warning()
    if warning:
        out = {"warning": warning, **out}
    return _cap_dict(out, max_chars)


def find_assets(
    index: ProjectIndex,
    *,
    name_pattern: str | None = None,
    type: str | None = None,
    folder: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    asset_type: AssetType | None = None
    if type is not None:
        normalized = type.lower().replace("scriptableobject/asset", "scriptableobject")
        if normalized not in index.assets_by_type:
            return _err("unknown_asset_type", f"Unknown type {_trunc(type)!r}. Use scene, prefab, script, etc.")
        asset_type = normalized  # type: ignore[assignment]

    folder_norm = _normalize_folder(folder) if folder else None
    results: list[dict[str, str]] = []
    for path, guid in index.project_path_to_guid_items():
        if asset_type and _classify_path(path) != asset_type:
            continue
        if folder_norm and not f"{path.lower()}/".startswith(folder_norm + "/"):
            continue
        base = Path(path).name
        if name_pattern:
            np = name_pattern.lower()
            bl = base.lower()
            if "*" in name_pattern or "?" in name_pattern:
                if not fnmatch.fnmatch(bl, np) and np not in bl:
                    continue
            elif np not in bl:
                continue
        results.append({"path": path, "type": _classify_path(path), "guid": guid})
    return _cap_dict({"assets": results}, max_chars)


def scene_tree(
    index: ProjectIndex,
    scene: str,
    *,
    depth: int | None = None,
    path_filter: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str | dict[str, Any]:
    index.refresh()
    try:
        path = safe_path(index.project_root, scene)
    except (PermissionError, ValueError) as exc:
        return _err("invalid_path", str(exc))
    if not path.suffix == ".unity":
        return _err("not_a_scene", "Path must be a .unity scene under the project.")
    if not path.is_file():
        return _not_found(scene)
    parsed = _load_parsed(path, index)
    if isinstance(parsed, dict):
        return parsed
    lines: list[str] = []
    filter_lower = path_filter.lower() if path_filter else None
    if depth is not None:
        depth = max(0, depth)
    roots = parsed.hierarchy_roots()
    for root in roots:
        _render_subtree(parsed, root, 0, depth, [], filter_lower, index, lines)
    if lines:
        text = "\n".join(lines)
    elif roots:
        text = f"(no GameObject path matches path_filter {_trunc(path_filter or '')!r})"
    else:
        text = "(empty scene)"
    out = _cap_text(text, max_chars)
    shown = out if isinstance(out, str) else out["tree"]
    warning = index.missing_warning() if _MISSING_GUID.search(shown) else None
    return _cap_text(text, max_chars, warning) if warning else out


def object_detail(
    index: ProjectIndex,
    file: str,
    object: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    try:
        path = safe_path(index.project_root, file)
    except (PermissionError, ValueError) as exc:
        return _err("invalid_path", str(exc))
    if not path.is_file():
        return _not_found(file)
    parsed = _load_parsed(path, index)
    if isinstance(parsed, dict):
        return parsed
    go, err = _resolve_object(parsed, object)
    if err:
        return _cap_dict(err, max_chars)
    comps_out = []
    for comp in go.shown_components():
        inherited = comp in go.inherited_components
        fields = {} if inherited else _component_fields(comp.data, index=index, parsed=parsed)
        entry: dict[str, Any] = {"type": _component_type_label(comp, index)}
        if inherited:
            entry["from_source_prefab"] = True
        if fields:
            entry["fields"] = fields
        comps_out.append(entry)
    out: dict[str, Any] = {
        "file": parsed.path,
        "game_object": _trunc(go.name),
        "active": go.active,
    }
    if go.prefab_source:
        out["prefab"] = go.prefab_source
        if go.prefab_override_count:
            out["prefab_overrides"] = go.prefab_override_count
    if go.is_prefab_instance:
        overrides = _instance_transform(go)
        if overrides:
            out["transform_overrides"] = _sanitize_tree(overrides)
    else:
        transform = _transform_fields(parsed, go.transform_file_id)
        if transform:
            out["transform"] = _sanitize_tree(transform)
    out["components"] = comps_out
    return _cap_dict(_with_warning(index, out), max_chars, nested="components")


def prefab_info(
    index: ProjectIndex,
    prefab: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    try:
        path = safe_path(index.project_root, prefab)
    except (PermissionError, ValueError) as exc:
        return _err("invalid_path", str(exc))
    if path.suffix != ".prefab":
        return _err("not_a_prefab", "Path must be a .prefab under the project.")
    if not path.is_file():
        return _not_found(prefab)
    rel = _rel(index, path)
    guid = index.path_to_guid.get(rel)
    parsed = _load_parsed(path, index)
    if isinstance(parsed, dict):
        return parsed
    roots = parsed.hierarchy_roots()
    root_name = roots[0].name if roots else "(unknown)"
    nested = [
        {
            "source": pi.source_prefab,
            "modifications": pi.modification_count,
        }
        for pi in parsed.prefab_instances
        if pi.source_prefab
    ]
    overrides = sum(pi.modification_count for pi in parsed.prefab_instances)
    tree_lines: list[str] = []
    for root in roots:
        _render_subtree(parsed, root, 0, None, [], None, index, tree_lines)
    used_in, skipped = _collect_references(index, guid, rel) if guid else ([], [])
    used_in = [{k: hit[k] for k in ("file", "game_objects") if k in hit} for hit in used_in]
    out: dict[str, Any] = {
        "prefab": rel,
        "root_name": _trunc(root_name),
        "tree": tree_lines,
        "nested_prefabs": nested,
        "overrides_total": overrides,
        "used_in_total": len(used_in),
        "used_in": used_in,
    }
    if parsed.variant_source:
        out["variant_of"] = parsed.variant_source
    _add_skipped(out, skipped)
    out = _with_warning(index, out)
    # The tree is trimmed before used_in, so first keep a long used_in from crowding out the whole tree.
    if _json_size(out) > max_chars:
        while len(out["used_in"]) > 1 and _json_size(out["used_in"]) > max_chars // 2:
            out["used_in"] = out["used_in"][: len(out["used_in"]) * 3 // 4]
    if len(out["used_in"]) < len(used_in):
        out.update(_TRUNCATED)  # before capping, so the note counts towards the cap
    return _cap_dict(out, max_chars, trim_order=("tree", "nested_prefabs", "used_in"))


def scriptable_object(
    index: ProjectIndex,
    asset: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    try:
        path = safe_path(index.project_root, asset)
    except (PermissionError, ValueError) as exc:
        return _err("invalid_path", str(exc))
    if path.suffix.lower() in (".unity", ".prefab"):
        return _err("not_scriptable", "This is a scene or prefab; use scene_tree, prefab_info or object_detail.")
    if not path.is_file():
        return _not_found(asset)
    parsed_file = parse_unity_file(path)
    if isinstance(parsed_file, dict):
        return parsed_file
    docs = parsed_file
    # &11400000 is the asset's main object; other MonoBehaviour documents are sub-assets.
    behaviours = [d for d in docs if d.class_id == 114]
    mb = next((d for d in behaviours if d.file_id == 11400000), behaviours[0] if behaviours else None)
    if mb is None:
        return _err("not_scriptable", "No MonoBehaviour document found in asset.")
    script_ref = mb.data.get("m_Script", {})
    guid = None
    if isinstance(script_ref, dict) and script_ref.get("guid"):
        guid = str(script_ref["guid"]).lower()
    script = script_label(guid, index) if guid else "Script MISSING"
    hide = _HIDE_KEYS | {"m_Enabled"}
    fields = resolve_field_values(mb.data, index=index, parsed=None, hide_keys=hide)
    fields = _strip_m_prefix(_sanitize_tree(fields))
    if "Enabled" in fields and fields["Enabled"] == 1:
        del fields["Enabled"]
    name = mb.data.get("m_Name", Path(asset).stem)
    out = {
        "asset": _rel(index, path),
        "name": _trunc(str(name)),
        "script": script,
        "fields": fields,
    }
    return _cap_dict(_with_warning(index, out), max_chars, nested="fields")


def find_references(
    index: ProjectIndex,
    target: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    guid, path_hint, err = _resolve_target(index, target)
    if err:
        return err
    hits, skipped = _collect_references(index, guid, path_hint)
    out: dict[str, Any] = {"target": _trunc(target), "guid": guid, "scanned": _SCANNED_NOTE, "references": hits}
    outside = [name for name, root in index.local_packages() if index.project_root not in root.parents]
    if outside:
        out["not_scanned"] = _trunc(f"asset files (only .meta) of local packages outside the project: {', '.join(outside)}")
    _add_skipped(out, skipped)
    return _cap_dict(out, max_chars)


def _collect_references(
    index: ProjectIndex, guid: str, path_hint: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Every file referencing the guid, and the files that could not be searched. Uncapped."""
    hits: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    check = safe_paths(index.project_root)
    for rel, on_disk in _scan_files(index) + [(p, p) for p in _project_settings_paths(index)]:
        if path_hint and rel == path_hint:
            continue
        read = _read_for_scan(check, rel, on_disk, skipped)
        if read is None or guid not in read[1].lower():
            continue
        entry: dict[str, Any] = {"file": rel}
        if rel.endswith((".unity", ".prefab")):
            parsed = _load_parsed(read[0], index)
            if isinstance(parsed, ParsedFile):
                names = _game_objects_referencing_guid(parsed, guid)
                if names:
                    entry["game_objects"] = names
            else:
                skipped.append(_skip_entry(rel, parsed))
        hits.append(entry)
    hits.extend(
        {"file": rel + ".meta"}
        for rel, _, refs in sorted(index.meta_references())
        if guid in refs and rel != path_hint
    )
    return hits, skipped


def missing_references(
    index: ProjectIndex,
    *,
    scene: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    files: list[tuple[str, str]]
    if scene:
        try:
            path = safe_path(index.project_root, scene)
        except (PermissionError, ValueError) as exc:
            return _err("invalid_path", str(exc))
        if not path.is_file():
            return _not_found(scene)
        files = [(_rel(index, path), _rel(index, path))]
    else:
        files = _scan_files(index)

    grouped: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    check = safe_paths(index.project_root)
    for rel, on_disk in sorted(files):
        read = _read_for_scan(check, rel, on_disk, skipped)
        if read is None:
            continue
        full, text = read
        is_json = rel.lower().endswith(_JSON_SUFFIXES)
        issues: dict[str, Any] = {"file": rel, "missing_scripts": [], "missing_guids": []}
        if rel.endswith((".unity", ".prefab")):
            parsed = _load_parsed(full, index)
            if isinstance(parsed, ParsedFile):
                for m in collect_missing_scripts(parsed, index):
                    issues["missing_scripts"].append(
                        {k: v for k, v in m.items() if k != "component_file_id"}
                    )
            else:
                skipped.append(_skip_entry(rel, parsed))
        if not is_json and not text.startswith("%YAML"):
            continue
        if rel.endswith((".asset", ".playable")):
            zero = len(_ZERO_SCRIPT.findall(text))
            if zero:
                issues["missing_scripts"].append({"reason": "zero_guid", "count": zero})
        pattern = _GUID_IN_JSON if is_json else _GUID_IN_TEXT
        issues["missing_guids"] = _unresolved((m.group(1).lower() for m in pattern.finditer(text)), index)
        if issues["missing_scripts"] or issues["missing_guids"]:
            grouped.append(issues)
    if not scene:
        for rel, source, refs in sorted(index.meta_references()):
            missing = _unresolved(refs, index) if source == "project" else []
            if missing:
                grouped.append({"file": rel + ".meta", "missing_scripts": [], "missing_guids": missing})
    out: dict[str, Any] = {}
    warning = index.missing_warning()
    if warning:
        out["warning"] = warning
    out["scanned"] = files[0][0] if scene else _MISSING_SCANNED_NOTE
    out["files"] = grouped
    _add_skipped(out, skipped)
    return _cap_dict(out, max_chars)


def script_usage(
    index: ProjectIndex,
    class_name: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    scripts = _find_script_by_class(index, class_name)
    if not scripts:
        return _err("script_not_found", f"No script class matching {_trunc(class_name)!r} in the project.")
    script_path, guid = scripts[0]
    others = [path for path, _ in scripts[1:]]
    usages: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    check = safe_paths(index.project_root)
    for rel, on_disk in _scan_files(index):
        read = _read_for_scan(check, rel, on_disk, skipped)
        if read is None or guid not in read[1].lower():
            continue
        entry: dict[str, Any] = {"file": rel}
        if rel.endswith((".unity", ".prefab")):
            parsed = _load_parsed(read[0], index)
            if isinstance(parsed, ParsedFile):
                names = _game_objects_with_script(parsed, guid)
                if names:
                    entry["game_objects"] = names
            else:
                skipped.append(_skip_entry(rel, parsed))
        usages.append(entry)
    out = {
        "class_name": class_name,
        "script": script_path,
        "guid": guid,
    }
    if others:
        out["other_scripts"] = others[:OTHER_SCRIPTS]
        out["other_scripts_total"] = len(others)
        out["note"] = "Other scripts share this name; pass one of their paths as class_name to see its usages."
    out["usages"] = usages
    _add_skipped(out, skipped)
    return _cap_dict(out, max_chars, trim_order=("usages", "other_scripts"))


# --- helpers ---


def _err(code: str, hint: str) -> dict[str, str]:
    return {"error": code, "hint": _trunc(hint, 500)}  # hints echo caller input, which can be huge


def _not_found(path: str) -> dict[str, str]:
    return _err("file_not_found", f"File not found: {_trunc(path)}. Use find_assets to get the right path.")


def _with_warning(index: ProjectIndex, out: dict[str, Any]) -> dict[str, Any]:
    """Lead with why MISSING(...) entries may be false, when the output shows any."""
    warning = index.missing_warning() if _MISSING_GUID.search(json.dumps(out)) else None
    return {"warning": warning, **out} if warning else out


def _normalize_folder(folder: str) -> str | None:
    """Lower-case project-relative prefix; a folder not under Assets/ or Packages/ is taken as under Assets/."""
    parts = [p for p in folder.replace("\\", "/").lower().split("/") if p not in ("", ".")]
    if not parts:
        return None
    if parts[0] not in ("assets", "packages"):
        parts.insert(0, "assets")
    return "/".join(parts)


def _is_lfs_pointer(text: str) -> bool:
    return text.startswith("version https://git-lfs.github.com/spec/")


def _read_for_scan(
    check: Callable[[str], Path], rel: str, on_disk: str, skipped: list[dict[str, str]]
) -> tuple[Path, str] | None:
    """(path, text) of a file to search, or None; files that cannot be searched are added to skipped."""
    try:
        full = check(on_disk)
        text = full.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):  # PermissionError (outside the project) is an OSError
        return None
    if _is_lfs_pointer(text):
        skipped.append({"file": rel, "reason": "git_lfs_pointer"})
        return None
    if not text.startswith("%YAML") and "\0" in text:
        skipped.append({"file": rel, "reason": "binary_serialization"})
        return None
    return full, text


def _unresolved(guids: Any, index: ProjectIndex) -> list[str]:
    """The guids that lead nowhere, each once, in the order given."""
    return [g for g in dict.fromkeys(guids) if not is_resolvable_guid(g, index)]


def _skip_entry(rel: str, problem: dict[str, Any]) -> dict[str, str]:
    return {"file": rel, "reason": str(problem.get("error") or problem.get("unsupported"))}


def _add_skipped(out: dict[str, Any], skipped: list[dict[str, str]]) -> None:
    """A few samples and the count: a project without LFS content would otherwise crowd out the results."""
    if skipped:
        out["skipped_total"] = len(skipped)
        out["skipped"] = skipped[:SKIPPED_SAMPLES]


def _project_settings_paths(index: ProjectIndex) -> list[str]:
    folder = index.project_root / "ProjectSettings"
    return sorted(f"ProjectSettings/{p.name}" for p in folder.glob("*.asset") if p.is_file())


def _trunc(s: str, limit: int = STRING_LIMIT) -> str:
    if len(s) <= limit:
        return s
    return s[: limit - 3] + "..."


def _classify_path(path: str) -> str:
    from blondie_mcp.index import _classify

    return _classify(path)


def _rel(index: ProjectIndex, path: Path) -> str:
    return path.resolve().relative_to(index.project_root.resolve()).as_posix()


def _load_parsed(path: Path, index: ProjectIndex) -> ParsedFile | dict[str, Any]:
    try:
        return parse_scene_or_prefab(path, index)
    except OSError as exc:
        return _err("read_error", type(exc).__name__)


def _build_scenes(index: ProjectIndex) -> list[dict[str, Any]]:
    settings = index.project_root / "ProjectSettings" / "EditorBuildSettings.asset"
    if not settings.is_file():
        return []
    parsed = parse_unity_file(settings)
    if isinstance(parsed, dict):
        return []
    scenes: list[dict[str, Any]] = []
    for doc in parsed:
        items = doc.data.get("m_Scenes")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            scenes.append(
                {
                    "path": _sanitize_tree(item.get("path", "")),
                    "enabled": bool(item.get("enabled", 0)),
                }
            )
    return scenes


def _render_subtree(
    parsed: ParsedFile,
    go: Any,
    depth: int,
    max_depth: int | None,
    path_parts: list[str],
    path_filter: str | None,
    index: ProjectIndex,
    lines: list[str],
) -> None:
    # An explicit stack: a deep hierarchy would overflow Python's recursion limit.
    stack = [(go, depth, "/".join(path_parts))]
    while stack:
        node, level, parent_path = stack.pop()
        if max_depth is not None and level > max_depth:
            continue
        path_str = ""
        if path_filter is not None:
            path_str = f"{parent_path}/{node.name}" if parent_path else node.name
        if path_filter is None or path_filter in path_str.lower():
            lines.append("  " * level + format_go_line(node, index))
        stack.extend((child, level + 1, path_str) for child in reversed(parsed.children(node)))


def _resolve_object(parsed: ParsedFile, spec: str) -> tuple[Any, dict[str, str] | None]:
    if spec.startswith("&"):
        try:
            fid = int(spec[1:])
        except ValueError:
            return None, _err("bad_object", "fileID must follow & as an integer.")
        go = next((g for g in parsed.game_objects if g.file_id == fid or fid in g.alias_ids), None)
        if go is None:
            return None, _err("not_found", f"No GameObject with fileID {fid}.")
        return go, None

    matches = parsed.game_object_by_name(spec)
    # A name may itself contain "/", so it is a path only when no object is called that.
    if not matches and "/" in spec:
        parts = spec.split("/")
        roots = parsed.hierarchy_roots()
        current = next((g for g in roots if g.name == parts[0]), None)
        if current is None:
            return None, _err("not_found", f"Root {parts[0]!r} not found.")
        for part in parts[1:]:
            child = _child_by_name(parsed, current, part)
            if child is None:
                return None, _err("not_found", f"Child {part!r} under {spec!r} not found.")
            current = child
        return current, None

    if not matches:
        return None, _err("not_found", f"No GameObject named {spec!r}.")
    if len(matches) > 1:
        parents = {child: node.file_id for node in parsed.nodes.values() for child in node.child_ids}
        candidates = []
        for match in matches[:AMBIGUOUS_CANDIDATES]:
            names, node_id = [], match.file_id
            while node_id is not None:
                names.append(parsed.nodes[node_id].name)
                node_id = parents.get(node_id)
            candidates.append(f"&{match.file_id} {_trunc('/'.join(reversed(names)))}")
        return None, {
            "error": "ambiguous",
            "hint": "Multiple GameObjects with this name; pass one of the &fileID values as object.",
            "candidates_total": len(matches),
            "candidates": candidates,
        }
    return matches[0], None


def _child_by_name(parsed: ParsedFile, parent: Any, name: str) -> Any | None:
    return next((go for go in parsed.children(parent) if go.name == name), None)


_TRANSFORM_KEYS = {
    "m_LocalPosition": "position",
    "m_LocalRotation": "rotation",
    "m_LocalScale": "scale",
    "m_AnchorMin": "anchor_min",
    "m_AnchorMax": "anchor_max",
    "m_AnchoredPosition": "anchored_position",
    "m_SizeDelta": "size_delta",
    "m_Pivot": "pivot",
}


def _transform_fields(parsed: ParsedFile, transform_id: int | None) -> dict[str, Any]:
    for doc in parsed.object_by_file_id.get(transform_id or 0, []):
        if doc.class_id in (4, 224):
            out: dict[str, Any] = {"type": "RectTransform" if doc.class_id == 224 else "Transform"}
            out.update({label: doc.data[key] for key, label in _TRANSFORM_KEYS.items() if key in doc.data})
            return out
    return {}


def _instance_transform(go: Any) -> dict[str, Any]:
    """Root transform values a prefab instance overrides (the rest come from the source prefab)."""
    mods = go.instance_data.get("m_Modification")
    modifications = mods.get("m_Modifications") if isinstance(mods, dict) else None
    out: dict[str, Any] = {}
    for mod in modifications or []:
        if not isinstance(mod, dict) or not isinstance(mod.get("target"), dict):
            continue
        key, _, axis = str(mod.get("propertyPath")).partition(".")
        target_id = mod["target"].get("fileID")
        if key in _TRANSFORM_KEYS and axis and isinstance(target_id, int) and target_id in go.root_transform_ids:
            out.setdefault(_TRANSFORM_KEYS[key], {})[axis] = mod.get("value")
    return out


def _component_type_label(comp: Any, index: ProjectIndex) -> str:
    if comp.class_id == 114 and comp.script_guid:
        return script_label(comp.script_guid, index)
    return comp.name


def _component_fields(data: dict[str, Any], *, index: ProjectIndex, parsed: ParsedFile) -> dict[str, Any]:
    hide = set(_HIDE_KEYS)
    resolved = resolve_field_values(data, index=index, parsed=parsed, hide_keys=hide)
    cleaned = _strip_m_prefix(_sanitize_tree(resolved))
    if cleaned.get("Enabled") == 1:
        cleaned.pop("Enabled", None)
    return cleaned


def _strip_m_prefix(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            key = k[2:] if isinstance(k, str) and k.startswith("m_") else k
            out[key] = _strip_m_prefix(v)
        return out
    if isinstance(obj, list):
        return [_strip_m_prefix(x) for x in obj]
    return obj


def _sanitize_tree(value: Any) -> Any:
    if isinstance(value, str):
        return _trunc(value)
    if isinstance(value, list):
        return [_sanitize_tree(x) for x in value]
    if isinstance(value, dict):
        return {k: _sanitize_tree(v) for k, v in value.items()}
    return value


def _scan_files(index: ProjectIndex) -> list[tuple[str, str]]:
    """(reported path, path on disk) of the asset files to search for references."""
    files = {p: p for paths in index.assets_by_type.values() for p in paths}
    # "file:" packages inside the project are listed as Packages/<name>/ but live elsewhere.
    for name, root in index.local_packages():
        if index.project_root not in root.parents:
            continue  # outside the project: only their .meta files are read
        prefix, folder = f"Packages/{name}/", root.relative_to(index.project_root).as_posix()
        files.update(
            (p, f"{folder}/{p[len(prefix):]}")
            for p in index.path_to_guid
            if p.startswith(prefix) and p not in index.folders
        )
    return sorted(f for f in files.items() if f[0].lower().endswith(_SUFFIXES_LOWER))


def _resolve_target(index: ProjectIndex, target: str) -> tuple[str | None, str | None, dict[str, str] | None]:
    t = target.strip()
    if len(t) == 32 and re.fullmatch(r"[0-9a-f]{32}", t, re.I):
        return t.lower(), None, None
    try:
        path = safe_path(index.project_root, t)
    except (PermissionError, ValueError) as exc:
        return None, None, _err("invalid_path", str(exc))
    rel = _rel(index, path)
    guid = index.path_to_guid.get(rel)
    if not guid:
        return None, None, _err("no_guid", f"No indexed asset at {rel}")
    return guid.lower(), rel, None


def _game_objects_referencing_guid(parsed: ParsedFile, guid: str) -> list[str]:
    """Names of nodes whose own data (components, or the instance's source and overrides) uses the guid."""
    g_lower = guid.lower()
    names = {
        go.name
        for go in parsed.game_objects
        if _structure_contains_guid(go.instance_data, g_lower)
        or any(_structure_contains_guid(c.data, g_lower) for c in go.shown_components())
        or any(_structure_contains_guid(d.data, g_lower) for d in parsed.object_by_file_id.get(go.file_id, []))
    }
    return sorted(names)


def _game_objects_with_script(parsed: ParsedFile, script_guid: str) -> list[str]:
    g = script_guid.lower()
    names = {
        go.name
        for go in parsed.game_objects
        for comp in go.shown_components()
        if comp.class_id == 114 and comp.script_guid == g
    }
    return sorted(names)


def _structure_contains_guid(data: Any, guid: str) -> bool:
    if isinstance(data, dict):
        if data.get("guid") and str(data["guid"]).lower() == guid:
            return True
        return any(_structure_contains_guid(v, guid) for v in data.values())
    if isinstance(data, list):
        return any(_structure_contains_guid(x, guid) for x in data)
    if isinstance(data, str) and guid in data.lower():
        return True
    return False


def _find_script_by_class(index: ProjectIndex, class_name: str) -> list[tuple[str, str]]:
    """(path, guid) of every script matching a class name or a .cs path; project scripts come first."""
    target = class_name.replace("\\", "/").lower()
    by_path = target.endswith(".cs") and "/" in target
    by_file = target.endswith(".cs") and not by_path
    found = [
        (path, guid)
        for path, guid in index.path_to_guid.items()
        if path.endswith(".cs")
        and path not in index.folders
        and (path.lower() if by_path else Path(path).name.lower() if by_file else Path(path).stem.lower()) == target
    ]
    return sorted(found, key=lambda s: (index.guid_source.get(s[1], "project") != "project", s[0]))


def _json_size(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))


def _cap_dict(
    data: dict[str, Any],
    max_chars: int,
    *,
    nested: str | None = None,
    trim_order: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Trim *data* to about *max_chars*.

    ``nested`` names a key whose value is trimmed inside, keeping as many of its entries as possible.
    Otherwise top-level lists lose items from the end, the ``trim_order`` keys first.
    """
    if _json_size(data) <= max_chars:
        return data
    marker = _TRUNCATED
    budget = max(0, max_chars - _json_size(marker))
    trimmed = dict(data)
    if nested and nested in trimmed:
        rest = _json_size({**trimmed, nested: None})
        trimmed[nested] = _shrink(trimmed[nested], budget - rest)
    for key in ("skipped", *(trim_order or tuple(trimmed))):
        value = trimmed.get(key)
        if isinstance(value, list) and value and _json_size(trimmed) > budget:
            # largest prefix that fits (possibly none of it)
            low, high = 0, len(value) - 1
            while low < high:
                mid = (low + high + 1) // 2
                if _json_size({**trimmed, key: value[:mid]}) <= budget:
                    low = mid
                else:
                    high = mid - 1
            trimmed[key] = value[:low]
    if _json_size(trimmed) > budget:
        trimmed = _shrink(trimmed, budget)
    trimmed.update(marker)
    return trimmed


def _shrink(value: Any, budget: int) -> Any:
    """Return *value* cut down to about *budget* JSON chars, trimming the largest parts first."""
    if _json_size(value) <= budget:
        return value
    if isinstance(value, str):
        keep = max(0, min(len(value), budget - 5))
        while keep and (size := _json_size(value[:keep] + "...")) > budget:
            keep = min(keep - 1, keep * budget // size)  # escaping makes JSON longer than the text
        return value[:keep] + "..."
    if not isinstance(value, (list, dict)):
        return value
    items = list(value.items()) if isinstance(value, dict) else [(None, v) for v in value]
    overheads = [1 if k is None else _json_size(str(k)) + 2 for k, _ in items]
    sizes = [_json_size(v) for _, v in items]
    # Water level: entries smaller than it stay whole, larger ones are cut to it.
    room = budget - 2 - sum(overheads)
    level = 0
    for done, size in enumerate(sorted(sizes)):
        share = room // (len(sizes) - done)
        if size > share:
            level = share
            break
        room -= size
    if level >= 40:
        kept = [(k, _shrink(v, level)) for k, v in items]
    else:  # too many entries to share the room: keep a prefix
        kept, used = [], 30  # room for the "N more" note
        for (k, v), overhead, size in zip(items, overheads, sizes):
            if size > budget // 4:  # one large entry must not push out all the others
                v = _shrink(v, budget // 4)
                size = _json_size(v)
            if used + overhead + size > budget:
                break
            used += overhead + size
            kept.append((k, v))
    cut = len(kept) < len(items)
    if isinstance(value, dict):
        out = dict(kept)
        if cut:
            out["..."] = f"{len(items) - len(kept)} more"
        return out
    return [v for _, v in kept] + ([f"... {len(items) - len(kept)} more"] if cut else [])


def _cap_text(text: str, max_chars: int, warning: str | None = None) -> str | dict[str, Any]:
    plain = f"{text}\nwarning: {warning}" if warning else text
    if len(plain) <= max_chars:
        return plain
    out: dict[str, Any] = {"warning": warning} if warning else {}
    out.update(tree="", more_available=True, note="Tree truncated; use depth or path_filter, or increase max_chars.")
    # The longest prefix whose JSON form fits: newlines and quotes grow when escaped.
    low, high = 0, min(len(text), max(0, max_chars))
    while low < high:
        mid = (low + high + 1) // 2
        if _json_size({**out, "tree": text[:mid].rstrip() + "\n..."}) <= max_chars:
            low = mid
        else:
            high = mid - 1
    out["tree"] = text[:low].rstrip() + "\n..."
    return out
