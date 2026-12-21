# Publishing guide

How BlondieMCP is released: PyPI through GitHub Actions Trusted Publishing (no stored token), then a listing in the
official MCP Registry. Written for Windows / PowerShell. Nothing here needs a PyPI token.

Names used below: GitHub repo `EntropicEquanimity/BlondieMCP`, PyPI project `blondie-mcp`, registry name
`io.github.EntropicEquanimity/blondie-mcp`.

## How the pieces fit

```
version bump (PR) -> tag vX.Y.Z -> GitHub Actions: test -> build -> PyPI (OIDC) -> MCP Registry (OIDC)
```

- The PyPI README (the package description) must contain `<!-- mcp-name: io.github.EntropicEquanimity/blondie-mcp -->`.
  The registry reads it from PyPI to prove you own the package. It is already at the top of `README.md`.
- `server.json` describes the server to the registry. Its `version` fields must match the PyPI version.
- A version on PyPI can never be reused or edited. If a release is wrong, ship the next patch version.

## One-time setup

### 1. PyPI account
1. Register at https://pypi.org and verify your email.
2. Turn on two-factor authentication (Account settings). PyPI requires it for publishing. Save the recovery codes.

### 2. Trusted Publisher on PyPI
PyPI will accept uploads from one specific GitHub workflow instead of a token.
1. Open https://pypi.org/manage/project/blondie-mcp/settings/publishing/ (project page -> Manage -> Publishing).
2. Add a GitHub publisher with exactly:
   - Owner: `EntropicEquanimity`
   - Repository: `BlondieMCP`
   - Workflow name: `publish.yml`
   - Environment name: `pypi`
3. Save. The values must match the repo exactly (case matters). A mismatch shows up as a 403 in the publish job.

For a brand-new project name, use "Add a new pending publisher" on https://pypi.org/manage/account/publishing/ instead.

### 3. GitHub environment
In the repo: Settings -> Environments -> New environment -> name it `pypi`. Optional but recommended: tick
"Required reviewers" and add yourself, so each release waits for your approval on the Actions page.

### 4. Workflow
`.github/workflows/publish.yml` already exists. It runs the tests on every pull request. On a tag `v*` it also checks
the tag equals the version in `pyproject.toml`, builds, and publishes with `uv publish --trusted-publishing always`.

### 5. MCP Registry tool
Install `mcp-publisher` somewhere that is **not** the repo (a stray `mcp-publisher.exe` in the repo would get committed):

```powershell
New-Item -ItemType Directory -Force D:\Tools | Out-Null
cd D:\Tools
Invoke-WebRequest -Uri "https://github.com/modelcontextprotocol/registry/releases/latest/download/mcp-publisher_windows_amd64.tar.gz" -OutFile mcp-publisher.tar.gz
tar xf mcp-publisher.tar.gz mcp-publisher.exe
Remove-Item mcp-publisher.tar.gz
.\mcp-publisher.exe --help
```

Optionally add `D:\Tools` to your PATH so you can type `mcp-publisher` from anywhere. Use `arm64` instead of `amd64` on
ARM machines. `cd` first: the file is saved in whatever folder PowerShell is in when you run the download.

Sign in once (opens a device code you approve in the browser, with the GitHub account that owns the repo):

```powershell
D:\Tools\mcp-publisher.exe login github
```

The login is saved in `%USERPROFILE%\.config\mcp-publisher\token.json` and expires, so repeat it if publishing says
you are unauthorized. Do not commit or share that file.

## Releasing a new version

1. **Branch** off an up-to-date `main`: `git switch main; git pull origin main; git switch -c release/0.1.2`.
2. **Bump the version** in all four places:
   - `pyproject.toml` -> `version`
   - `src/blondie_mcp/__init__.py` -> `__version__`
   - `server.json` -> top-level `version`
   - `server.json` -> `packages[0].version`
3. Run the tests: `.\.venv\Scripts\python -m pytest -q`.
4. **Open a PR and merge it.** CI runs the tests on the PR.
5. **Tag the merged commit and push the tag.** The tag must point at a commit that already contains the workflow file
   and the new version:
   ```powershell
   git switch main; git pull origin main
   git tag v0.1.2
   git push origin v0.1.2
   ```
6. Watch the run (`gh run watch`, or the Actions tab). Approve the `pypi` environment if you added a reviewer.
7. Check https://pypi.org/project/blondie-mcp/ shows the new version.
8. **The registry publishes by itself.** The `registry` job signs in with GitHub Actions OIDC (no token, no login) and
   publishes `server.json`. To redo only that step, run the workflow by hand from `main`:
   ```powershell
   gh workflow run publish.yml --ref main
   ```
   The manual `mcp-publisher login github` flow above is only a fallback. To upgrade the pinned publisher, change
   `MCP_PUBLISHER_VERSION` in `.github/workflows/publish.yml`.
9. Verify the listing:
   ```powershell
   curl "https://registry.modelcontextprotocol.io/v0/servers?search=blondie"
   ```
10. Smoke test from PyPI in a clean environment:
    ```powershell
    uvx blondie-mcp --help
    uvx --from blondie-mcp blondie project_overview --project D:\path\to\UnityProject
    ```

## Troubleshooting (all of these happened once)

| Symptom | Cause | Fix |
|---|---|---|
| No workflow run after pushing a tag | The tag points at a commit from before the workflow existed | Move the tag: `git tag -f vX.Y.Z; git push --force origin vX.Y.Z` (only if that version is not on PyPI yet) |
| `test` job fails: `No module named 'tiktoken'` | CI did not install the eval extra | Install `".[dev,evals]"` (already in the workflow) |
| Tests pass on Windows, fail on Linux | Windows-only path handling in code | Use `pathlib` and forward slashes; CI on Linux catches this |
| `publish` job: 403 / "invalid-publisher" | Trusted Publisher fields do not match | Re-check owner, repo, `publish.yml`, environment `pypi` on PyPI |
| `publish` waits forever | The `pypi` environment needs your approval | Approve it on the run page |
| `uv publish` fails locally with 403 | You used a wrong, expired or TestPyPI token | Do not publish locally; push a tag instead |
| `mcp-publisher.exe` "not recognized" | It was downloaded into the folder you were in, not where you looked | `Get-ChildItem -Recurse -Filter mcp-publisher.exe` from where you ran the download, then move it to `D:\Tools` |
| Registry: "package validation failed" / ownership | The PyPI description lacks the `mcp-name` line, or the version in `server.json` is not on PyPI yet | Release to PyPI first; check the line is in the README of that exact version |
| Registry: unauthorized | Login expired | `mcp-publisher login github` again |
| `claude mcp add` entry fails to connect | A `--project` path is a placeholder or wrong, or the agent did not start inside the project | Run `blondie doctor` in the project; `claude mcp remove blondie`, then re-add without `--project` (or with a real path) |
| `The '<' operator is reserved` in PowerShell | A `<placeholder>` was pasted literally | Replace the whole placeholder, including the angle brackets |

## Safety checklist before any release
- No tokens, `.env` files or `token.json` in the repo (`git status` before every commit).
- Results in `evals/results/` contain only aggregate numbers, never project file contents or personal paths.
- The old account-wide PyPI token, if you made one, is deleted at https://pypi.org/manage/account/#api-tokens.
