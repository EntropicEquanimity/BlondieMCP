"""Run offline fixture evals (tokens + accuracy)."""

from __future__ import annotations

import json
import statistics
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from evals.accuracy import evaluate_question
from evals.make_table import render_table
from evals.tokens import count_tokens, tokenizer_info

QUESTIONS_PATH = Path(__file__).parent / "questions.yaml"
RESULTS_DIR = Path(__file__).parent / "results"


def load_questions() -> list[dict[str, Any]]:
    data = yaml.safe_load(QUESTIONS_PATH.read_text(encoding="utf-8"))
    return list(data.get("questions") or [])


def run_eval(*, write: bool = True) -> dict[str, Any]:
    questions_yaml = load_questions()
    results: list[dict[str, Any]] = []
    for q in questions_yaml:
        ev = evaluate_question(q)
        tokens_tool = count_tokens(ev["answer"])
        tokens_raw = count_tokens(ev["raw_text"])
        ratio = (tokens_raw / tokens_tool) if tokens_tool else None
        results.append(
            {
                "id": ev["id"],
                "project": ev["project"],
                "tokens_tool": tokens_tool,
                "tokens_raw": tokens_raw,
                "ratio": ratio,
                "pass": ev["pass"],
                "failures": ev["failures"],
            }
        )

    passed = sum(1 for r in results if r["pass"])
    ratios = [r["ratio"] for r in results if r["ratio"] is not None]
    payload: dict[str, Any] = {
        "date": date.today().isoformat(),
        **tokenizer_info(),
        "sample_size": len(results),
        "accuracy": passed / len(results) if results else 0.0,
        "median_token_savings_ratio": statistics.median(ratios) if ratios else 0.0,
        "questions": results,
    }

    if write:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = RESULTS_DIR / f"fixtures-{payload['date']}.json"
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    return payload


def main() -> int:
    payload = run_eval(write=True)
    print(render_table(payload))
    failed = [q for q in payload["questions"] if not q["pass"]]
    if failed:
        for f in failed:
            print(f"FAIL {f['id']}: {f['failures']}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())