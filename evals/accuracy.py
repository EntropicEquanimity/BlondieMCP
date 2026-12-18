"""Run tool calls and check answers against hand-written expectations."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from blondie_mcp import tools as T
from blondie_mcp.index import ProjectIndex

FIXTURES_ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

_TOOL_NAMES = {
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


def fixture_root(project_name: str) -> Path:
    return FIXTURES_ROOT / project_name


def run_tool(index: ProjectIndex, tool_call: dict[str, Any], *, max_chars: int = 8000) -> str:
    tool = tool_call["tool"]
    if tool not in _TOOL_NAMES:
        raise ValueError(f"Unknown tool {tool!r}")
    args = dict(tool_call.get("args") or {})
    args.setdefault("max_chars", max_chars)
    fn = getattr(T, tool)
    result = fn(index, **args)
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, sort_keys=True)


def read_raw_files(project_root: Path, rel_paths: list[str]) -> str:
    chunks: list[str] = []
    for rel in rel_paths:
        path = project_root / rel.replace("/", "\\")
        if not path.is_file():
            chunks.append(f"[[missing file: {rel}]]")
            continue
        try:
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            chunks.append(f"[[read error {rel}: {exc}]]")
    return "\n".join(chunks)


def _matches(needle: str, haystack: str) -> bool:
    if needle in haystack:
        return True
    if needle.startswith("regex:"):
        return bool(re.search(needle[6:], haystack))
    return False


def check_expected(answer: str, expected: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return (pass, failure_reasons)."""
    failures: list[str] = []
    for needle in expected.get("contains") or []:
        if not _matches(needle, answer):
            failures.append(f"missing contains: {needle!r}")
    for needle in expected.get("not_contains") or []:
        if needle.startswith("regex:"):
            if re.search(needle[6:], answer):
                failures.append(f"forbidden match: {needle!r}")
        elif needle in answer:
            failures.append(f"forbidden match: {needle!r}")
    return (len(failures) == 0, failures)


def evaluate_question(
    question: dict[str, Any],
    *,
    max_chars: int = 8000,
) -> dict[str, Any]:
    project = question["project"]
    root = fixture_root(project)
    index = ProjectIndex(root)
    answer = run_tool(index, question["tool_call"], max_chars=max_chars)
    raw_text = read_raw_files(root, question.get("raw_files") or [])
    ok, failures = check_expected(answer, question.get("expected") or {})
    return {
        "id": question["id"],
        "project": project,
        "pass": ok,
        "failures": failures,
        "answer": answer,
        "raw_text": raw_text,
    }