"""Render markdown summary table from fixture eval JSON."""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any


def render_table(payload: dict[str, Any]) -> str:
    questions = payload.get("questions") or []
    if not questions:
        return "_No questions in results._\n"

    ratios = [q["ratio"] for q in questions if q.get("ratio") is not None]
    tool_t = sum(q.get("tokens_tool") or 0 for q in questions)
    raw_t = sum(q.get("tokens_raw") or 0 for q in questions)
    passed = sum(1 for q in questions if q.get("pass"))
    total = len(questions)
    acc = (passed / total * 100) if total else 0.0
    median_ratio = statistics.median(ratios) if ratios else 0.0
    total_ratio = (raw_t / tool_t) if tool_t else 0.0

    tok = payload.get("tokenizer", "?")
    date = payload.get("date", "?")

    lines = [
        f"<!-- blondie-evals fixtures {date} -->",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Questions | {total} |",
        f"| Accuracy (exact-match) | {acc:.1f}% ({passed}/{total}) |",
        f"| Median token savings (raw/tool) | {median_ratio:.2f}x |",
        f"| Total token savings (sum raw / sum tool) | {total_ratio:.2f}x |",
        f"| Tokenizer | `{tok}` |",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        results_dir = Path(__file__).parent / "results"
        files = sorted(results_dir.glob("fixtures-*.json"))
        if not files:
            print("No fixtures-*.json in evals/results", file=sys.stderr)
            return 1
        path = files[-1]
    else:
        path = Path(argv[0])
    payload = json.loads(path.read_text(encoding="utf-8"))
    print(render_table(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())