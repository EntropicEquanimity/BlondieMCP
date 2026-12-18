"""Resolve Unity fileID/guid references to readable strings."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from blondie_mcp.index import BUILTIN_GUIDS
from blondie_mcp.yamlparse import CLASS_NAMES, parse_unity_file

_BUILTIN_LABELS: dict[str, str] = {
    "0000000000000000d000000000000000": "Unity built-in (library)",
    "0000000000000000e000000000000000": "Unity built-in (editor)",
    "0000000000000000f000000000000000": "Unity built-in (resources)",
}

if TYPE_CHECKING:
    from blondie_mcp.index import ProjectIndex
    from blondie_mcp.model import ParsedFile

_REF = re.compile(
    r"^\{fileID:\s*(-?\d+)(?:,\s*guid:\s*([0-9a-f]{32}),\s*type:\s*\d+)?\}$"
)
_SCRIPT_CLASS_RE = re.compile(r"\bclass\s+(\w+)")


def class_name_for_id(class_id: int) -> str:
    return CLASS_NAMES.get(class_id, f"Class{class_id}")


def format_reference(
    ref: Any,
    *,
    index: ProjectIndex | None = None,
    parsed: ParsedFile | None = None,
) -> str:
    """Turn a Unity reference (dict or serialized string) into a human-readable form."""
    if ref is None:
        return "null"
    if isinstance(ref, str):
        m = _REF.match(ref.strip())
        if m:
            file_id = int(m.group(1))
            guid = m.group(2)
            return _resolve_ids(file_id, guid, index=index, parsed=parsed)
        return ref
    if not isinstance(ref, dict):
        return str(ref)

    file_id = int(ref.get("fileID", 0) or 0)
    guid = ref.get("guid")
    if guid is not None:
        guid = str(guid).lower()
    return _resolve_ids(file_id, guid, index=index, parsed=parsed)


def _resolve_ids(
    file_id: int,
    guid: str | None,
    *,
    index: ProjectIndex | None,
    parsed: ParsedFile | None,
) -> str:
    if file_id == 0 and not guid:
        return "null"

    if guid:
        g = guid.lower()
        if g in BUILTIN_GUIDS:
            return _BUILTIN_LABELS.get(g, "Unity built-in")
        if index is None:
            return f"guid:{guid}"
        path = index.guid_to_path.get(g)
        if path is None:
            return f"MISSING({guid})"
        return path

    if parsed is not None and file_id != 0:
        candidates = parsed.object_by_file_id.get(file_id, [])
        obj = next((d for d in candidates if d.class_id == 1), None)
        if obj is None and candidates:
            obj = candidates[0]
        if obj is not None:
            if obj.class_id == 1:  # GameObject
                name = obj.data.get("m_Name", "?")
                return f"GameObject '{name}'"
            return f"{class_name_for_id(obj.class_id)} &{file_id}"

    if file_id != 0:
        return f"fileID:{file_id}"
    return "null"


def script_label(guid: str, index: ProjectIndex) -> str:
    """Resolve a MonoBehaviour script guid to ``Script <Name>``."""
    if not guid or guid == "0" * 32:
        return "Script MISSING"
    g = guid.lower()
    if g in BUILTIN_GUIDS:
        return "Script MISSING(builtin)"
    path = index.guid_to_path.get(g)
    if path is None:
        return f"Script MISSING({guid})"
    class_name = _script_class_name(path, index)
    return f"Script {class_name}"


def _script_class_name(asset_path: str, index: ProjectIndex) -> str:
    """File stem, or ``class X`` from the .cs source when available."""
    stem = Path(asset_path).stem
    if not asset_path.endswith(".cs"):
        return stem
    project = index.project_root
    cs_path = project / asset_path
    if not cs_path.is_file():
        return stem
    try:
        text = cs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return stem
    m = _SCRIPT_CLASS_RE.search(text)
    return m.group(1) if m else stem


def resolve_field_values(
    data: dict[str, Any],
    *,
    index: ProjectIndex | None,
    parsed: ParsedFile | None,
    hide_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Recursively resolve reference-like dicts in serialized data."""
    hide = hide_keys or set()
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key in hide:
            continue
        out[key] = _resolve_value(value, index=index, parsed=parsed)
    return out


def _resolve_value(
    value: Any,
    *,
    index: ProjectIndex | None,
    parsed: ParsedFile | None,
) -> Any:
    if isinstance(value, dict) and "fileID" in value:
        return format_reference(value, index=index, parsed=parsed)
    if isinstance(value, list):
        return [
            _resolve_value(item, index=index, parsed=parsed) for item in value
        ]
    if isinstance(value, dict):
        return {
            k: _resolve_value(v, index=index, parsed=parsed)
            for k, v in value.items()
        }
    return value