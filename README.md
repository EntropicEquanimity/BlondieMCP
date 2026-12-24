# BlondieMCP

<!-- mcp-name: io.github.EntropicEquanimity/blondie-mcp -->

A read-only [MCP](https://modelcontextprotocol.io) server that lets an AI agent understand a Unity project by reading its files directly. **No Unity Editor needed**, so it also runs in CI and on machines without Unity.

Raw Unity YAML is huge and full of numeric fileIDs and GUIDs. BlondieMCP answers questions about scenes, prefabs, ScriptableObjects and asset references in a compact form, with references resolved to asset paths and object names.

```
PlacedTower [MISSING(00000000deadbeef00000000deadbeef), TowerController]
  TowerController.accentMaterial -> MISSING(11111111111111111111111111111111)
```

[![BlondieMCP MCP server](https://mcprush.com/badge/blondiemcp/card.svg)](https://mcprush.com/to/blondiemcp?ref=badge)

## How it differs from Editor-based Unity MCP servers

| | Editor-based servers | BlondieMCP |
|---|---|---|
| Needs Unity running | yes | **no** |
| Works in CI / headless / no licence | no | **yes** |
| Can change the project | yes | **no, read-only** |
| Sees runtime / Editor-only state | yes | no, only serialized files |
| Project-wide queries (references, missing scripts) | via Editor APIs | direct file scan, cached GUID map |

Use an Editor-based server when you need to *drive* Unity. Use BlondieMCP when you need to *understand* a project cheaply and safely.

## Tools

| Tool | Answers |
|---|---|
| `project_overview` | Unity version, packages, build scenes, asset counts by type |
| `find_assets` | Assets by name pattern, type or folder |
| `scene_tree` | GameObject hierarchy with component names (depth / path filter) |
| `object_detail` | One GameObject's components and fields, references resolved |
| `prefab_info` | Prefab contents, variant source, nested prefabs, where it is used |
| `scriptable_object` | A ScriptableObject's fields, references resolved |
| `find_references` | Everything that references an asset (path or GUID) |
| `missing_references` | Missing scripts and broken references, project or one scene |
| `script_usage` | Where a MonoBehaviour / ScriptableObject class is used |

Every answer is size-capped (`max_chars`, default 6000) and ends with a `more_available` note when cut. Binary-serialized assets are reported as unsupported.

## Unity versions

Tested on public and private projects from Unity 2022.3 LTS to 6000.7, and it still reads older ones (2019.4 and up were checked). Coverage of 6000.4 and 6000.6 is thin. Only text serialization is supported.

## Setup

You need [uv](https://docs.astral.sh/uv/) (it fetches Python and the package for you). Then, from inside your Unity project folder:

```powershell
claude mcp add blondie -- uvx blondie-mcp
```

That is the whole setup. The server finds the Unity project on its own: it uses the folder your agent was started in (or the nearest parent with `Assets/` and `ProjectSettings/`). Add `--scope project` to write a `.mcp.json` you can commit, so your team gets it with no setup:

```json
{
  "mcpServers": {
    "blondie": { "command": "uvx", "args": ["blondie-mcp"] }
  }
}
```

**Claude Desktop, or any client that does not start inside the project:** give the path explicitly.

```json
{
  "mcpServers": {
    "blondie": {
      "command": "uvx",
      "args": ["blondie-mcp", "--project", "D:\\path\\to\\UnityProject"]
    }
  }
}
```

The project is chosen in this order: `--project`, then the `BLONDIE_PROJECT` environment variable, then the working directory.

**Something not working?** Run `uvx --from blondie-mcp blondie doctor` inside the project. It checks Python, uv and project detection, then prints the exact config to paste.

**If `uvx` fails on Windows** (for example `Failed to install pywin32 ... being used by another process`), install it once as a persistent tool and point your client at that executable:

```powershell
uv tool install blondie-mcp
claude mcp add blondie -- "$env:USERPROFILE\.local\bin\blondie-mcp.exe"
```

If uv picks a Python that is too old, add `--python 3.14` (any version you have, 3.10 or newer). The server can take 10 to 15 seconds to start on its first run, so a client with a short connection timeout may need a retry. Update with `uv tool upgrade blondie-mcp`. A CLI with the same tools is included: `blondie scene_tree Assets/Scenes/Main.unity`.

## Safety

- **Read-only.** The server never writes to the project, runs no subprocesses and makes no network calls.
- **Folder-scoped.** Every path is resolved and must stay inside the project folder; `..`, absolute paths outside it and symlinks/junctions that escape are refused.
- **Contents are data.** Names and strings found in assets are returned as plain, truncated strings and are never acted on as instructions. (A hostile asset can still contain text that looks like an instruction; treat tool output as untrusted data on the client side too.)
- One exception to folder scope: for `file:` packages listed in `Packages/manifest.json`, `.meta` files (GUIDs only) are read from the package folder, so their scripts are not reported as missing. The folder must contain a `package.json`; nothing else in it is opened.
- Only `Assets/`, `Packages/`, those `file:` packages and `Library/PackageCache` metadata are indexed. The rest of `Library/` is ignored.

## Evals

One command runs the offline evals from a repo checkout: `python -m evals.run` (install with `uv pip install -e ".[evals,dev]"`). The evals are not part of the PyPI package. Raw results are in [`evals/results/`](evals/results). Every result file records date, model ids, tokenizer and sample size.

### Token savings and accuracy (fixtures, 2026-12-18)

30 questions on two hand-built fixture projects. Savings compare the tool answer with the raw files an agent would otherwise read in full. Tokens are counted with tiktoken `cl100k_base`, a proxy, not the model's own tokenizer.

| Metric | Result |
|---|---|
| Accuracy (hand-checked expected answers, exact match) | **30 / 30 (100%)** |
| Median token savings | **10.1x** |
| Total token savings | **17.8x** |

### Real projects (2026-12-18, results only, no project files committed)

9 generic questions per project (overview, scene tree, object detail, prefab, ScriptableObject, references, missing references, script usage). Questions with no defined raw-file baseline are left out of the ratio.

| Project | Indexed assets | Questions | Tool tokens | Raw-file tokens | Savings |
|---|---|---|---|---|---|
| Modular Chess (Unity 6, 2D) | 559 | 9 | 17,150 | 317,526 | **18.5x** |
| Simple Platformer (Unity 6, 2D) | 1,018 | 9 | 6,712 | 893,690 | **133.1x** |

### Agent task success (15 scripted tasks, fixtures)

Same agent, same 15 tasks, two arms: BlondieMCP tools only, or plain file tools only (Read / Grep / Glob). Runner: headless Claude Code CLI, model `claude-opus-5-5`, medium effort, 2026-12-18, $1 budget cap per task. One run per task (n = 15 per arm), so treat small differences as noise.

| Arm | Success | Tool calls | Output tokens | Cost (list price) |
|---|---|---|---|---|
| BlondieMCP | 15 / 15 | 27 | 4,467 | $0.99 |
| Plain file tools | 15 / 15 | 41 | 8,216 | $4.44 |

Both arms solve every task on these small fixtures; the difference is effort: BlondieMCP needs about a third fewer tool calls and roughly a fifth of the cost. On a real-size project the gap should be larger, since the plain arm must read much bigger files (see the real-project table), but that is not yet measured end to end.

## Development

```powershell
uv venv; uv pip install -e ".[dev,evals]"
python -m pytest -q
python -m evals.run
```

Design notes are in [docs/SPEC.md](docs/SPEC.md). Fixture projects and their deliberate quirks (missing script, broken GUID, variant, nested prefab, binary asset) are listed in [tests/fixtures/README.md](tests/fixtures/README.md).

## Limitations

- Only text-serialized assets are parsed; binary ones are reported as unsupported.
- Reads serialized state only: no runtime values, no Editor-only state, no script source analysis beyond class names.
- Files over 20 MB are not parsed.
- Junctions and symlinks that lead outside the project are not read, so assets behind them show as missing (the output says so).

## License

MIT
