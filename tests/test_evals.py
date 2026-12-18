from __future__ import annotations

import statistics

from evals.run import run_eval


def test_fixture_eval_accuracy_and_token_savings():
    payload = run_eval(write=False)
    assert payload["sample_size"] == 30
    assert payload["accuracy"] == 1.0
    ratios = [q["ratio"] for q in payload["questions"] if q.get("ratio")]
    assert statistics.median(ratios) > 1.0
    failed = [q for q in payload["questions"] if not q["pass"]]
    assert not failed, failed