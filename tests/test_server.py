from __future__ import annotations

import json
from pathlib import Path

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "TowerDefense"

EXPECTED_TOOLS = {
    "project_overview",
    "find_assets",
    "scene_tree",
    "object_detail",
    "prefab_info",
    "scriptable_object",
    "find_references",
    "missing_references",
    "script_usage",
}


def _server_launch() -> tuple[str, list[str]]:
    import shutil
    import sys

    project = ["--project", str(FIXTURES)]
    script_dir = Path(sys.executable).resolve().parent
    entry = script_dir / "blondie-mcp.exe"
    if entry.is_file():
        return str(entry), project
    console = shutil.which("blondie-mcp")
    if console:
        return console, project
    return sys.executable, ["-m", "blondie_mcp.server", *project]


async def _run_client() -> None:
    command, args = _server_launch()
    params = StdioServerParameters(command=command, args=args)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = {t.name for t in listed.tools}
            assert names == EXPECTED_TOOLS
            result = await session.call_tool("project_overview", {"max_chars": 8000})
            assert not result.is_error
            text = result.content[0].text
            data = json.loads(text)
            assert data.get("unity_version")
            assert data["asset_counts"]["scene"] >= 1


def test_stdio_server_lists_tools_and_overview() -> None:
    anyio.run(_run_client)

def test_no_project_message_is_actionable():
    from blondie_mcp import server

    assert "--project" in server.NO_PROJECT_MESSAGE
    assert "BLONDIE_PROJECT" in server.NO_PROJECT_MESSAGE
