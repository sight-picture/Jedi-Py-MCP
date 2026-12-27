# Usage

## Running the server

Start the stdio server against an absolute workspace path:

```powershell
python -P -m python_refactor_mcp C:/work/demo
```

The default `refactoring` profile combines mutating tools with inspection and recovery tools. Set `PYTHON_REFACTOR_MCP_TOOL_PROFILE=analysis` before startup to advertise the read-only surface.

Check the version with `python -P -m python_refactor_mcp --version`. The equivalent runner command is `just run C:/work/demo`; see the tracked path-quoting limitation `runner-operand-preservation` in [the backlog](../ai_docs/backlog.md) before passing a path containing spaces.

## Usage examples

Replace `C:/work/demo` with your absolute workspace path in every call. Positions use zero-based LSP line and character offsets; recalculate them whenever the source changes.

For the first two examples, create `example.py` in that workspace:

```python
def greet(name):
    return f"Hello, {name}"

print(greet("Ada"))
```

### Find references

Find uses of `greet` by pointing at its definition name:

```json
{
  "tool": "find_references",
  "arguments": {
    "file_path": "C:/work/demo/example.py",
    "line": 0,
    "character": 4,
    "include_context": true
  }
}
```

The `ReferenceResult` contains resolved locations and optional context; `source` identifies the backend. Empty results can be valid, so check the selected symbol and backend health before interpreting them.

### Preview a rename

```json
{
  "tool": "rename_symbol",
  "arguments": {
    "file_path": "C:/work/demo/example.py",
    "line": 0,
    "character": 4,
    "new_name": "welcome",
    "apply": false
  }
}
```

The `RefactorResult` has `applied=false`, proposed `edits` and a `files_affected` list of paths. Review the edits with `diff_preview`, then repeat the call with `apply=true` to write them.

### Detect dead code

```json
{
  "tool": "dead_code_detection",
  "arguments": {
    "file_path": "C:/work/demo/example.py"
  }
}
```

The `PaginatedDeadCode` result contains `items`, `total_count`, `offset`, `truncated` and `scan_failures`. Each item has a source range and confidence; candidates are advisory and exported symbols are not categorically excluded.

### Organize imports

```json
{
  "tool": "organize_imports",
  "arguments": {
    "file_path": "C:/work/demo/example.py",
    "apply": true
  }
}
```

The result reports applied edits, which may be empty when no imports need changing. `diagnostics_after` contains post-change diagnostics when available; `null` means unavailable and an empty list means none were reported.

### Handle a missing file

```json
{
  "tool": "get_diagnostics",
  "arguments": {
    "file_path": "C:/work/demo/nonexistent/module.py"
  }
}
```

For a missing file inside the workspace, expect a tool error (`isError: true`) describing the missing file. A relative path fails earlier with invalid input, so use the absolute path when testing missing-file handling.

## Architecture

```text
MCP client -> stdio server
                |-> analysis -> Pyright language server
                |-> fallback analysis -> Jedi
                |-> refactoring -> Rope / LibCST
                |-> composite workflows -> backend coordination
```

Tools exposing `apply` default to preview; `apply=true` writes their changes. Transactions, history/change-stack operations and stub generation act immediately under their individual contracts; see [the tool reference](tool-reference.md).
