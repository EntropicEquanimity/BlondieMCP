"""CLI mirror of Blondie MCP tools."""

from __future__ import annotations

import argparse
import json
import sys

from blondie_mcp.index import ProjectIndex
from blondie_mcp.paths import resolve_project
from blondie_mcp import tools as T
from blondie_mcp.yamlparse import clean_text

TOOLS = (
    "project_overview",
    "find_assets",
    "scene_tree",
    "object_detail",
    "prefab_info",
    "scriptable_object",
    "find_references",
    "missing_references",
    "script_usage",
)


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", "-p", default=None, help="Unity project root (default: $BLONDIE_PROJECT, then the current folder)")
    parser.add_argument(
        "--max-chars",
        type=int,
        default=T.DEFAULT_MAX_CHARS,
        dest="max_chars",
        help="Max output characters",
    )


def _print_out(result: object) -> None:
    if not isinstance(result, str):
        result = json.dumps(result, indent=2, ensure_ascii=False)
    print(clean_text(result))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="blondie", description="Blondie Unity project CLI")
    sub = parser.add_subparsers(dest="tool", required=True)

    p_doc = sub.add_parser("doctor", help="Check the install and print config to paste")
    p_doc.add_argument("--project", "-p", default=None, help="Unity project root")

    p_over = sub.add_parser("project_overview")
    _add_common(p_over)

    p_find = sub.add_parser("find_assets")
    _add_common(p_find)
    p_find.add_argument("--name-pattern", default=None)
    p_find.add_argument("--type", default=None)
    p_find.add_argument("--folder", default=None)

    p_tree = sub.add_parser("scene_tree")
    _add_common(p_tree)
    p_tree.add_argument("scene", help="Scene path under project")
    p_tree.add_argument("--depth", type=int, default=None)
    p_tree.add_argument("--path-filter", default=None)

    p_obj = sub.add_parser("object_detail")
    _add_common(p_obj)
    p_obj.add_argument("file", help="Scene or prefab path")
    p_obj.add_argument("object", help="GameObject name, path, or &fileID")

    p_prefab = sub.add_parser("prefab_info")
    _add_common(p_prefab)
    p_prefab.add_argument("prefab", help="Prefab path")

    p_so = sub.add_parser("scriptable_object")
    _add_common(p_so)
    p_so.add_argument("asset", help="ScriptableObject .asset path")

    p_refs = sub.add_parser("find_references")
    _add_common(p_refs)
    p_refs.add_argument("target", help="Asset path or guid")

    p_miss = sub.add_parser("missing_references")
    _add_common(p_miss)
    p_miss.add_argument("--scene", default=None)

    p_script = sub.add_parser("script_usage")
    _add_common(p_script)
    p_script.add_argument("class_name", help="C# class name")

    args = parser.parse_args(argv)
    # Redirected output on Windows defaults to a legacy code page that cannot hold most names.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.tool == "doctor":
        from blondie_mcp import doctor

        raise SystemExit(1 if doctor.run(args.project) else 0)
    root, _source = resolve_project(args.project)
    if root is None:
        raise SystemExit("No Unity project found here. Run inside a project or pass --project <path>.")
    index = ProjectIndex(root)
    max_chars = args.max_chars

    match args.tool:
        case "project_overview":
            _print_out(T.project_overview(index, max_chars=max_chars))
        case "find_assets":
            _print_out(
                T.find_assets(
                    index,
                    name_pattern=args.name_pattern,
                    type=args.type,
                    folder=args.folder,
                    max_chars=max_chars,
                )
            )
        case "scene_tree":
            _print_out(
                T.scene_tree(
                    index,
                    args.scene,
                    depth=args.depth,
                    path_filter=args.path_filter,
                    max_chars=max_chars,
                )
            )
        case "object_detail":
            _print_out(T.object_detail(index, args.file, args.object, max_chars=max_chars))
        case "prefab_info":
            _print_out(T.prefab_info(index, args.prefab, max_chars=max_chars))
        case "scriptable_object":
            _print_out(T.scriptable_object(index, args.asset, max_chars=max_chars))
        case "find_references":
            _print_out(T.find_references(index, args.target, max_chars=max_chars))
        case "missing_references":
            _print_out(T.missing_references(index, scene=args.scene, max_chars=max_chars))
        case "script_usage":
            _print_out(T.script_usage(index, args.class_name, max_chars=max_chars))
        case _:
            print(f"Unknown tool: {args.tool}", file=sys.stderr)
            raise SystemExit(2)