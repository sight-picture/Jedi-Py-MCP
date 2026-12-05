"""Exercise the registered intent-search contract without requiring a GPU or model."""

from pathlib import Path

import pytest
from mcp import ClientSession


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
