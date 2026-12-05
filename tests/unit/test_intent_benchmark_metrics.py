"""Guard the pilot against optimistic or mismatched retrieval scores."""

from types import SimpleNamespace

import pytest

from python_refactor_mcp.tools.search import intent
from scripts import benchmark_intent_search
from scripts.benchmark_intent_search import metrics, resolve_gold


def hit(name="target", file="src/owner.py", line=7):
    return {"name": name, "file_path": file, "range": {"start": {"line": line}}}


def test_reciprocal_rank_uses_same_five_result_cutoff_as_recall():
    result = metrics([hit(name="other")] * 5 + [hit()], [["owner.py", "target", 7]])
    assert result["gold_ranks"] == [6]
    assert result["recall_at_5"] == 0 and result["reciprocal_rank"] == 0


def test_matching_name_in_wrong_file_or_declaration_does_not_count():
    result = metrics([hit(file="wrapper.py"), hit(line=17)], [["owner.py", "target", 7]])
    assert result["gold_ranks"] == [None]
    assert result["recall_at_5"] == 0


def test_wrapped_intent_hits_use_same_identity_as_existing_tools():
    result = metrics([{"symbol": hit()}], [["owner.py", "Class.target", 7]])
    assert result["recall_at_5"] == result["reciprocal_rank"] == 1


def test_gold_labels_validate_the_owning_class_not_only_the_method_name(tmp_path):
    (tmp_path / "owner.py").write_text("class Owner:\n    def target(self): pass\n", encoding="utf-8")
    assert resolve_gold(tmp_path, "owner.py", "Owner.target") == 1
    with pytest.raises(ValueError, match="Expected one declaration"):
        resolve_gold(tmp_path, "owner.py", "Another.target")


def test_gold_labels_score_the_name_line_after_explicit_continuation(tmp_path):
    (tmp_path / "owner.py").write_bytes(b"class Owner:\n    async def \\\n        target(self): pass\n")
    gold = [["owner.py", "Owner.target", resolve_gold(tmp_path, "owner.py", "Owner.target")]]
    result = metrics([{"symbol": hit(line=2)}], gold)
    assert result["gold_ranks"] == [1]
    assert result["recall_at_5"] == result["reciprocal_rank"] == 1
    assert metrics([{"symbol": hit(line=1)}], gold)["gold_ranks"] == [None]


async def test_benchmark_unsupported_platform_exits_before_filesystem_contact(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unsupported benchmark contacted its inputs or output")

    paths = SimpleNamespace(**dict.fromkeys(["mkdir", "read_text", "resolve", "__truediv__"], forbidden))
    monkeypatch.setattr(benchmark_intent_search, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(intent, "supports_intent_search", lambda: False)
    with pytest.raises(intent.IntentSearchUnsupportedError):
        await benchmark_intent_search.benchmark(paths, paths, paths, paths)
