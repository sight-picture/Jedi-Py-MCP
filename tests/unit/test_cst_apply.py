"""Unit tests for the LibCST apply foundation.

The foundation is tool-agnostic: every test below builds a tiny in-test
``cst.CSTTransformer`` and exercises the ``apply_cst_transformer`` /
``apply_cst_transformer_batch`` orchestrators. Real consumers
(``extract_class``, ``extract_superclass``, ``convert_to_dataclass``, etc.) layer on top.
"""

from __future__ import annotations

from pathlib import Path

import libcst as cst
import pytest
from libcst.metadata import CodeRange, PositionProvider

from python_refactor_mcp.errors import BackendError, ToolInputError
from python_refactor_mcp.models import TextEdit
from python_refactor_mcp.util import cst_apply as cst_apply_module
from python_refactor_mcp.util.cst_apply import (
    apply_cst_transformer,
    apply_cst_transformer_batch,
    parse_module,
    read_cst_source_snapshot,
)


class _RenameNameTransformer(cst.CSTTransformer):
    """Rename every ``cst.Name`` whose value matches ``old`` to ``new``.

    Trivial enough that the test asserts the foundation's plumbing rather than
    transformer correctness.
    """

    def __init__(self, old: str, new: str) -> None:
        self.old = old
        self.new = new

    def leave_Name(  # noqa: N802 — LibCST visitor naming convention
        self, original_node: cst.Name, updated_node: cst.Name,
    ) -> cst.Name:
        if updated_node.value == self.old:
            return updated_node.with_changes(value=self.new)
        return updated_node


class _NoopTransformer(cst.CSTTransformer):
    """A transformer that visits every node and changes nothing."""


class _PositionAwareRename(cst.CSTTransformer):
    """Exercise metadata-dependent transformers through the shared helper."""

    METADATA_DEPENDENCIES = (PositionProvider,)

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.Name:  # noqa: N802
        position = self.get_metadata(PositionProvider, original_node)
        if isinstance(position, CodeRange) and position.start.line == 1:
            return updated_node.with_changes(value="renamed")
        return updated_node


def test_parse_module_wraps_syntax_errors_with_file_context() -> None:
    """A LibCST parser error becomes a ``ToolInputError`` mentioning the file."""
    with pytest.raises(ToolInputError, match="Failed to parse /tmp/oops.py"):
        parse_module("def broken(:\n", "/tmp/oops.py")


def test_apply_cst_transformer_no_change_returns_empty(tmp_path: Path) -> None:
    """A transformer that does not mutate the tree yields no edits."""
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")

    edits, files = apply_cst_transformer(str(target), _NoopTransformer(), apply=False)

    assert edits == []
    assert files == []
    # Disk content untouched.
    assert target.read_text(encoding="utf-8") == "x = 1\n"


def test_apply_cst_transformer_resolves_declared_metadata(tmp_path: Path) -> None:
    target = tmp_path / "sample.py"
    target.write_text("value = 1\n", encoding="utf-8")

    edits, files = apply_cst_transformer(
        str(target),
        _PositionAwareRename(),
        apply=False,
    )

    assert files == [str(target)]
    assert edits[0].new_text == "renamed = 1\n"


def test_apply_cst_transformer_emits_whole_file_replace(tmp_path: Path) -> None:
    """When the tree changes, exactly one whole-file replace edit is emitted."""
    target = tmp_path / "m.py"
    target.write_text("x = 1\ny = x\n", encoding="utf-8")

    edits, files = apply_cst_transformer(
        str(target),
        _RenameNameTransformer(old="x", new="renamed"),
        apply=False,
    )

    assert len(edits) == 1
    assert files == [str(target)]
    edit = edits[0]
    assert edit.file_path == str(target)
    assert edit.range.start.line == 0
    assert edit.range.start.character == 0
    assert edit.new_text == "renamed = 1\ny = renamed\n"
    # Preview mode — disk untouched.
    assert target.read_text(encoding="utf-8") == "x = 1\ny = x\n"


def test_apply_cst_transformer_apply_writes_atomically(tmp_path: Path) -> None:
    """``apply=True`` writes the new content to disk via the atomic helper."""
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")

    edits, files = apply_cst_transformer(
        str(target),
        _RenameNameTransformer(old="x", new="renamed"),
        apply=True,
    )

    assert len(edits) == 1
    assert files == [str(target)]
    assert target.read_text(encoding="utf-8") == "renamed = 1\n"


