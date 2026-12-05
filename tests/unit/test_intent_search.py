"""Grounding, boundary, cancellation and fallback behavior for local intent search."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx2
import pytest

from python_refactor_mcp.errors import ToolInputError
from python_refactor_mcp.tools.search import intent


@pytest.fixture
def source(tmp_path: Path) -> Path:
    file = tmp_path / "routing.py"
    file.write_text(
        'def choose_project(request):\n    """Select a workspace for a request."""\n    return request.root\n\n'
        'def release_project(root):\n    """Release an idle project."""\n    return root\n',
        encoding="utf-8",
    )
    return file


def install_transport(monkeypatch, handler):
    original = httpx2.AsyncClient
    monkeypatch.setattr(
        intent.httpx2,
        "AsyncClient",
        lambda **kw: original(
            transport=httpx2.MockTransport(handler),
            **kw,
        ),
    )


def reply(request, ids):
    if request.url.path == "/api/tags":
        return httpx2.Response(200, json={"models": [{"name": intent.DEFAULT_MODEL}]})
    return httpx2.Response(
        200,
        json={
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 1000,
            "message": {"content": json.dumps({"ids": ids})},
        },
    )


def test_declarations_have_current_hash_and_name_ranges(source):
    result = intent.collect_candidates(source.parent, "select a workspace for request")
    assert result.scanned_files == 1 and result.indexed_symbols == 2
    top = result.candidates[0].hit
    assert top.symbol.name == "choose_project"
    assert top.symbol.range.start.line == 0 and top.symbol.range.start.character == 4
    assert len(top.source_sha256) == 64
    assert "Select a workspace" in top.excerpt


def test_candidate_pool_keeps_equally_relevant_files_instead_of_one_large_module(tmp_path):
    (tmp_path / "a_wrappers.py").write_text(
        "\n".join(f'def wrapper_{i}():\n    """Compare callable APIs."""\n    pass\n' for i in range(30)),
        encoding="utf-8",
    )
    (tmp_path / "z_impl.py").write_text(
        'def implementation():\n    """Compare callable APIs."""\n    pass\n', encoding="utf-8"
    )
    candidates = intent.collect_candidates(tmp_path, "compare callable APIs").candidates
    assert len(candidates) == intent.CANDIDATE_LIMIT
    assert any(c.hit.symbol.name == "implementation" for c in candidates)


def test_distinct_apis_in_one_file_are_not_discarded_by_diversification(tmp_path):
    names = ["alpha", "beta", "gamma", "delta", "epsilon"]
    (tmp_path / "a_implementation.py").write_text(
        "\n".join(f'def {name}():\n    """Compare callable APIs."""\n    pass\n' for name in names), encoding="utf-8"
    )
    for i in range(30):
        (tmp_path / f"z_other_{i}.py").write_text(
            'def other():\n    """Compare callable APIs."""\n    pass\n', encoding="utf-8"
        )
    result = intent.collect_candidates(tmp_path, "compare callable APIs")
    assert set(names).issubset(c.hit.symbol.name for c in result.candidates)


def test_long_implementation_keeps_its_short_api_description_searchable(tmp_path):
    body = "\n".join(f"    irrelevant_{i} = {i}" for i in range(1000))
    (tmp_path / "implementation.py").write_text(
        'def compare_versions():\n    """Compare callable API shapes."""\n' + body + "\n", encoding="utf-8"
    )
    (tmp_path / "wrappers.py").write_text(
        "\n".join(f'def helper_{i}():\n    """A callable API."""\n    pass\n' for i in range(30)), encoding="utf-8"
    )
    assert (
        intent.collect_candidates(tmp_path, "compared callable APIs").candidates[0].hit.symbol.name
        == "compare_versions"
    )


def test_excerpt_surfaces_body_evidence_after_a_long_header(tmp_path):
    lines = [
        "def combine():",
        '    """' + "An unrelated heading. " * 40 + '"""',
        "    merged_results = merge(provider_results)",
        "    return deduplicate(merged_results)",
    ]
    (tmp_path / "combine.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    hit = intent.collect_candidates(tmp_path, "merge provider results deduplicate").candidates[0].hit
    assert "deduplicate(merged_results)" in hit.excerpt
    assert hit.excerpt in "\n".join(lines[hit.excerpt_start_line :])


def test_production_scan_excludes_tests_and_dependencies(source):
    for directory in ("tests", ".venv"):
        folder = source.parent / directory
        folder.mkdir()
        (folder / "fake.py").write_text("def select_workspace(): pass", encoding="utf-8")
    assert intent.collect_candidates(source.parent, "workspace").scanned_files == 1


def test_production_test_named_module_is_not_mistaken_for_test_code(source):
    folder = source.parent / "src"
    folder.mkdir()
    (folder / "test_impact.py").write_text("def select_related_tests(): pass\n", encoding="utf-8")
    result = intent.collect_candidates(source.parent, "related tests")
    assert any(c.hit.symbol.name == "select_related_tests" for c in result.candidates)


def test_unparseable_file_is_visible(source):
    (source.parent / "broken.py").write_text("def broken(:", encoding="utf-8")
    result = intent.collect_candidates(source.parent, "workspace")
    assert result.failures[0].error_type == "SyntaxError"


def test_oversized_file_is_not_silently_scanned(source):
    (source.parent / "huge.py").write_bytes(b" " * (intent.MAX_FILE_BYTES + 1))
    assert intent.collect_candidates(source.parent, "workspace").failures[0].error_type == "FileTooLarge"


def test_outside_enumerated_file_is_never_read(source, tmp_path, monkeypatch):
    outside = tmp_path.parent / (tmp_path.name + "-outside.py")
    outside.write_text("def outside(): pass", encoding="utf-8")
    try:
        monkeypatch.setattr(intent, "python_files", lambda root: [outside])
        result = intent.collect_candidates(tmp_path, "outside")
        assert not result.candidates and result.failures[0].error_type == "WorkspaceBoundary"
    finally:
        outside.unlink()


def test_unicode_name_uses_utf16_range(tmp_path):
    (tmp_path / "unicode.py").write_text('def 𝕘():\n    """Transmit counter."""\n    return 1\n', encoding="utf-8")
    hit = intent.collect_candidates(tmp_path, "transmit counter").candidates[0].hit
    assert (hit.symbol.range.start.character, hit.symbol.range.end.character) == (4, 6)


def test_first_line_bom_is_counted_in_source_offsets(tmp_path):
    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbfdef transmit(): pass\n")
    hit = intent.collect_candidates(tmp_path, "transmit").candidates[0].hit
    assert hit.symbol.range.start.character == 5
    assert hit.symbol.range.end.character == 13


@pytest.mark.parametrize("prefix", ["def", "async def", "class"])
def test_name_after_explicit_line_continuation(tmp_path, prefix):
    text = prefix + " \\\n    transmit" + (": pass\n" if prefix == "class" else "(): pass\n")
    (tmp_path / "continued.py").write_text(text, encoding="utf-8")
    hit = intent.collect_candidates(tmp_path, "transmit").candidates[0].hit
    assert hit.symbol.range.start.line == 1
    assert hit.symbol.range.start.character == 4
    assert hit.symbol.range.end.character == 12


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1",
        "http://example.com",
        "http://127.0.0.1/x",
        "http://user:secret@localhost",
        "http://localhost?x=1",
        "http://localhost:bad",
        "http://[broken",
    ],
)
def test_nonlocal_or_ambiguous_configuration_rejected(monkeypatch, endpoint):
    monkeypatch.setenv("PYTHON_REFACTOR_MCP_OLLAMA_URL", endpoint)
    with pytest.raises(ToolInputError):
        intent.local_endpoint()


async def test_local_model_orders_only_real_candidates(source, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return reply(request, ["1", "0"])

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(source.parent, "project request", 2)
    assert result.model_status == "ranked" and len(result.items) == 2
    assert {x.symbol.name for x in result.items} == {"choose_project", "release_project"}
    body = json.loads(requests[-1].content)
    assert body["model"] == "qwen3.5:9b" and body["think"] is False
    assert body["format"]["properties"]["ids"]["items"]["enum"] == ["0", "1"]
    assert "tools" not in body


@pytest.mark.parametrize("ids", [["99"], ["0", "0"], [0], ["0", "1", "2"]])
async def test_invalid_ids_produce_explicit_lexical_fallback(source, monkeypatch, ids):
    install_transport(monkeypatch, lambda request: reply(request, ids))
    result = await intent.intent_search(source.parent, "select workspace request", 2)
    assert result.model_status == "invalid_response"
    assert result.items[0].symbol.name == "choose_project"


async def test_unavailable_server_is_not_reported_as_model_success(source, monkeypatch):
    def handler(request):
        raise httpx2.ConnectError("fixture offline")

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(source.parent, "select workspace request", 2)
    assert result.model_status == "unavailable" and result.items


async def test_cloud_model_not_called(source, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx2.Response(200, json={"models": [{"name": intent.DEFAULT_MODEL, "remote_host": "cloud"}]})

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(source.parent, "workspace request", 2)
    assert result.model_status == "unavailable" and calls == ["/api/tags"]


@pytest.mark.parametrize("replacement", ["changed", "oversized", "deleted"])
async def test_mutated_source_invalidates_model_results(source, monkeypatch, replacement):
    def handler(request):
        if request.url.path == "/api/chat":
            if replacement == "deleted":
                source.unlink()
            else:
                source.write_bytes(
                    b" " * (intent.MAX_FILE_BYTES + 1) if replacement == "oversized" else b"def replacement(): pass"
                )
        return reply(request, ["0"])

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(source.parent, "workspace request", 2)
    assert result.model_status == "source_changed" and not result.items


async def test_no_candidate_does_not_call_model(source, monkeypatch):
    def forbidden(request):
        pytest.fail("Model must not be called without candidates")

    install_transport(monkeypatch, forbidden)
    result = await intent.intent_search(source.parent, "zqxnonexistent", 5)
    assert result.model_status == "not_needed" and not result.items


async def test_model_can_report_no_relevant_candidates(source, monkeypatch):
    install_transport(monkeypatch, lambda request: reply(request, []))
    result = await intent.intent_search(source.parent, "workspace request", 2)
    assert result.model_status == "ranked" and not result.items


async def test_cancellation_propagates(source, monkeypatch):
    entered = asyncio.Event()

    async def handler(request):
        entered.set()
        await asyncio.Future()

    install_transport(monkeypatch, handler)
    task = asyncio.create_task(intent.intent_search(source.parent, "workspace request", 2))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("payload", [[], {"models": [1]}, {"models": "bad"}])
async def test_malformed_inventory_is_explicit_fallback(source, monkeypatch, payload):
    install_transport(monkeypatch, lambda request: httpx2.Response(200, json=payload))
    result = await intent.intent_search(source.parent, "workspace request", 2)
    assert result.model_status == "invalid_response" and result.items


@pytest.mark.parametrize(
    "payload",
    [
        {"done": True, "done_reason": "length"},
        {"done": True, "done_reason": "stop", "prompt_eval_count": 8190},
        {"done": True, "done_reason": "stop", "prompt_eval_count": True},
        {"done": True, "done_reason": "stop", "prompt_eval_count": 1000, "message": {"content": "bad json"}},
    ],
)
async def test_incomplete_or_invalid_generation_is_explicit_fallback(source, monkeypatch, payload):
    def handler(request):
        return reply(request, []) if request.url.path == "/api/tags" else httpx2.Response(200, json=payload)

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(source.parent, "workspace request", 2)
    assert result.model_status == "invalid_response" and result.items


@pytest.mark.parametrize("query,limit", [(" ", 5), ("x" * 501, 5), ("workspace", 0), ("workspace", 11)])
async def test_invalid_input_is_actionable(source, query, limit):
    with pytest.raises(ToolInputError):
        await intent.intent_search(source.parent, query, limit)
