"""Replay fixed intent queries against real MCP searches and the same-pool lexical ablation.

Usage: python scripts/benchmark_intent_search.py --workspace ABS --out ABS
Use an immutable pre-feature source snapshot to avoid indexing benchmark labels or the prototype itself.
Output sizes are UTF-8 JSON bytes, not frontier-model token counts or measured task savings.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import json
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def key(hit: dict[str, Any]) -> tuple[str, int, str]:
    symbol = hit.get("symbol", hit)
    return (symbol["file_path"], symbol["range"]["start"]["line"], symbol["name"])


def metrics(hits: list[dict[str, Any]], gold: list[list[Any]]) -> dict[str, Any]:
    ranks = []
    for suffix, qualified, declaration_line in gold:
        found = next(
            (
                i + 1
                for i, hit in enumerate(hits)
                if hit.get("symbol", hit)["file_path"].replace("\\", "/").endswith(suffix)
                and hit.get("symbol", hit)["name"] == qualified.split(".")[-1]
                and hit.get("symbol", hit)["range"]["start"]["line"] == declaration_line
            ),
            None,
        )
        ranks.append(found)
    return {
        "recall_at_5": sum(r is not None and r <= 5 for r in ranks) / len(gold),
        "reciprocal_rank": 1 / min(r for r in ranks if r is not None and r <= 5)
        if any(r is not None and r <= 5 for r in ranks)
        else 0,
        "gold_ranks": ranks,
    }


def _declarations(
    node: ast.AST, parents: tuple[str, ...] = ()
) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            qualified = (*parents, child.name)
            yield ".".join(qualified), child
            yield from _declarations(child, qualified)
        else:
            yield from _declarations(child, parents)


def resolve_gold(workspace: Path, suffix: str, name: str) -> int:
    from python_refactor_mcp.tools.search.intent import declaration_name_token, decode_source

    matches = [f for f in workspace.rglob(Path(suffix).name) if f.as_posix().endswith(suffix)]
    if len(matches) != 1:
        raise ValueError(f"Expected one gold file for {suffix}; found {len(matches)}")
    text = decode_source(matches[0].read_bytes())
    definitions = [declaration for qualified, declaration in _declarations(ast.parse(text)) if qualified == name]
    if len(definitions) != 1:
        raise ValueError(f"Expected one declaration {name} in {suffix}; found {len(definitions)}")
    line, _, _ = declaration_name_token(text.split("\n"), definitions[0])
    return line


def _require_windows() -> None:
    # On Windows the retriever must still be imported from the requested source snapshot.
    if sys.platform != "win32":
        from python_refactor_mcp.tools.search.intent import require_intent_search_support

        require_intent_search_support()


async def benchmark(workspace: Path, out: Path, cases_file: Path, server_source: Path) -> None:
    _require_windows()
    # Both the ablation and child MCP must import the frozen implementation under test.
    sys.path.insert(0, str(server_source))
    from python_refactor_mcp.tools.search.intent import collect_candidates, require_intent_search_support

    require_intent_search_support()

    expected_source = (server_source / "python_refactor_mcp/tools/search/intent.py").resolve()
    if Path(collect_candidates.__code__.co_filename).resolve() != expected_source:
        raise RuntimeError("Benchmark imported a different retriever than the requested source snapshot")
    retriever_sha = hashlib.sha256(expected_source.read_bytes()).hexdigest()

    out.mkdir(parents=True, exist_ok=False)
    cases = json.loads(cases_file.read_text(encoding="utf-8"))
    # Validate every expected declaration before inference; never pass gold labels to the model.
    for case in cases["queries"]:
        for target in case["gold"]:
            suffix, name = target
            target.append(resolve_gold(workspace, suffix, name))
    repo = Path(__file__).resolve().parents[1]
    python = repo / ".venv/Scripts/python.exe"
    env = {
        **os.environ,
        "PYTHONPATH": str(server_source),
        "PYTHON_REFACTOR_MCP_TOOL_PROFILE": "analysis",
        "PYRIGHT_LANGSERVER": str(repo / ".venv/Scripts/pyright-langserver.exe"),
        "PYRIGHT_REQUEST_TIMEOUT_SECONDS": "30",
        "PATH": str(python.parent) + os.pathsep + os.environ["PATH"],
    }
    params = StdioServerParameters(
        command=str(python), args=["-m", "python_refactor_mcp", str(workspace)], cwd=str(repo), env=env
    )
    records = []
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        tools = await session.list_tools()
        assert "intent_search" in {t.name for t in tools.tools}

        async def call(name: str, query: str, **extra: object) -> dict[str, Any]:
            start = time.perf_counter()
            result = await session.call_tool(name, {"query": query, "root_path": str(workspace), **extra})
            record = {
                "tool": name,
                "query": query,
                "elapsed_ms": round((time.perf_counter() - start) * 1000),
                "wire_bytes": size(result.model_dump(mode="json")),
                "is_error": result.is_error,
                "payload": result.structured_content,
            }
            if result.is_error:
                record["error"] = " ".join(getattr(c, "text", "") for c in result.content)
            return record

        warmup = await call("search_symbols", "workspace", limit=5)
        (out / "warmup.json").write_text(json.dumps(warmup, indent=2), encoding="utf-8")
        for case in cases["queries"]:
            row = {"id": case["id"], "query": case["query"], "gold": case["gold"]}
            direct = await call("search_symbols", case["query"], limit=5)
            row["direct_name_query"] = direct
            calls = []
            merged: dict[tuple[str, int, str], dict[str, Any]] = {}
            for keyword in case["keywords"]:
                for tool in ("search_symbols", "project_search"):
                    response = await call(tool, keyword)
                    calls.append(response)
                    if response["is_error"]:
                        continue
                    data = response["payload"]
                    hits = data.get("items", data.get("result", [])) if isinstance(data, dict) else data
                    for hit in hits or []:
                        merged.setdefault(key(hit), hit)
            baseline = list(merged.values())
            lexical_start = time.perf_counter()
            snapshot = collect_candidates(workspace, case["query"])
            try:
                lexical_elapsed_ms = round((time.perf_counter() - lexical_start) * 1000)
                candidate_pool = [c.hit.model_dump(mode="json") for c in snapshot.candidates]
            finally:
                del snapshot
            lexical = candidate_pool[:5]
            row["keyword_search"] = {
                "calls": calls,
                "hits": baseline,
                "wire_bytes": sum(c["wire_bytes"] for c in calls),
                **metrics(baseline, case["gold"]),
            }
            row["keyword_capped_payload_bytes"] = size(baseline[:5])
            row["lexical_ablation"] = {
                "elapsed_ms": lexical_elapsed_ms,
                "hits": lexical,
                "payload_bytes": size(lexical),
                "candidate_pool_recall": metrics(candidate_pool, case["gold"])["gold_ranks"],
                **metrics(lexical, case["gold"]),
            }
            response = await call("intent_search", case["query"], limit=5)
            row["intent"] = response
            payload = response["payload"] or {}
            row["intent_metrics"] = {
                **metrics(payload.get("items", []), case["gold"]),
                "payload_bytes": size(payload),
                "model_status": payload.get("model_status"),
            }
            records.append(row)
            (out / (case["id"] + ".json")).write_text(json.dumps(row, indent=2), encoding="utf-8")
            print(case["id"], row["intent_metrics"], flush=True)
    summary = {
        "source_revision": cases["source_revision"],
        "retriever_sha256": retriever_sha,
        "queries_sha256": hashlib.sha256(cases_file.read_bytes()).hexdigest(),
        "queries": len(records),
        "records": records,
    }
    (out / "results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    _require_windows()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--server-source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    parser.add_argument(
        "--cases", type=Path, default=Path(__file__).resolve().parents[1] / "benchmarks/intent-search-queries.json"
    )
    args = parser.parse_args()
    if not args.workspace.is_absolute() or not args.out.is_absolute():
        parser.error("workspace and out must be absolute paths")
    asyncio.run(benchmark(args.workspace, args.out, args.cases, args.server_source))
