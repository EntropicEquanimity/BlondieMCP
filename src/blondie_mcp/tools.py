"""Nine read-only Unity project tools (pure functions over ProjectIndex)."""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from blondie_mcp.index import AssetType, ProjectIndex, is_resolvable_guid
from blondie_mcp.model import (
    ParsedFile,
    collect_missing_scripts,
    format_go_line,
    parse_scene_or_prefab,
)
from blondie_mcp.paths import safe_path
from blondie_mcp.resolve import resolve_field_values, script_label
from blondie_mcp.yamlparse import parse_unity_file

DEFAULT_MAX_CHARS = 6000
STRING_LIMIT = 200

_GUID_IN_TEXT = re.compile(r"\bguid:\s*([0-9a-f]{32})\b", re.IGNORECASE)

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
)


def project_overview(index: ProjectIndex, max_chars: int = DEFAULT_MAX_CHARS) -> dict[str, Any]:
    index.refresh()
    counts = {k: len(v) for k, v in index.assets_by_type.items()}
    out: dict[str, Any] = {
        "unity_version": index.unity_version(),
        "packages": index.read_manifest(),
        "build_scenes": _build_scenes(index),
        "asset_counts": counts,
    }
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
            return _err("unknown_asset_type", f"Unknown type {type!r}. Use scene, prefab, script, etc.")
        asset_type = normalized  # type: ignore[assignment]

    folder_norm = folder.replace("\\", "/").strip("/") if folder else None
    results: list[dict[str, str]] = []
    for path, guid in index.project_path_to_guid_items():
        if asset_type and _classify_path(path) != asset_type:
            continue
        if folder_norm and not (path == folder_norm or path.startswith(folder_norm + "/")):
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
    parsed = _load_parsed(path, index)
    if isinstance(parsed, dict):
        return parsed
    lines: list[str] = []
    filter_lower = path_filter.lower() if path_filter else None
    for root in parsed.hierarchy_roots():
        tid = root.transform_file_id
        if tid is None:
            continue
        _render_subtree(parsed, tid, 0, depth, [], filter_lower, index, lines)
    text = "\n".join(lines) if lines else "(empty scene)"
    return _cap_text(text, max_chars)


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
    parsed = _load_parsed(path, index)
    if isinstance(parsed, dict):
        return parsed if "error" in parsed or "unsupported" in parsed else _err("parse_failed", str(parsed))
    go, err = _resolve_object(parsed, object)
    if err:
        return err
    comps_out = []
    for comp in go.components:
        fields = _component_fields(comp.data, index=index, parsed=parsed)
        entry: dict[str, Any] = {"type": _component_type_label(comp, index)}
        if fields:
            entry["fields"] = fields
        comps_out.append(entry)
    out = {
        "file": parsed.path,
        "game_object": _trunc(go.name),
        "active": go.active,
        "components": comps_out,
    }
    if go.prefab_source:
        out["prefab"] = go.prefab_source
        if go.prefab_override_count:
            out["prefab_overrides"] = go.prefab_override_count
    return _cap_dict(out, max_chars)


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
        if root.transform_file_id is not None:
            _render_subtree(parsed, root.transform_file_id, 0, None, [], None, index, tree_lines)
    used_in = _prefab_used_in(index, guid) if guid else []
    out: dict[str, Any] = {
        "prefab": rel,
        "root_name": _trunc(root_name),
        "tree": tree_lines,
        "nested_prefabs": nested,
        "overrides_total": overrides,
        "used_in": used_in,
    }
    if parsed.variant_source:
        out["variant_of"] = parsed.variant_source
    return _cap_dict(out, max_chars)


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
    parsed_file = parse_unity_file(path)
    if isinstance(parsed_file, dict):
        return parsed_file
    docs = parsed_file
    mb = next((d for d in docs if d.class_id == 114), None)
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
    return _cap_dict(out, max_chars)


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
    hits: list[dict[str, Any]] = []
    for rel in _scan_paths(index):
        if path_hint and rel == path_hint:
            continue
        try:
            full = safe_path(index.project_root, rel)
        except (PermissionError, ValueError):
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if guid not in text.lower():
            continue
        entry: dict[str, Any] = {"file": rel}
        if rel.endswith((".unity", ".prefab")):
            names = _game_objects_referencing_guid(full, index, guid)
            if names:
                entry["game_objects"] = names
        hits.append(entry)
    out = {"target": target, "guid": guid, "references": hits}
    return _cap_dict(out, max_chars)


