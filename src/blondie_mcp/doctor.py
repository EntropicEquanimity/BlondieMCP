"""`blondie doctor`: check the install and print config snippets to paste."""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from blondie_mcp import __version__
from blondie_mcp.index import ProjectIndex
from blondie_mcp.paths import resolve_project


def _config_snippet(project: Path | None) -> str:
    args = ["blondie-mcp"]
    if project is not None:
        args += ["--project", str(project).replace("\\", "/")]
    return json.dumps(
        {"mcpServers": {"blondie": {"command": "uvx", "args": args}}}, indent=2
    )


def run(project_arg: str | None) -> int:
    problems = 0
    print(f"blondie-mcp {__version__} on Python {sys.version.split()[0]}")
    if sys.version_info < (3, 10):
        print("  FAIL: Python 3.10 or newer is required")
        problems += 1

    print(f"  uvx: {shutil.which('uvx') or 'not found (install uv: https://docs.astral.sh/uv/)'}")
    print(f"  blondie-mcp on PATH: {shutil.which('blondie-mcp') or 'no (fine if you use uvx)'}")

    try:
        root, source = resolve_project(project_arg)
    except ValueError as exc:
        print(f"  FAIL: {exc}")
        return problems + 1
    if root is None:
        print("  No Unity project here. Run this inside a Unity project, or pass --project <path>.")
        print("\nConfig for an agent that starts in the project folder:\n")
        print(_config_snippet(None))
        return problems + 1

    print(f"  project: {root} (found via {source})")
    start = time.monotonic()
    index = ProjectIndex(root)
    counts = {k: len(v) for k, v in index.assets_by_type.items()}
    print(f"  indexed {sum(counts.values())} assets in {time.monotonic() - start:.1f}s")
    print(f"  Unity version: {index.unity_version() or 'unknown (ProjectSettings/ProjectVersion.txt missing?)'}")
    warning = index.packages_warning()
    if warning:
        print(f"  WARN: {warning}")
    if not counts.get("scene") and not counts.get("prefab"):
        print("  WARN: no scenes or prefabs found. Is Asset Serialization set to Force Text?")
    print("\nAdd this to your agent's MCP config (Claude Code: claude mcp add blondie -- uvx blondie-mcp):\n")
    print(_config_snippet(root if source != "working directory" else None))
    return problems
