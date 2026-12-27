# Setup and Installation

## Requirements

- Python 3.14+
- Windows-first workflow with PowerShell examples
- A Python environment that has the `pyright` package installed so `pyright-langserver` is available on PATH

## Installation

Install the server from source:

```powershell
python -m pip install .
```

Install with development tools:

```powershell
python -m pip install -e ".[dev]"
```

Install with build tooling:

```powershell
python -m pip install -e ".[build]"
```

Install the exact locked development environment (this is what CI does, and it is the
reproducible option — it resolves every dependency from `uv.lock` rather than re-resolving,
so your environment matches the one the merge gate validates against). Requires
[uv](https://docs.astral.sh/uv/); it creates and populates `.venv` for you:

```powershell
uv sync --locked --all-extras
```

The `pyright` dependency (declared in `pyproject.toml`) installs the `pyright-langserver` executable used by the server.

## Experimental intent search

Both tool profiles advertise `intent_search`. It runs on Windows with ordinary
local NTFS or ReFS workspaces. Other hosts return `INTENT_SEARCH_UNSUPPORTED`.
The tool scans Python declarations and can ask a separate, locally running
Ollama process to rank up to 24 candidates. Installing and starting Ollama is
optional. Search can use lexical ordering without it.

Use the already installed `qwen3.5:9b`, or select another installed local model
with `PYTHON_REFACTOR_MCP_INTENT_MODEL` in the MCP server's environment. The
default endpoint is `http://127.0.0.1:11434`; `PYTHON_REFACTOR_MCP_OLLAMA_URL` may
select another loopback HTTP origin. The alias `localhost` connects to
`127.0.0.1`. For an IPv6-only listener, specify `http://[::1]:11434` or its
configured port. The tool checks the local model inventory for a matching
non-cloud entry before sending excerpts.

Call `intent_search` with a natural-language `query`, the absolute workspace
`root_path`, and an optional `limit` from 1 to 10 (default 5). Check `model_status`:
`ranked` means inference succeeded; `unavailable` or `invalid_response` means
the result uses lexical ordering. `not_needed` means no candidates were found;
`source_changed` means that the selected source bytes or identity could no
longer be verified, so the tool cleared the results. Inspect `scan_failures`
for skipped directories and files.

Results contain source locations, hashes and excerpts, rather than generated
code. Test directories (`test/`, `tests/`), `conftest.py`, dependency and build
directories are excluded; a module named `test_impact.py` outside a test
directory remains eligible. The scan rejects reparse points, files with multiple
hard links, and files larger than 1 MiB. It independently verifies the selected
workspace and file identities and source hashes after ranking.
Retrieval is advisory: the model cannot recover declarations outside the
lexical candidate pool. Use semantic reference tools before editing.

Body excerpts are selected for query relevance; `excerpt_start_line` is zero-based.
`declaration_excerpt` retains the beginning of the declaration separately. Symbol
ranges continue to identify the declaration name, rather than the body excerpt.

## Executable Build

Build a Windows executable with PyInstaller:

```powershell
.\scripts\build.ps1
```

From Command Prompt (or when you prefer a batch entry point):

```bat
.\build.bat
```

Optional flags:

- `-OneFile` builds a single executable instead of a directory bundle.
- `-Clean` removes previous `build/`, `dist/`, and spec outputs before packaging.

The packaged executable contains the Python MCP server only. It does not bundle Node.js or a separate Pyright runtime. Users still need the `pyright` Python package installed so `pyright-langserver` can be resolved at runtime.

Using `just` recipes:

```powershell
just build            # PyInstaller directory bundle
just build-release    # via scripts/build.ps1
just build-onefile    # single-file executable
```

## Validation And Local CI

Use the task runner when you want the supported command surface:

```powershell
just validate   # changelog + lint + converter format + pyright + unit/contract tests
just ci         # mirrors .github/workflows/ci.yml
just --list     # show all available recipes
```

Direct commands:

- `python -m ruff check .` validates lint cleanliness.
- `python -m pyright .` validates the Pyright lane used by CI.
- `python -m mypy .` validates the strict mypy lane used by CI.
- `python -m pytest tests/unit/ tests/contract/ -v -n logical --maxprocesses=8` runs the unit + contract suite.
- `.\scripts\test-integration.ps1` runs the integration suite against the supported test harness.

## Configuration

The workspace-root argument is optional and meant for single-project
registrations only. When supplied, that workspace is pre-warmed (its backends
start) during server startup, but it is not selected: a tool call that names no
file fails with `[AMBIGUOUS_WORKSPACE]` until a path-bearing call, or an
absolute `root_path` argument (`directory` on the four scan tools), selects
that root. A user-scope registration
shared by several repositories should omit the argument; the server then starts
cold and discovers a project root from each path-bearing tool request. A UNC
or device-namespace workspace root (`\\server\share\...`) is refused at startup;
map the share to a drive letter (see
[ADR 0011](adr/0011-reject-unc-and-device-paths.md)).

Tools that can be called without a file path (for example `search_symbols`,
`fix_module_names`, `undo_refactoring`) accept an absolute `root_path` that
selects the workspace. With no `root_path`, such a call resolves only to the
sole workspace a path-bearing call already selected; with several live
workspaces, or only the pre-warmed one, it is rejected and the error lists the
live roots. `get_workspace_diagnostics`, `get_symbol_outline`,
`dead_code_detection` and `unused_symbol_sweep` scan a directory and take it as
`directory` (it scopes the scan and selects the workspace containing it);
they reject `root_path`. See
[ADR 0007](adr/0007-explicit-workspace-selection.md) and
[ADR 0012](adr/0012-scan-directory-parameter.md).

Python interpreter discovery order:

1. `.venv`
2. `venv`
3. Poetry virtualenv path from `pyproject.toml`
4. `VIRTUAL_ENV`
5. System `python3`
6. System `python`

Other runtime discovery:

- `pyrightconfig.json` is detected from the workspace root.
- `PYRIGHT_LANGSERVER` can override the default `pyright-langserver` executable.
- `PYTHON_REFACTOR_MCP_TOOL_PROFILE` selects `refactoring` (default) or the read-only `analysis` surface. Unknown values fail startup.
- `MAX_WORKSPACES` sets the positive-integer workspace cache limit (default `3`). Invalid values fail startup with a configuration error. An evicted workspace that still serves a request keeps running until that request ends, so loaded workspaces may briefly exceed the limit.
- Rope preferences come from rope's defaults, the user-level `pytool.toml` (`[tool.rope]`) and server defaults in `config.py`. Project rope settings (`.ropeproject/config.py`, `[tool.rope]` in `pyproject.toml`) are ignored, and `.ropeproject/` is neither read nor created. Undo/redo history lasts only while the workspace stays loaded: a restart or eviction past `MAX_WORKSPACES` loses it. See [ADR 0022](adr/0022-rope-ignores-workspace-configuration.md).
- Rope runs no version-control program: moved, created and removed files are not staged. Run `git add -A` (or the equivalent) yourself. See [ADR 0023](adr/0023-rope-moves-never-overwrite.md).

For an analysis-only PowerShell session:

```powershell
$env:PYTHON_REFACTOR_MCP_TOOL_PROFILE = "analysis"
python -P -m python_refactor_mcp C:\path\to\python\project
```

MCP clients that support per-server environment values can set the same key in
their server configuration instead of changing the parent shell environment.

## MCP Client Configuration

MCP clients usually start the server with your workspace as its working
directory. Launch it with `python -P -m python_refactor_mcp` or the
`python-refactor-mcp` console script, so that files in the workspace are not
imported as Python modules. The server also removes the working directory from
its import path, but that cannot stop a `python_refactor_mcp` folder in the
workspace from being imported by a plain `python -m` launch. In addition:

- Keep `PYTHONPATH` free of empty entries. A leading, trailing, or doubled
  separator means "the current directory".
- Keep `.` out of `PATH`.
- On Windows, give the client the full path to the interpreter or executable,
  because a bare `python` can be resolved from the working directory.

### VS Code Copilot

```json
{
  "mcpServers": {
    "python-refactor": {
      "command": "python",
      "args": ["-P", "-m", "python_refactor_mcp", "C:/path/to/python/project"]
    }
  }
}
```

### Claude Desktop

```json
{
  "mcpServers": {
    "python-refactor": {
      "command": "python",
      "args": ["-P", "-m", "python_refactor_mcp", "C:/path/to/python/project"]
    }
  }
}
```

### Packaged Executable

```json
{
  "mcpServers": {
    "python-refactor": {
      "command": "C:/path/to/dist/python-refactor-mcp/python-refactor-mcp.exe",
      "args": ["C:/path/to/python/project"]
    }
  }
}
```

## Troubleshooting

### `pyright-langserver` not found

- Install the `pyright` package in the same environment as the server.
- Verify `python -m pyright --version` succeeds.
- Set `PYRIGHT_LANGSERVER` if the executable is in a non-standard location.

### Virtual environment not detected

- Pass the intended workspace root, not a nested source directory.
- Confirm the venv is named `.venv` or `venv`, or expose it via `VIRTUAL_ENV`.
- If using Poetry, ensure the configured virtualenv path is present in `pyproject.toml`.

### Build script fails

- Install build dependencies with `python -m pip install -e ".[build]"`.
- Run the script from PowerShell.
- Use `-Clean` to remove stale PyInstaller artifacts.

### Refactoring applies edits but diagnostics remain

- Inspect the returned `diagnostics_after` field in the refactor result.
- Validate the target project with Pyright directly to confirm whether the issue is pre-existing.