def missing_references(
    index: ProjectIndex,
    *,
    scene: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    files: list[str]
    if scene:
        try:
            safe_path(index.project_root, scene)
        except (PermissionError, ValueError) as exc:
            return _err("invalid_path", str(exc))
        files = [_rel(index, safe_path(index.project_root, scene))]
    else:
        files = [p for p in _scan_paths(index) if p.endswith((".unity", ".prefab", ".asset"))]

    grouped: list[dict[str, Any]] = []
    for rel in sorted(files):
        try:
            full = safe_path(index.project_root, rel)
        except (PermissionError, ValueError):
            continue
        issues: dict[str, Any] = {"file": rel, "missing_scripts": [], "missing_guids": []}
        if rel.endswith((".unity", ".prefab")):
            parsed = _load_parsed(full, index)
            if isinstance(parsed, ParsedFile):
                for m in collect_missing_scripts(parsed, index):
                    issues["missing_scripts"].append(
                        {k: v for k, v in m.items() if k != "component_file_id"}
                    )
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.startswith("%YAML"):
            continue
        seen: set[str] = set()
        for m in _GUID_IN_TEXT.finditer(text):
            g = m.group(1).lower()
            if is_resolvable_guid(g, index) or g in seen:
                continue
            seen.add(g)
            issues["missing_guids"].append(g)
        if issues["missing_scripts"] or issues["missing_guids"]:
            grouped.append(issues)
    out: dict[str, Any] = {}
    warning = index.packages_warning()
    if warning:
        out["warning"] = warning
    out["files"] = grouped
    return _cap_dict(out, max_chars)


def script_usage(
    index: ProjectIndex,
    class_name: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    index.refresh()
    script_path, guid = _find_script_by_class(index, class_name)
    if script_path is None or guid is None:
        return _err("script_not_found", f"No script class matching {class_name!r} in the project.")
    usages: list[dict[str, Any]] = []
    for rel in _scan_paths(index):
        try:
            full = safe_path(index.project_root, rel)
        except (PermissionError, ValueError):
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if guid not in text.lower():
            continue
        entry: dict[str, Any] = {"file": rel}
        if rel.endswith((".unity", ".prefab")):
            names = _game_objects_with_script(full, index, guid)
            if names:
                entry["game_objects"] = names
        usages.append(entry)
    out = {
        "class_name": class_name,
        "script": script_path,
        "guid": guid,
        "usages": usages,
    }
    return _cap_dict(out, max_chars)


# --- helpers ---


def _err(code: str, hint: str) -> dict[str, str]:
    return {"error": code, "hint": hint}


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
    raw = parse_scene_or_prefab(path, index)
    if isinstance(raw, dict):
        return raw
    return raw


def _build_scenes(index: ProjectIndex) -> list[dict[str, Any]]:
    settings = index.project_root / "ProjectSettings" / "EditorBuildSettings.asset"
    if not settings.is_file():
        return []
    parsed = parse_unity_file(settings)
    if isinstance(parsed, dict):
        return []
    scenes: list[dict[str, Any]] = []
    for doc in parsed:
        for item in doc.data.get("m_Scenes", []) or []:
            if not isinstance(item, dict):
                continue
            scenes.append(
                {
                    "path": item.get("path", ""),
                    "enabled": bool(item.get("enabled", 0)),
                }
            )
    return scenes


def _render_subtree(
    parsed: ParsedFile,
    transform_id: int,
    depth: int,
    max_depth: int | None,
    path_parts: list[str],
    path_filter: str | None,
    index: ProjectIndex,
    lines: list[str],
) -> None:
    if max_depth is not None and depth > max_depth:
        return
    go_id = parsed.transform_to_go.get(transform_id)
    if go_id is None:
        return
    go = next((g for g in parsed.game_objects if g.file_id == go_id), None)
    if go is None or (go.stripped and not go.is_prefab_instance):
        return
    path_str = "/".join(path_parts + [go.name]) if path_parts else go.name
    if path_filter is None or path_filter in path_str.lower():
        lines.append("  " * depth + format_go_line(go, index))
    for child_tid in go.children_transform_ids:
        _render_subtree(
            parsed,
            child_tid,
            depth + 1,
            max_depth,
            path_parts + [go.name],
            path_filter,
            index,
            lines,
        )


def _resolve_object(parsed: ParsedFile, spec: str) -> tuple[Any, dict[str, str] | None]:
    if spec.startswith("&"):
        try:
            fid = int(spec[1:])
        except ValueError:
            return None, _err("bad_object", "fileID must follow & as an integer.")
        go = next((g for g in parsed.game_objects if g.file_id == fid), None)
        if go is None:
            return None, _err("not_found", f"No GameObject with fileID {fid}.")
        return go, None

    if "/" in spec:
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

    matches = parsed.game_object_by_name(spec)
    if not matches:
        return None, _err("not_found", f"No GameObject named {spec!r}.")
    if len(matches) > 1:
        return None, {
            "error": "ambiguous",
            "hint": "Multiple GameObjects with this name.",
            "candidates": [g.name for g in matches],
        }
    return matches[0], None


def _child_by_name(parsed: ParsedFile, parent: Any, name: str) -> Any | None:
    for tid in parent.children_transform_ids:
        gid = parsed.transform_to_go.get(tid)
        if gid is None:
            continue
        go = next((g for g in parsed.game_objects if g.file_id == gid), None)
        if go and go.name == name:
            return go
    return None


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
            key = k[2:] if k.startswith("m_") else k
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


def _scan_paths(index: ProjectIndex) -> list[str]:
    paths: list[str] = []
    for paths_of_type in index.assets_by_type.values():
        paths.extend(paths_of_type)
    return sorted({p for p in paths if any(p.endswith(s) for s in _SCAN_SUFFIXES)})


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


def _prefab_used_in(index: ProjectIndex, guid: str | None) -> list[dict[str, Any]]:
    if not guid:
        return []
    refs = find_references(index, guid, max_chars=DEFAULT_MAX_CHARS)
    if "references" not in refs:
        return []
    used: list[dict[str, Any]] = []
    for hit in refs["references"]:
        entry = {"file": hit["file"]}
        if "game_objects" in hit:
            entry["game_objects"] = hit["game_objects"]
        used.append(entry)
    return used


def _game_objects_referencing_guid(path: Path, index: ProjectIndex, guid: str) -> list[str]:
    parsed = _load_parsed(path, index)
    if not isinstance(parsed, ParsedFile):
        return []
    names: list[str] = []
    g_lower = guid.lower()
    for go in parsed.game_objects:
        for comp in go.components:
            if _structure_contains_guid(comp.data, g_lower):
                names.append(go.name)
                break
    if not names:
        for pi in parsed.prefab_instances:
            if pi.source_guid == g_lower:
                for go in parsed.game_objects:
                    if go.is_prefab_instance and go.prefab_source and pi.source_prefab:
                        names.append(go.name)
    return sorted(set(names))


def _game_objects_with_script(path: Path, index: ProjectIndex, script_guid: str) -> list[str]:
    parsed = _load_parsed(path, index)
    if not isinstance(parsed, ParsedFile):
        return []
    g = script_guid.lower()
    names = [
        go.name
        for go in parsed.game_objects
        for comp in go.components
        if comp.class_id == 114 and comp.script_guid == g
    ]
    return sorted(set(names))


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


def _find_script_by_class(index: ProjectIndex, class_name: str) -> tuple[str | None, str | None]:
    from blondie_mcp.resolve import _script_class_name

    target = class_name.lower()
    for path, guid in index.path_to_guid.items():
        if not path.endswith(".cs"):
            continue
        if Path(path).stem.lower() == target:
            return path, guid
        if _script_class_name(path, index).lower() == target:
            return path, guid
    return None, None


def _json_size(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))


def _cap_dict(data: dict[str, Any], max_chars: int) -> dict[str, Any]:
    if _json_size(data) <= max_chars:
        return data
    trimmed = dict(data)
    for key in list(trimmed.keys()):
        if isinstance(trimmed[key], list) and trimmed[key]:
            while trimmed[key] and _json_size(trimmed) > max_chars:
                trimmed[key] = trimmed[key][:-1]
            if _json_size(trimmed) > max_chars and not trimmed[key]:
                break
    if _json_size(trimmed) <= max_chars:
        trimmed["more_available"] = True
        trimmed["note"] = "Output truncated; narrow the query or increase max_chars."
        return trimmed
    trimmed["more_available"] = True
    trimmed["note"] = "Output truncated; narrow the query or increase max_chars."
    return trimmed


def _cap_text(text: str, max_chars: int) -> str | dict[str, Any]:
    if len(text) <= max_chars:
        return text
    keep = max(0, max_chars - 120)
    body = text[:keep].rstrip() + "\n..."
    return {
        "tree": body,
        "more_available": True,
        "note": "Tree truncated; use depth or path_filter, or increase max_chars.",
    }