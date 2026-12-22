"""MCP stdio server exposing Blondie Unity tools."""

from __future__ import annotations

import argparse
import json
import os
import threading
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from blondie_mcp.index import ProjectIndex
from blondie_mcp.paths import resolve_project
from blondie_mcp import tools as T
from blondie_mcp.yamlparse import clean_text

_server: MCPServer | None = None
_index: ProjectIndex | None = None


NO_PROJECT_MESSAGE = (
    "No Unity project found. The server looks at --project, then the BLONDIE_PROJECT "
    "environment variable, then the folder it was started in (and its parents) for a "
    "folder with Assets/ and ProjectSettings/. Start your agent from inside the Unity "
    "project, or add --project <path> to the server args."
)

_index_ready = threading.Event()
_index_error: BaseException | None = None


def _build_index(root: Any) -> None:
    """Build the index off the main thread so the MCP handshake is instant on big projects."""
    global _index, _index_error
    try:
        _index = ProjectIndex(root)
    except BaseException as exc:  # reported on first tool call
        _index_error = exc
    finally:
        _index_ready.set()


def _get_index() -> ProjectIndex:
    _index_ready.wait()
    if _index is None and _index_error is None:
        raise ToolError(NO_PROJECT_MESSAGE)
    if _index is None:
        raise ToolError(f"Project index failed to build: {_index_error}")
    _index.refresh(min_interval=2.0)
    return _index


def _format_result(result: Any) -> str:
    if not isinstance(result, str):
        result = json.dumps(result, separators=(",", ":"), ensure_ascii=False)
    return clean_text(result)


def create_server() -> MCPServer:
    global _server
    mcp = MCPServer(
        name="blondie-mcp",
        instructions=(
            "Read-only Unity project inspection. Use project_overview first, then narrow with "
            "find_assets, scene_tree, prefab_info, object_detail, and reference/script tools."
        ),
    )

    @mcp.tool(
        name="project_overview",
        description=(
            "Start here for a new Unity project: editor version, UPM packages, build scenes, "
            "and asset counts by type. No file args."
        ),
        structured_output=False,
    )
    def project_overview(max_chars: int = T.DEFAULT_MAX_CHARS) -> str:
        return _format_result(T.project_overview(_get_index(), max_chars=max_chars))

    @mcp.tool(
        name="find_assets",
        description=(
            "Search indexed assets by filename substring/glob, optional type (scene, prefab, script, ...), "
            "and folder under Assets/. Returns paths and guids."
        ),
        structured_output=False,
    )
    def find_assets(
        name_pattern: str | None = None,
        type: str | None = None,
        folder: str | None = None,
        max_chars: int = T.DEFAULT_MAX_CHARS,
    ) -> str:
        return _format_result(
            T.find_assets(
                _get_index(),
                name_pattern=name_pattern,
                type=type,
                folder=folder,
                max_chars=max_chars,
            )
        )

    @mcp.tool(
        name="scene_tree",
        description=(
            "Indented hierarchy for one scene (.unity path). Use depth or path_filter to limit size. "
            "Shows components and prefab instances per GameObject."
        ),
        structured_output=False,
    )
    def scene_tree(
        scene: str,
        depth: int | None = None,
        path_filter: str | None = None,
        max_chars: int = T.DEFAULT_MAX_CHARS,
    ) -> str:
        return _format_result(
            T.scene_tree(
                _get_index(),
                scene,
                depth=depth,
                path_filter=path_filter,
                max_chars=max_chars,
            )
        )

    @mcp.tool(
        name="object_detail",
        description=(
            "Serialized fields for one GameObject in a scene or prefab file. "
            "`object` is name, hierarchy path (A/B/C), or &fileID."
        ),
        structured_output=False,
    )
    def object_detail(
        file: str,
        object: str,
        max_chars: int = T.DEFAULT_MAX_CHARS,
    ) -> str:
        return _format_result(
            T.object_detail(_get_index(), file, object, max_chars=max_chars)
        )

    @mcp.tool(
        name="prefab_info",
        description=(
            "Prefab structure: hierarchy lines, variant source, nested prefabs, override counts, "
            "and used_in (scenes/prefabs referencing this prefab guid)."
        ),
        structured_output=False,
    )
    def prefab_info(prefab: str, max_chars: int = T.DEFAULT_MAX_CHARS) -> str:
        return _format_result(T.prefab_info(_get_index(), prefab, max_chars=max_chars))

    @mcp.tool(
        name="scriptable_object",
        description=(
            "Fields for a ScriptableObject or serialized .asset with a MonoBehaviour root. "
            "Script class and references are resolved to paths/names."
        ),
        structured_output=False,
    )
    def scriptable_object(asset: str, max_chars: int = T.DEFAULT_MAX_CHARS) -> str:
        return _format_result(T.scriptable_object(_get_index(), asset, max_chars=max_chars))

    @mcp.tool(
        name="find_references",
        description=(
            "Where an asset is referenced: pass project path or 32-char guid. "
            "Scans YAML assets; lists files and GameObject names when known."
        ),
        structured_output=False,
    )
    def find_references(target: str, max_chars: int = T.DEFAULT_MAX_CHARS) -> str:
        return _format_result(T.find_references(_get_index(), target, max_chars=max_chars))

    @mcp.tool(
        name="missing_references",
        description=(
            "Project health: missing MonoBehaviour scripts and guid references not in the index. "
            "Optional scene= path to scope to one scene."
        ),
        structured_output=False,
    )
    def missing_references(
        scene: str | None = None,
        max_chars: int = T.DEFAULT_MAX_CHARS,
    ) -> str:
        return _format_result(
            T.missing_references(_get_index(), scene=scene, max_chars=max_chars)
        )

    @mcp.tool(
        name="script_usage",
        description=(
            "Find a C# script by class name (e.g. Health) or .cs path: path, guid, and every scene/prefab/asset "
            "that references it, with GameObject names when applicable. Lists other scripts with the same name."
        ),
        structured_output=False,
    )
    def script_usage(class_name: str, max_chars: int = T.DEFAULT_MAX_CHARS) -> str:
        return _format_result(T.script_usage(_get_index(), class_name, max_chars=max_chars))

    _server = mcp
    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(prog="blondie-mcp", description="BlondieMCP Unity read-only server")
    parser.add_argument(
        "--project",
        type=str,
        default=None,
        help="Unity project root. Optional: defaults to $BLONDIE_PROJECT, then the current folder.",
    )
    args = parser.parse_args()
    try:
        root, _source = resolve_project(args.project)
    except ValueError as exc:
        raise SystemExit(str(exc))
    if root is None:
        _index_ready.set()  # tools will explain how to point at a project
    else:
        threading.Thread(target=_build_index, args=(root,), daemon=True).start()
    create_server().run(transport="stdio")
