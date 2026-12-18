"""Token evals against a real Unity project (aggregate results only)."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

from blondie_mcp import tools as T
from blondie_mcp.index import ProjectIndex
from blondie_mcp.paths import safe_path

from evals.accuracy import read_raw_files, run_tool
from evals.tokens import count_tokens, tokenizer_info

RESULTS_DIR = Path(__file__).parent / "results"


def _biggest_scene(index: ProjectIndex) -> str | None:
    scenes = index.assets_by_type.get("scene") or []
    if not scenes:
        return None
    root = index.project_root
    best = max(scenes, key=lambda p: safe_path(root, p).stat().st_size)
    return best


def _biggest_prefab(index: ProjectIndex) -> str | None:
    prefabs = index.assets_by_type.get("prefab") or []
    if not prefabs:
        return None
    root = index.project_root
    return max(prefabs, key=lambda p: safe_path(root, p).stat().st_size)


def _first_scriptable(index: ProjectIndex) -> str | None:
    sos = index.assets_by_type.get("scriptableobject") or []
    return sos[0] if sos else None


def _most_referenced_guid(index: ProjectIndex) -> tuple[str, str] | None:
    from collections import Counter

    counts: Counter[str] = Counter()
    for rel in (index.assets_by_type.get("prefab") or []) + (index.assets_by_type.get("scene") or []):
        try:
            text = safe_path(index.project_root, rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in __import__("re").finditer(r"\bguid:\s*([0-9a-f]{32})\b", text, __import__("re").I):
            counts[m.group(1).lower()] += 1
    if not counts:
        return None
    guid, _ = counts.most_common(1)[0]
    return guid, index.guid_to_path.get(guid, guid)


def _most_used_script(index: ProjectIndex) -> str | None:
    scripts = index.assets_by_type.get("script") or []
    if not scripts:
        return None
    from collections import Counter

    counts: Counter[str] = Counter()
    for rel in scripts:
        guid = index.path_to_guid.get(rel)
        if not guid:
            continue
        for scan in (index.assets_by_type.get("prefab") or []) + (index.assets_by_type.get("scene") or []):
            try:
                text = safe_path(index.project_root, scan).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if guid in text.lower():
                counts[Path(rel).stem] += 1
    if counts:
        return counts.most_common(1)[0][0]
    return Path(scripts[0]).stem


def _first_root_name(index: ProjectIndex, scene: str) -> str | None:
    tree = T.scene_tree(index, scene, depth=0, max_chars=8000)
    if isinstance(tree, dict) or not tree.strip():
        return None
    return tree.strip().split()[0]


def build_questions(index: ProjectIndex) -> list[dict[str, Any]]:
    qs: list[dict[str, Any]] = [
        {
            "id": "real-overview",
            "tool_call": {"tool": "project_overview", "args": {}},
            "raw_files": ["ProjectSettings/ProjectVersion.txt", "Packages/manifest.json"],
        }
    ]
    scripts = index.assets_by_type.get("script") or []
    if scripts:
        qs.append(
            {
                "id": "real-scripts",
                "tool_call": {"tool": "find_assets", "args": {"type": "script"}},
                "raw_files": scripts[: min(5, len(scripts))],
            }
        )
    scene = _biggest_scene(index)
    if scene:
        qs.append(
            {
                "id": "real-scene-tree",
                "tool_call": {"tool": "scene_tree", "args": {"scene": scene, "depth": 2}},
                "raw_files": [scene],
            }
        )
        root = _first_root_name(index, scene)
        if root:
            qs.append(
                {
                    "id": "real-object-detail",
                    "tool_call": {
                        "tool": "object_detail",
                        "args": {"file": scene, "object": root},
                    },
                    "raw_files": [scene],
                }
            )
    prefab = _biggest_prefab(index)
    if prefab:
        qs.append(
            {
                "id": "real-prefab-info",
                "tool_call": {"tool": "prefab_info", "args": {"prefab": prefab}},
                "raw_files": [prefab],
            }
        )
    so = _first_scriptable(index)
    if so:
        qs.append(
            {
                "id": "real-scriptable",
                "tool_call": {"tool": "scriptable_object", "args": {"asset": so}},
                "raw_files": [so],
            }
        )
    ref = _most_referenced_guid(index)
    if ref:
        guid, path = ref
        qs.append(
            {
                "id": "real-find-refs",
                "tool_call": {"tool": "find_references", "args": {"target": guid}},
                "raw_files": [path] if path in index.path_to_guid.values() or "/" in path else [],
            }
        )
    qs.append(
        {
            "id": "real-missing",
            "tool_call": {"tool": "missing_references", "args": {}},
            "raw_files": scenes[:3] if (scenes := index.assets_by_type.get("scene") or []) else [],
        }
    )
    script_class = _most_used_script(index)
    if script_class:
        qs.append(
            {
                "id": "real-script-usage",
                "tool_call": {"tool": "script_usage", "args": {"class_name": script_class}},
                "raw_files": [],
            }
        )
    return qs


def run_project(project_path: Path, name: str) -> dict[str, Any]:
    project_path = project_path.resolve()
    index = ProjectIndex(project_path)
    index.refresh()
    per_q: list[dict[str, Any]] = []
    tool_total = 0
    raw_total = 0
    for q in build_questions(index):
        answer = run_tool(index, q["tool_call"])
        raw = read_raw_files(project_path, [p for p in q.get("raw_files") or [] if p])
        tt = count_tokens(answer)
        rt = count_tokens(raw)
        if rt == 0:  # no raw baseline defined: report but keep out of the savings ratio
            per_q.append({"id": q["id"], "tokens_tool": tt, "tokens_raw": None})
            continue
        tool_total += tt
        raw_total += rt
        per_q.append({"id": q["id"], "tokens_tool": tt, "tokens_raw": rt})
    return {
        "date": date.today().isoformat(),
        "project_name": name,
        **tokenizer_info(),
        "indexed_asset_count": sum(len(v) for v in index.assets_by_type.values()),
        "question_count": len(per_q),
        "tokens_tool_total": tool_total,
        "tokens_raw_total": raw_total,
        "token_savings_ratio": (raw_total / tool_total) if tool_total else None,
        "questions": per_q,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real-project token eval (read-only).")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--name", required=True, help="Short label for results file (not a path).")
    args = parser.parse_args(argv)
    payload = run_project(args.project, args.name)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"real-{args.name}.json"
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())