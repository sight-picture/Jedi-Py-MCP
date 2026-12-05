"""Exercise the registered intent-search contract without requiring a GPU or model."""

import hashlib
import socket
from pathlib import Path

import pytest
from mcp import ClientSession


@pytest.fixture(autouse=True)
def offline_local_model(monkeypatch):
    # Keep the socket bound for this fixture's lifetime without accepting requests.
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        monkeypatch.setenv("PYTHON_REFACTOR_MCP_OLLAMA_URL", f"http://127.0.0.1:{reservation.getsockname()[1]}")
        monkeypatch.setenv("PYTHON_REFACTOR_MCP_INTENT_MODEL", "qwen3.5:9b")
        yield


@pytest.mark.parametrize("mcp_session", ["refactoring", "analysis"], indirect=True)
async def test_intent_search_empty_candidate_set_over_stdio(mcp_session: ClientSession, sample_workspace: Path):
    result = await mcp_session.call_tool(
        "intent_search", {"query": "zqxnonexistent", "root_path": str(sample_workspace), "limit": 3}
    )
    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert payload["items"] == [] and payload["model_status"] == "not_needed"
    assert payload["scanned_files"] > 0 and payload["indexed_symbols"] > 0
    assert payload["inference_ms"] == 0


@pytest.mark.parametrize("mcp_session", ["refactoring", "analysis"], indirect=True)
async def test_intent_search_returns_grounded_lexical_result_over_stdio(
    mcp_session: ClientSession, sample_workspace: Path
):
    raw = b'def zebra_manifest():\n    """Collect a zebra manifest."""\n    return 1\n'
    file = sample_workspace / "catalog.py"
    file.write_bytes(raw)
    result = await mcp_session.call_tool(
        "intent_search", {"query": "zebra manifest", "root_path": str(sample_workspace), "limit": 1}
    )
    assert result.is_error is not True
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert payload["model_status"] == "unavailable"
    (hit,) = payload["items"]
    assert hit["symbol"]["name"] == "zebra_manifest"
    assert Path(hit["symbol"]["file_path"]) == file
    assert hit["symbol"]["range"]["start"] == {"line": 0, "character": 4}
    assert hit["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert hit["excerpt_start_line"] == 0 and "Collect a zebra manifest" in hit["excerpt"]