def test_apply_cst_transformer_rejects_source_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A concurrent edit after transformation survives instead of being overwritten."""
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")
    real_write = cst_apply_module.write_atomic_if_unchanged

    def inject_drift(file_path: str, content: str, expected_content: bytes) -> None:
        target.write_text("external = 2\n", encoding="utf-8")
        real_write(file_path, content, expected_content)

    monkeypatch.setattr(cst_apply_module, "write_atomic_if_unchanged", inject_drift)

    with pytest.raises(BackendError, match="Stale edit source changed"):
        apply_cst_transformer(
            str(target),
            _RenameNameTransformer(old="x", new="renamed"),
            apply=True,
        )

    assert target.read_text(encoding="utf-8") == "external = 2\n"


@pytest.mark.parametrize("apply", [False, True])
def test_apply_cst_transformer_rejects_drift_since_semantic_snapshot(
    tmp_path: Path,
    apply: bool,
) -> None:
    """A plan bound to older source cannot emit a preview or mutate newer source."""
    target = tmp_path / "m.py"
    target.write_text("x = 1\n", encoding="utf-8")
    snapshot = read_cst_source_snapshot(str(target))

    target.write_text("external = 2\n", encoding="utf-8")

    with pytest.raises(BackendError, match="Stale edit source changed during CST planning"):
        apply_cst_transformer(
            str(target),
            _RenameNameTransformer(old="x", new="renamed"),
            apply=apply,
            source_snapshot=snapshot,
        )

    assert target.read_text(encoding="utf-8") == "external = 2\n"


def test_apply_cst_transformer_missing_file_raises(tmp_path: Path) -> None:
    """A missing file surfaces as a ``ToolInputError`` with read-error context."""
    missing = tmp_path / "nope.py"
    with pytest.raises(ToolInputError, match="Cannot read file for CST transform"):
        apply_cst_transformer(str(missing), _NoopTransformer(), apply=False)


def test_apply_cst_transformer_batch_filters_unchanged(tmp_path: Path) -> None:
    """Batch mode only includes files the transformer actually changed."""
    dirty = tmp_path / "dirty.py"
    clean = tmp_path / "clean.py"
    dirty.write_text("x = 1\n", encoding="utf-8")
    clean.write_text("y = 2\n", encoding="utf-8")

    def factory(_path: str) -> cst.CSTTransformer:
        return _RenameNameTransformer(old="x", new="renamed")

    edits, files = apply_cst_transformer_batch(
        [str(dirty), str(clean)],
        factory,
        apply=False,
    )

    assert len(edits) == 1
    assert files == [str(dirty)]
    assert edits[0].file_path == str(dirty)


def test_apply_cst_transformer_batch_factory_invoked_per_file(tmp_path: Path) -> None:
    """The factory receives each file path and is called once per file."""
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n", encoding="utf-8")
    b.write_text("x = 2\n", encoding="utf-8")
    seen: list[str] = []

    def factory(path: str) -> cst.CSTTransformer:
        seen.append(path)
        return _RenameNameTransformer(old="x", new="z")

    edits, files = apply_cst_transformer_batch(
        [str(a), str(b)],
        factory,
        apply=True,
    )

    assert seen == [str(a), str(b)]
    assert len(edits) == 2
    assert files == sorted([str(a), str(b)])
    assert a.read_text(encoding="utf-8") == "z = 1\n"
    assert b.read_text(encoding="utf-8") == "z = 2\n"


def test_apply_cst_transformer_propagates_parse_errors(tmp_path: Path) -> None:
    """A file that fails to parse surfaces as a ``ToolInputError`` mentioning it."""
    target = tmp_path / "broken.py"
    target.write_text("def oops(:\n", encoding="utf-8")  # syntax error

    with pytest.raises(ToolInputError, match=r"Failed to parse .*broken\.py"):
        apply_cst_transformer(str(target), _NoopTransformer(), apply=False)


def test_apply_cst_transformer_batch_preflights_every_file(tmp_path: Path) -> None:
    """A later parse failure leaves an earlier transform target unchanged."""
    first = tmp_path / "first.py"
    broken = tmp_path / "broken.py"
    original = "x = 1\n"
    first.write_text(original, encoding="utf-8")
    broken.write_text("def oops(:\n", encoding="utf-8")

    with pytest.raises(ToolInputError, match=r"Failed to parse .*broken\.py"):
        apply_cst_transformer_batch(
            [str(first), str(broken)],
            lambda _path: _RenameNameTransformer(old="x", new="renamed"),
            apply=True,
        )

    assert first.read_text(encoding="utf-8") == original


def test_apply_cst_transformer_batch_rejects_drift_before_first_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batch source fingerprints reject drift before any transformed file is written."""
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first_original = "x = 1\n"
    second_original = "x = 2\n"
    first.write_text(first_original, encoding="utf-8")
    second.write_text(second_original, encoding="utf-8")
    real_apply = cst_apply_module.apply_text_edits_atomically

    def inject_drift(
        edits: list[TextEdit],
        *,
        expected_contents: dict[str, bytes] | None = None,
    ) -> list[str]:
        second.write_text("external = 3\n", encoding="utf-8")
        return real_apply(edits, expected_contents=expected_contents)

    monkeypatch.setattr(cst_apply_module, "apply_text_edits_atomically", inject_drift)

    with pytest.raises(BackendError, match="Stale edit source changed"):
        apply_cst_transformer_batch(
            [str(first), str(second)],
            lambda _path: _RenameNameTransformer(old="x", new="renamed"),
            apply=True,
        )

    assert first.read_text(encoding="utf-8") == first_original
    assert second.read_text(encoding="utf-8") == "external = 3\n"
