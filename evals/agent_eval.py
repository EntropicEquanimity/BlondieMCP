"""Agent eval via headless Claude Code CLI (BlondieMCP vs plain file tools)."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import yaml

FIXTURES_ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
TASKS_PATH = Path(__file__).parent / "agent_tasks.yaml"
RESULTS_DIR = Path(__file__).resolve().parent / "results"

DEFAULT_MODEL = "claude-opus-5-5"
TIMEOUT_S = 300


def load_tasks() -> list[dict[str, Any]]:
    data = yaml.safe_load(TASKS_PATH.read_text(encoding="utf-8"))
    return list(data.get("tasks") or [])


def _blondie_mcp_command(project: Path) -> list[str]:
    """Launch MCP server with the same interpreter as this eval runner."""
    sibling = Path(sys.executable).with_name("blondie-mcp.exe")
    if sibling.is_file():
        return [str(sibling), "--project", str(project.resolve())]
    exe = shutil.which("blondie-mcp")
    if exe:
        return [exe, "--project", str(project.resolve())]
    return [
        sys.executable,
        "-m",
        "blondie_mcp.server",
        "--project",
        str(project.resolve()),
    ]


def _mcp_config_file(project: Path) -> Path:
    launch = _blondie_mcp_command(project)
    cfg = {
        "mcpServers": {
            "blondie": {
                "command": launch[0],
                "args": launch[1:],
            }
        }
    }
    tf = tempfile.NamedTemporaryFile("w", suffix=".mcp.json", delete=False, encoding="utf-8")
    json.dump(cfg, tf)
    tf.close()
    return Path(tf.name)


def _check_success(text: str, needles: list[str]) -> bool:
    low = text.lower()
    return all(n.lower() in low or re.search(n, text, re.I) for n in needles)


def _parse_claude_json(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"result": raw, "parse_error": True}
    return data if isinstance(data, dict) else {"result": raw}


def _extract_metrics(payload: dict[str, Any], raw_stdout: str) -> dict[str, Any]:
    usage = payload.get("usage") or {}
    if not usage and isinstance(payload.get("message"), dict):
        usage = payload["message"].get("usage") or {}
    tool_calls = 0
    for key in ("tool_uses", "tool_use_blocks"):
        if isinstance(payload.get(key), list):
            tool_calls = len(payload[key])
    if not tool_calls:
        tool_calls = payload.get("num_tool_calls") or payload.get("tool_calls_count")
    if not tool_calls:
        tool_calls = raw_stdout.count('"type": "tool_use"') + raw_stdout.count('"type":"tool_use"')
    turns = payload.get("num_turns") or payload.get("turns")
    if not tool_calls and turns:
        tool_calls = max(int(turns) - 1, 0)  # each tool round trip adds one turn
    if turns is None and tool_calls:
        turns = tool_calls + 1
    text = (
        payload.get("result")
        or payload.get("output")
        or payload.get("text")
        or payload.get("content")
        or ""
    )
    if isinstance(text, list):
        parts = []
        for block in text:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        text = "\n".join(parts)
    return {
        "answer": str(text),
        "num_turns": turns,
        "tool_calls": int(tool_calls or 0),
        "input_tokens": int(usage.get("input_tokens") or usage.get("inputTokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or usage.get("outputTokens") or 0),
        "cache_read_tokens": int(usage.get("cache_read_input_tokens") or 0),
        "total_cost_usd": float(payload.get("total_cost_usd") or payload.get("costUsd") or 0.0),
        "cache_creation_tokens": int(usage.get("cache_creation_input_tokens") or 0),
        "model": payload.get("model") or payload.get("model_id") or (next(iter(payload.get("modelUsage") or {}), None)),
    }


def run_claude_task(
    *,
    arm: str,
    task_prompt: str,
    fixture: Path,
    model: str,
    dry_run: bool,
) -> dict[str, Any]:
    if dry_run:
        return {"dry_run": True, "arm": arm, "fixture": fixture.name, "prompt": task_prompt[:120]}

    scratch = Path(tempfile.mkdtemp(prefix="blondie-agent-"))
    mcp_path: Path | None = None
    cmd = [
        "claude",
        "-p",
        task_prompt,
        "--model",
        model,
        "--effort",
        "medium",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--permission-mode",
        "dontAsk",
        "--max-budget-usd",
        "1",
    ]
    if arm == "blondie":
        mcp_path = _mcp_config_file(fixture)
        cmd.extend(
            [
                "--strict-mcp-config",
                "--mcp-config",
                str(mcp_path),
                "--tools",
                "",
                "--allowed-tools",
                "mcp__blondie__*",
            ]
        )
    else:
        cmd.extend(["--tools", "Read,Grep,Glob", "--add-dir", str(fixture.resolve())])

    try:
        proc = subprocess.run(
            cmd,
            cwd=(fixture if arm != "blondie" else scratch),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=TIMEOUT_S,
        )
    finally:
        if mcp_path and mcp_path.is_file():
            mcp_path.unlink(missing_ok=True)

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    if proc.returncode != 0:
        try:
            pl = json.loads(stdout)
        except json.JSONDecodeError:
            pl = None
        if isinstance(pl, dict) and pl.get("terminal_reason") == "budget_exhausted":
            m = _extract_metrics(pl, stdout)
            mu = (pl.get("modelUsage") or {}).get(m.get("model") or "", {})
            m["input_tokens"] = int(mu.get("inputTokens", 0))
            m["output_tokens"] = int(mu.get("outputTokens", 0))
            m["cache_read_tokens"] = int(mu.get("cacheReadInputTokens", 0))
            m["cache_creation_tokens"] = int(mu.get("cacheCreationInputTokens", 0))
            m["terminal_reason"] = "budget_exhausted"
            m["returncode"] = proc.returncode
            return m
        return {
            "error": "claude_failed",
            "returncode": proc.returncode,
            "stderr": stderr[-2000:],
            "stdout": stdout[-2000:],
        }
    payload = _parse_claude_json(stdout)
    metrics = _extract_metrics(payload, stdout)
    metrics["returncode"] = 0
    return metrics


def results_path(for_date: str | None = None) -> Path:
    d = for_date or date.today().isoformat()
    return RESULTS_DIR / f"agent-{d}.json"


def load_existing_results(path: Path) -> dict[str, Any]:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "date": date.today().isoformat(),
        "runner": "claude-code-cli",
        "effort": "medium",
        "model_default": DEFAULT_MODEL,
        "tasks": [],
    }


def _task_done(results: dict[str, Any], task_id: str, arm: str) -> bool:
    for row in results.get("tasks") or []:
        if row.get("id") == task_id and row.get("arm") == arm and row.get("status") in ("ok", "fail"):
            return True
    return False


def append_result(path: Path, row: dict[str, Any], results: dict[str, Any]) -> None:
    results.setdefault("tasks", []).append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2), encoding="utf-8")


def run_agent_eval(
    *,
    dry_run: bool = False,
    limit: int | None = None,
    model: str | None = None,
    arms: tuple[str, ...] = ("blondie", "plain"),
) -> int:
    if not shutil.which("claude"):
        print("Claude Code CLI not found on PATH; skip agent eval.", file=sys.stderr)
        return 0

    model_id = model or __import__("os").environ.get("EVAL_MODEL", DEFAULT_MODEL)
    tasks = load_tasks()
    if limit is not None:
        tasks = tasks[:limit]

    out_path = results_path()
    results = load_existing_results(out_path)

    if dry_run:
        print(f"Agent eval dry-run: model={model_id}, tasks={len(tasks)}, arms={arms}")
        for t in tasks:
            fixture = FIXTURES_ROOT / t["project"]
            for arm in arms:
                print(f"  [{arm}] {t['id']} project={t['project']} fixture={fixture}")
        return 0

    for t in tasks:
        fixture = FIXTURES_ROOT / t["project"]
        prompt = t["prompt"].strip()
        for arm in arms:
            if _task_done(results, t["id"], arm):
                print(f"skip (done) {t['id']} arm={arm}")
                continue
            print(f"run {t['id']} arm={arm} ...", flush=True)
            metrics = run_claude_task(
                arm=arm,
                task_prompt=prompt,
                fixture=fixture,
                model=model_id,
                dry_run=False,
            )
            if metrics.get("error"):
                row = {"id": t["id"], "arm": arm, "status": "error", **metrics}
            else:
                ok = _check_success(metrics.get("answer", ""), t.get("success_contains") or [])
                row = {
                    "id": t["id"],
                    "arm": arm,
                    "status": "ok" if ok else "fail",
                    "success": ok,
                    **metrics,
                }
            append_result(out_path, row, results)

    _print_aggregate(results)
    return 0


def _print_aggregate(results: dict[str, Any]) -> None:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for row in results.get("tasks") or []:
        by_arm.setdefault(row.get("arm", "?"), []).append(row)
    for arm, rows in by_arm.items():
        ok = sum(1 for r in rows if r.get("success"))
        print(f"Arm {arm}: success {ok}/{len(rows)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Claude Code agent eval on fixtures.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--arm", choices=["blondie", "plain", "both"], default="both")
    args = parser.parse_args(argv)
    arms: tuple[str, ...]
    if args.arm == "both":
        arms = ("blondie", "plain")
    else:
        arms = (args.arm,)
    return run_agent_eval(dry_run=args.dry_run, limit=args.limit, model=args.model, arms=arms)


if __name__ == "__main__":
    raise SystemExit(main())