"""Unit tests for the rope backend implementation."""

from __future__ import annotations

import ast
import os
import re
import runpy
from pathlib import Path
from unittest.mock import patch

import pytest
from rope.base.fscommands import FileSystemCommands  # type: ignore[import-untyped]
from rope.contrib.autoimport.sqlite import AutoImport  # type: ignore[import-untyped]

from python_refactor_mcp.backends.rope_backend import RopeBackend
from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import RopeError, ToolInputError
from python_refactor_mcp.models import RefactorResult, SignatureOperation, TextEdit
from python_refactor_mcp.tools.refactoring.signature_annotations import restore_signature_metadata


def _config(tmp_path: Path) -> ServerConfig:
    return ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )


def _unchanged(edits: list[TextEdit]) -> list[TextEdit]:
    return edits


@pytest.mark.asyncio
async def test_change_signature_annotation_restore_end_to_end(tmp_path: Path) -> None:
    """Real rope strips annotations on rename; the post-pass restores them."""
    module = tmp_path / "m.py"
    module.write_text("def greet(name: str, count: int = 3) -> str:\n    return name\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    ops = [SignatureOperation(op="rename", index=1, new_name="n")]
    result = await backend.change_signature(str(module), 0, 4, ops, apply=False, correct_edits=_unchanged)
    edit = next(e for e in result.edits if Path(e.file_path).resolve() == module.resolve())

    # Document the defect: rope drops the annotations rename touches.
    assert "count: int" not in edit.new_text
    # The post-pass restores: renamed param by original position, others by name.
    fixed = restore_signature_metadata(module.read_text(encoding="utf-8"), edit.new_text, 0, 4, ops)
    assert "name: str" in fixed
    assert "n: int" in fixed
    assert "-> str:" in fixed


@pytest.mark.asyncio
async def test_inline_default_removes_default_and_inlines_call_sites(tmp_path: Path) -> None:
    """Real rope inlines the default at call sites AND drops it from the definition."""
    module = tmp_path / "m.py"
    module.write_text(
        "def helper(a: int, b: int = 2) -> int:\n    return a + b\n\n\nhelper(1)\n",
        encoding="utf-8",
    )
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    ops = [SignatureOperation(op="inline_default", index=1)]
    result = await backend.change_signature(str(module), 0, 4, ops, apply=False, correct_edits=_unchanged)
    edit = next(e for e in result.edits if Path(e.file_path).resolve() == module.resolve())

    assert "= 2" not in edit.new_text.splitlines()[0]
    assert "helper(1, 2)" in edit.new_text
    fixed = restore_signature_metadata(module.read_text(encoding="utf-8"), edit.new_text, 0, 4, ops)
    assert "def helper(a: int, b: int) -> int:" in fixed
    assert "helper(1, 2)" in fixed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "index", "reason"),
    [
        ("def f(a, b=2):\n    return b\n", 0, "has no default"),
        ("def f(a=1, b=2):\n    return b\n", 1, "earlier parameter(s) at index 0"),
        ("def f(a, b=2):\n    return b\n", 5, "out of range"),
    ],
)
async def test_inline_default_rejects_invalid_targets(
    tmp_path: Path, source: str, index: int, reason: str
) -> None:
    """inline_default targets rope would mishandle raise ToolInputError naming index."""
    module = tmp_path / "m.py"
    module.write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    with pytest.raises(ToolInputError) as exc_info:
        await backend.change_signature(
            str(module), 0, 4, [SignatureOperation(op="inline_default", index=index)], apply=False,
            correct_edits=_unchanged
        )

    assert reason in str(exc_info.value)
    assert "(parameter: index)" in str(exc_info.value)
    assert module.read_text(encoding="utf-8") == source


_TWO_DEFAULTS = "def f(a=1, b=2):\n    return a + b\n\n\nf()\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "operations", "reason"),
    [
        (
            _TWO_DEFAULTS,
            [SignatureOperation(op="normalize"), SignatureOperation(op="inline_default", index=1)],
            "earlier parameter(s) at index 0",
        ),
        (
            _TWO_DEFAULTS,
            [SignatureOperation(op="inline_default", index=0), SignatureOperation(op="inline_default", index=0)],
            "has no default",
        ),
        (
            _TWO_DEFAULTS,
            [
                SignatureOperation(op="add", index=2, name="c", default="3"),
                SignatureOperation(op="inline_default", index=1),
            ],
            "earlier parameter(s) at index 0",
        ),
        (
            "def f(a, b=2):\n    return a + b\n\n\nf(1)\n",
            [SignatureOperation(op="reorder", new_order=[1, 0]), SignatureOperation(op="inline_default", index=1)],
            "has no default",
        ),
    ],
)
async def test_inline_default_validation_tracks_earlier_operations(
    tmp_path: Path, source: str, operations: list[SignatureOperation], reason: str
) -> None:
    """The inline_default checks run against the signature the earlier operations leave."""
    module = tmp_path / "m.py"
    module.write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    with pytest.raises(ToolInputError) as exc_info:
        await backend.change_signature(str(module), 0, 4, operations, apply=False, correct_edits=_unchanged)

    assert reason in str(exc_info.value)
    assert module.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
async def test_inline_default_after_removing_earlier_default_is_valid(tmp_path: Path) -> None:
    """Removing the only earlier defaulted parameter makes the later inline valid."""
    module = tmp_path / "m.py"
    module.write_text(_TWO_DEFAULTS, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    ops = [SignatureOperation(op="remove", index=0), SignatureOperation(op="inline_default", index=0)]
    result = await backend.change_signature(str(module), 0, 4, ops, apply=False, correct_edits=_unchanged)

    assert result.edits[0].new_text.splitlines()[0] == "def f(b):"


@pytest.mark.asyncio
async def test_inline_default_after_reorder_is_valid_when_defaults_follow(tmp_path: Path) -> None:
    """reorder([1, 0]) puts the defaulted parameter last, so inlining it is valid."""
    module = tmp_path / "m.py"
    module.write_text("def f(a=1, b=2):\n    return a + b\n\n\nf()\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    ops = [SignatureOperation(op="reorder", new_order=[1, 0]), SignatureOperation(op="inline_default", index=0)]
    result = await backend.change_signature(str(module), 0, 4, ops, apply=False, correct_edits=_unchanged)

    assert result.edits[0].new_text.splitlines()[0] == "def f(b, a=1):"


async def _change_signature(
    tmp_path: Path,
    source: str,
    operations: list[SignatureOperation],
    *,
    line: int = 0,
    character: int = 4,
) -> RefactorResult:
    module = tmp_path / "m.py"
    module.write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return await backend.change_signature(
        str(module), line, character, operations, apply=False, correct_edits=_unchanged
    )


_ADD_B = SignatureOperation(op="add", index=1, name="b")
_METHOD = "class C:\n    def m(self, a=1):\n        return a\n\n\nC().m()\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "operations", "position", "label", "names"),
    [
        pytest.param(
            "def f(a=1):\n    return a\n\n\nf()\n", [_ADD_B], (0, 4), "operations[0].default", ("'b'", "'a'"),
            id="add-required-after-default",
        ),
        pytest.param(
            "def f(a):\n    return a\n\n\nf(1)\n",
            [SignatureOperation(op="add", index=0, name="b", default="2")],
            (0, 4), "operations[0].default", ("'a'", "'b'"), id="add-default-before-required",
        ),
        pytest.param(
            _METHOD, [SignatureOperation(op="add", index=2, name="b")], (1, 8), "operations[0].default",
            ("'b'", "'a'"), id="method-add-required-after-default",
        ),
        pytest.param(
            "def f(a, b=2):\n    return a\n\n\nf(1)\n", [SignatureOperation(op="reorder", new_order=[1, 0])],
            (0, 4), "operations[0].new_order", ("'a'", "'b'"), id="reorder-required-after-default",
        ),
        pytest.param(
            "def f(a=1):\n    return a\n\n\nf()\n", [SignatureOperation(op="normalize"), _ADD_B],
            (0, 4), "operations[1].default", ("'b'", "'a'"), id="attributed-to-the-op-that-added-it",
        ),
    ],
)
async def test_add_reorder_reject_required_parameter_after_default(
    tmp_path: Path,
    source: str,
    operations: list[SignatureOperation],
    position: tuple[int, int],
    label: str,
    names: tuple[str, str],
) -> None:
    """The final simulated signature must not put a required parameter after a defaulted one."""
    with pytest.raises(ToolInputError, match=rf"\(parameter: {re.escape(label)}\)$") as exc_info:
        await _change_signature(tmp_path, source, operations, line=position[0], character=position[1])

    assert all(name in str(exc_info.value) for name in names)
    assert "required parameter" in str(exc_info.value)
    assert (tmp_path / "m.py").read_text(encoding="utf-8") == source


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "operations", "expected"),
    [
        pytest.param(
            "def f(a=1):\n    return a\n\n\nf()\n",
            [_ADD_B, SignatureOperation(op="reorder", new_order=[1, 0])],
            "def f(b, a=1):", id="add-then-reorder-repairs-the-order",
        ),
        pytest.param(
            "def f(a=1):\n    return a\n\n\nf()\n",
            [_ADD_B, SignatureOperation(op="remove", index=0)],
            "def f(b):", id="add-then-remove-the-default",
        ),
        pytest.param(
            "def f(a=1):\n    return a\n\n\nf()\n", [SignatureOperation(op="add", index=0, name="b")],
            "def f(b, a=1):", id="add-required-before-default",
        ),
        pytest.param(
            "def f(a=1):\n    return a\n\n\nf()\n",
            [SignatureOperation(op="add", index=1, name="b", default="2")],
            "def f(a=1, b=2):", id="add-default-after-default",
        ),
    ],
)
async def test_add_reorder_accept_valid_final_signatures(
    tmp_path: Path, source: str, operations: list[SignatureOperation], expected: str
) -> None:
    """Only the final signature is checked: a transient violation that later operations repair is valid."""
    result = await _change_signature(tmp_path, source, operations)

    assert result.edits[0].new_text.splitlines()[0] == expected


_VARARGS = "def f(a, b=1, *args):\n    return a\n\n\nf(1)\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(SignatureOperation(op="add", index=1, name="c"), id="add"),
        pytest.param(SignatureOperation(op="add", index=0, name="c", default="2"), id="add-default"),
        pytest.param(SignatureOperation(op="remove", index=0), id="remove"),
        pytest.param(SignatureOperation(op="reorder", new_order=[1, 0]), id="reorder"),
        pytest.param(SignatureOperation(op="inline_default", index=1), id="inline-default"),
        pytest.param(SignatureOperation(op="rename", index=1, new_name="c"), id="rename"),
        pytest.param(SignatureOperation(op="normalize"), id="normalize"),
    ],
)
async def test_change_signature_refuses_targets_with_varargs(tmp_path: Path, operation: SignatureOperation) -> None:
    """rope emits ``*args=<default>`` and shifts the defaults before ``*args``; refuse every operation."""
    with pytest.raises(ToolInputError, match=r"does not support functions with \*args.*\(parameter: line\)$"):
        await _change_signature(tmp_path, _VARARGS, [operation])

    assert (tmp_path / "m.py").read_text(encoding="utf-8") == _VARARGS


@pytest.mark.asyncio
async def test_change_signature_accepts_a_double_star_target(tmp_path: Path) -> None:
    """``**kw`` alone is rewritten correctly by rope (``*args``, ``*`` and ``/`` are refused)."""
    result = await _change_signature(
        tmp_path,
        "def f(a, b=1, **kw):\n    return a\n\n\nf(1)\n",
        [SignatureOperation(op="remove", index=0)],
    )

    assert result.edits[0].new_text.splitlines()[0] == "def f(b=1, **kw):"


async def _change_signature_in(
    tmp_path: Path,
    files: dict[str, str],
    operations: list[SignatureOperation],
    *,
    line: int = 0,
    character: int = 4,
) -> RefactorResult:
    """Write *files* into the workspace and change the signature at ``m.py`` (line, character)."""
    for name, source in files.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return await backend.change_signature(
        str(tmp_path / "m.py"), line, character, operations, apply=False, correct_edits=_unchanged
    )


def _assert_untouched(tmp_path: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        assert (tmp_path / name).read_text(encoding="utf-8") == source


_REMOVE_B = [SignatureOperation(op="remove", index=1)]
_DEF_F = "def f(a, b):\n    return a\n\n\n"
_FULLWIDTH_X = "\uff58"  # NFKC-normalises to "x"; rope cannot match it against the source token.


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "position"),
    [
        pytest.param("f = lambda a, b: a\nf(1, 2)\n", (0, 0), id="lambda"),
        pytest.param("class C:\n    pass\n", (0, 6), id="class-without-init"),
        pytest.param("x = 1\n", (0, 0), id="variable"),
    ],
)
async def test_change_signature_refuses_targets_that_are_not_def_functions(
    tmp_path: Path, source: str, position: tuple[int, int]
) -> None:
    """rope raises a RefactoringError for any non-def target; that is the caller's input."""
    files = {"m.py": source}

    with pytest.raises(ToolInputError, match=r"must be a def function.*\(parameter: line\)$"):
        await _change_signature_in(tmp_path, files, _REMOVE_B, line=position[0], character=position[1])

    _assert_untouched(tmp_path, files)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "site"),
    [
        pytest.param({"m.py": _DEF_F + "d = {}\nf(**d)\n"}, "m.py:6", id="same-file"),
        pytest.param(
            {"m.py": _DEF_F, "o.py": "from m import f\nd = {}\nf(1, **d)\n"}, "o.py:3", id="other-file"
        ),
        pytest.param({"m.py": _DEF_F + "d = {}\nf(1, b=2, **d)\n"}, "m.py:6", id="with-named-keyword"),
    ],
)
async def test_change_signature_refuses_call_sites_that_pass_double_star(
    tmp_path: Path, files: dict[str, str], site: str
) -> None:
    """rope asserts on a ``**`` call site; name the site instead of surfacing a generic backend error."""
    with pytest.raises(ToolInputError, match=r"\*\*kwargs.*\(parameter: line\)$") as exc_info:
        await _change_signature_in(tmp_path, files, _REMOVE_B)

    assert site in str(exc_info.value)
    _assert_untouched(tmp_path, files)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "site"),
    [
        pytest.param({"m.py": _DEF_F + f"{_FULLWIDTH_X} = f(1, 2)\n"}, "m.py:5", id="definition-file"),
        pytest.param({"m.py": f"def f(a, {_FULLWIDTH_X}):\n    return a\n"}, "m.py:1", id="parameter-name"),
        pytest.param(
            {"m.py": _DEF_F, "o.py": f"from m import f\nf(1, 2)\ndef h():\n    {_FULLWIDTH_X} = 1\n"},
            "o.py:4",
            id="call-site-file",
        ),
    ],
)
async def test_change_signature_refuses_non_nfkc_identifiers(
    tmp_path: Path, files: dict[str, str], site: str
) -> None:
    """rope's patched AST cannot match a non-NFKC identifier against its source token."""
    with pytest.raises(ToolInputError, match="non-NFKC identifiers in a module it parses") as exc_info:
        await _change_signature_in(tmp_path, files, _REMOVE_B)

    message = str(exc_info.value)
    assert site in message
    assert 'unicodedata.normalize("NFKC"' in message
    assert "(parameter:" not in message  # the cause is a workspace file, not an argument
    _assert_untouched(tmp_path, files)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {"m.py": _DEF_F + "f(1, 2)\n", "o.py": "def g(**k):\n    pass\n\n\nd = {}\ng(**d)\n"},
            id="double-star-to-another-function",
        ),
        pytest.param(
            {"m.py": _DEF_F + "f(1, 2)\n", "o.py": f"{_FULLWIDTH_X} = 1\n"},
            id="non-nfkc-in-an-unrelated-file",
        ),
        pytest.param(
            {"m.py": _DEF_F + f"f(1, 2)\n# {_FULLWIDTH_X}\ns = '{_FULLWIDTH_X}'\n"},
            id="non-nfkc-in-comment-and-string",
        ),
        pytest.param({"m.py": _DEF_F + "t = (1, 2)\nf(*t)\n"}, id="star-args-call-site"),
    ],
)
async def test_change_signature_still_accepts_what_rope_handles(tmp_path: Path, files: dict[str, str]) -> None:
    """The typed refusals follow rope's own failures: a workspace rope handles is not newly refused."""
    result = await _change_signature_in(tmp_path, files, _REMOVE_B)

    assert result.edits[0].new_text.splitlines()[0] == "def f(a):"


def test_failure_diagnosis_finds_nothing_in_a_clean_workspace(tmp_path: Path) -> None:
    """With no positive cause the helpers return None, so the original rope error is re-raised unchanged."""
    from rope.base.project import Project

    from python_refactor_mcp.backends.rope_backend import _double_star_call_error, _non_nfkc_identifier_error

    (tmp_path / "m.py").write_text("def f(a):\n    return a\n\n\nf(1)\n", encoding="utf-8")
    project = Project(str(tmp_path))
    try:
        assert _non_nfkc_identifier_error("rename", project) is None
        assert _double_star_call_error(project, {"f"}) is None
    finally:
        project.close()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("def f(a, b=2, **kw): pass", [("a", None), ("b", "2")], id="double-star"),
        pytest.param("def f(a=1, b=2): pass", [("a", "1"), ("b", "2")], id="all-defaulted"),
        pytest.param("def f(self, a, b=(1, 2)): pass", [("self", None), ("a", None), ("b", "(1, 2)")], id="method"),
    ],
)
def test_positional_parameters_read_defaults_from_the_definition(
    source: str, expected: list[tuple[str, str | None]]
) -> None:
    """The walk reads which parameters have a default from the definition."""
    from python_refactor_mcp.backends.rope_backend import _positional_parameters

    function = ast.parse(source).body[0]
    assert isinstance(function, ast.FunctionDef)

    assert _positional_parameters(function) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "new_order",
    [
        pytest.param([0, 0], id="duplicate-index"),
        pytest.param([1], id="short"),
        pytest.param([0, 1, 2], id="long"),
        pytest.param([5, 0], id="out-of-range"),
    ],
)
async def test_reorder_rejects_a_new_order_that_is_not_a_permutation(
    tmp_path: Path, new_order: list[int]
) -> None:
    """rope writes ``def f(a, a)`` for a duplicate index and drops a parameter for a short list."""
    source = "def f(a, b):\n    return a\n\n\nf(1, 2)\n"

    with pytest.raises(ToolInputError, match=r"\(parameter: operations\[0\]\.new_order\)$") as exc_info:
        await _change_signature(tmp_path, source, [SignatureOperation(op="reorder", new_order=new_order)])

    assert "permutation" in str(exc_info.value)
    assert (tmp_path / "m.py").read_text(encoding="utf-8") == source


@pytest.fixture
def rope_backend(tmp_path: Path) -> tuple[RopeBackend, Path]:
    """Create initialized rope backend and fixture source file."""
    source = (
        "def add(a: int, b: int) -> int:\n"
        "    value = a + b\n"
        "    return value\n"
    )
    module = tmp_path / "calc.py"
    module.write_text(source, encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = RopeBackend(config)
    backend.initialize()
    return backend, module


@pytest.mark.asyncio
async def test_rename_returns_text_edits(rope_backend: tuple[RopeBackend, Path]) -> None:
    """Rename returns a non-empty edit set when symbol can be renamed."""
    backend, module = rope_backend

    result = await backend.rename(str(module), 0, 4, "sum_values", apply=False)

    assert not result.applied
    assert result.edits
    assert any(edit.file_path == str(module.resolve()) for edit in result.edits)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("import_line", "alias", "new_name", "usage", "expected_import", "expected_usage"),
    [
        (
            "from calc import add as combine",
            "combine",
            "sum_values",
            "result = combine(1, 2)",
            "from calc import add as sum_values",
            "result = sum_values(1, 2)",
        ),
        (
            "import calc as math_ops",
            "math_ops",
            "calculator",
            "result = math_ops.add(1, 2)",
            "import calc as calculator",
            "result = calculator.add(1, 2)",
        ),
    ],
)
async def test_rename_rewrites_import_alias_and_usages_in_preview(
    rope_backend: tuple[RopeBackend, Path],
    import_line: str,
    alias: str,
    new_name: str,
    usage: str,
    expected_import: str,
    expected_usage: str,
) -> None:
    """Rope already performs alias-aware rewrites without a custom CST pass."""
    backend, module = rope_backend
    consumer = module.parent / "consumer.py"
    original = f"{import_line}\n{usage}\n"
    consumer.write_text(original, encoding="utf-8")

    result = await backend.rename(
        str(consumer),
        line=0,
        character=import_line.index(alias),
        new_name=new_name,
        apply=False,
    )

    edit = next(edit for edit in result.edits if Path(edit.file_path).resolve() == consumer.resolve())
    assert expected_import in edit.new_text
    assert expected_usage in edit.new_text
    assert consumer.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_split_module_is_coherent_in_preview_and_apply(tmp_path: Path) -> None:
    source = tmp_path / "source.py"
    alpha = tmp_path / "alpha.py"
    beta = tmp_path / "beta.py"
    consumer = tmp_path / "consumer.py"
    originals = {
        source: (
            "class Beta:\n"
            "    pass\n"
            "\n"
            "class Alpha:\n"
            "    def make(self):\n"
            "        return Beta()\n"
        ),
        alpha: "",
        beta: "",
        consumer: "from source import Alpha, Beta\n\na = Alpha()\nb = Beta()\n",
    }
    for path, content in originals.items():
        path.write_text(content, encoding="utf-8")

    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    targets = {str(alpha): ["Alpha"], str(beta): ["Beta"]}

    preview = await backend.split_module(str(source), targets, apply=False)

    assert preview.applied is False
    edits = {Path(edit.file_path).resolve(): edit.new_text for edit in preview.edits}
    assert set(edits) == {source.resolve(), alpha.resolve(), beta.resolve(), consumer.resolve()}
    assert "import beta" in edits[alpha.resolve()]
    assert "return beta.Beta()" in edits[alpha.resolve()]
    assert "class Beta" in edits[beta.resolve()]
    assert "import alpha" in edits[consumer.resolve()]
    assert "a = alpha.Alpha()" in edits[consumer.resolve()]
    assert "b = beta.Beta()" in edits[consumer.resolve()]
    assert {path: path.read_text(encoding="utf-8") for path in originals} == originals

    applied = await backend.split_module(str(source), targets, apply=True)

    assert applied.applied is True
    assert source.read_text(encoding="utf-8").strip() == ""
    assert "return beta.Beta()" in alpha.read_text(encoding="utf-8")
    assert "class Beta" in beta.read_text(encoding="utf-8")
    assert "a = alpha.Alpha()" in consumer.read_text(encoding="utf-8")


def test_symbol_lookup_rejects_reference_without_definition(tmp_path: Path) -> None:
    module = tmp_path / "consumer.py"
    module.write_text("from provider import Missing\n\nprint(Missing)\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    with pytest.raises(RopeError, match="one top-level definition"):
        backend._find_symbol_offset(  # pyright: ignore[reportPrivateUsage]
            str(module),
            "Missing",
        )


@pytest.mark.asyncio
async def test_extract_method_returns_edits(rope_backend: tuple[RopeBackend, Path]) -> None:
    """Extract method creates changes for a selected range."""
    backend, module = rope_backend

    result = await backend.extract_method(
        str(module),
        start_line=1,
        start_character=4,
        end_line=1,
        end_character=17,
        method_name="compute_value",
        apply=False,
    )

    assert result.edits
    assert not result.applied


def test_position_to_offset_converts_line_and_character(rope_backend: tuple[RopeBackend, Path]) -> None:
    """A 0-based line/character position maps to its character offset."""
    backend, module = rope_backend
    first_line = module.read_text(encoding="utf-8").splitlines(keepends=True)[0]

    offset = backend._position_to_offset(str(module), 1, 4)  # pyright: ignore[reportPrivateUsage]

    assert offset == len(first_line) + 4


@pytest.mark.asyncio
async def test_apply_true_writes_file(rope_backend: tuple[RopeBackend, Path]) -> None:
    """apply=True writes changes to disk."""
    backend, module = rope_backend

    result = await backend.rename(str(module), 0, 4, "sum_values", apply=True)

    assert result.applied
    new_content = module.read_text(encoding="utf-8")
    assert "def sum_values" in new_content


@pytest.mark.asyncio
async def test_introduce_parameter_returns_edits(rope_backend: tuple[RopeBackend, Path]) -> None:
    """Introduce parameter returns edits for a callable definition."""
    backend, module = rope_backend

    result = await backend.introduce_parameter(str(module), 0, 4, "c", "0", apply=False)

    assert result.edits
    assert result.applied is False


@pytest.mark.asyncio
async def test_encapsulate_field_returns_edits(tmp_path: Path) -> None:
    """Encapsulate field returns edits for class attribute access."""
    module = tmp_path / "model.py"
    module.write_text(
        "class User:\n"
        "    def __init__(self, name: str):\n"
        "        self.name = name\n"
        "\n"
        "    def get_name(self) -> str:\n"
        "        return self.name\n",
        encoding="utf-8",
    )
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = RopeBackend(config)
    backend.initialize()

    result = await backend.encapsulate_field(str(module), 2, 13, apply=False)

    assert result.edits
    assert result.applied is False


def _multi_project_fixture(tmp_path: Path) -> tuple[RopeBackend, Path, Path, Path]:
    provider_root = tmp_path / "provider"
    consumer_root = tmp_path / "consumer"
    provider_root.mkdir()
    consumer_root.mkdir()
    provider = provider_root / "library.py"
    consumer = consumer_root / "app.py"
    provider.write_text("class Widget:\n    pass\n", encoding="utf-8")
    consumer.write_text("from library import Widget\n\nitem = Widget()\n", encoding="utf-8")
    backend = RopeBackend(_config(provider_root))
    backend.initialize()
    return backend, provider, consumer, consumer_root


@pytest.mark.asyncio
async def test_multi_project_rename_is_one_undoable_change(tmp_path: Path) -> None:
    backend, provider, consumer, consumer_root = _multi_project_fixture(tmp_path)

    result = await backend.multi_project_rename(
        [str(consumer_root)],
        str(provider),
        line=0,
        character=7,
        new_name="Gadget",
        apply=True,
    )

    assert result.applied is True
    assert "class Gadget" in provider.read_text(encoding="utf-8")
    assert "import Gadget" in consumer.read_text(encoding="utf-8")

    await backend.undo()

    assert provider.read_text(encoding="utf-8") == "class Widget:\n    pass\n"
    assert consumer.read_text(encoding="utf-8") == "from library import Widget\n\nitem = Widget()\n"


@pytest.mark.asyncio
async def test_multi_project_rename_rolls_back_when_later_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, provider, consumer, consumer_root = _multi_project_fixture(tmp_path)
    original_write = FileSystemCommands.write
    failed = False

    def fail_consumer_once(self: FileSystemCommands, path: str, data: bytes) -> None:
        nonlocal failed
        if Path(path).resolve() == consumer.resolve() and not failed:
            failed = True
            raise OSError("simulated consumer write failure")
        original_write(self, path, data)

    monkeypatch.setattr(FileSystemCommands, "write", fail_consumer_once)

    with pytest.raises(RopeError, match="simulated consumer write failure"):
        await backend.multi_project_rename(
            [str(consumer_root)],
            str(provider),
            line=0,
            character=7,
            new_name="Gadget",
            apply=True,
        )

    assert provider.read_text(encoding="utf-8") == "class Widget:\n    pass\n"
    assert consumer.read_text(encoding="utf-8") == "from library import Widget\n\nitem = Widget()\n"


def _nfkc_workspace(tmp_path: Path, files: dict[str, str]) -> RopeBackend:
    for name, source in files.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return backend


_CALLS_F = "def f(a):\n    return a + 1\n\n\nx = f(1)\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "files", "site"),
    [
        pytest.param("rename", {"m.py": _CALLS_F + f"{_FULLWIDTH_X} = 1\n"}, "m.py:6", id="rename-target-file"),
        pytest.param(
            "use_function",
            {"m.py": _CALLS_F, "z.py": f"{_FULLWIDTH_X} = 1\n"},
            "z.py:1",
            id="use-function-unrelated-file",
        ),
    ],
)
async def test_rope_tools_name_the_non_nfkc_identifier_they_cannot_parse(
    tmp_path: Path, tool: str, files: dict[str, str], site: str
) -> None:
    """Every rope tool that parses a non-NFKC module reports the site, not rope's bare token mismatch."""
    backend = _nfkc_workspace(tmp_path, files)
    module = str(tmp_path / "m.py")

    with pytest.raises(ToolInputError, match=rf"^{tool}: rope cannot match non-NFKC identifiers") as exc_info:
        if tool == "rename":
            await backend.rename(module, 0, 4, "g", apply=True)
        else:
            await backend.use_function(module, 0, 4, apply=True)

    assert site in str(exc_info.value)
    _assert_untouched(tmp_path, files)


@pytest.mark.asyncio
async def test_rope_rename_ignores_non_nfkc_identifiers_in_an_unrelated_file(tmp_path: Path) -> None:
    backend = _nfkc_workspace(tmp_path, {"m.py": _CALLS_F, "z.py": f"{_FULLWIDTH_X} = 1\n"})

    result = await backend.rename(str(tmp_path / "m.py"), 0, 4, "g", apply=True)

    assert result.applied is True
    assert "def g(a)" in (tmp_path / "m.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_transaction_step_error_names_the_non_nfkc_identifier(tmp_path: Path) -> None:
    files = {"m.py": _CALLS_F + f"{_FULLWIDTH_X} = 1\n"}
    backend = _nfkc_workspace(tmp_path, files)

    outcome = await backend.apply_transaction(
        [("rename_symbol", {"file_path": str(tmp_path / "m.py"), "line": 0, "character": 4, "new_name": "g"})]
    )

    assert outcome["committed"] is False
    assert outcome["error"].startswith("rename_symbol: rope cannot match non-NFKC identifiers")
    assert "m.py:6" in outcome["error"]
    _assert_untouched(tmp_path, files)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bad_file", "site"),
    [
        pytest.param("provider", "library.py:3", id="primary-project"),
        pytest.param("consumer", "consumer/app.py:7", id="other-project"),
    ],
)
async def test_multi_project_rename_names_the_non_nfkc_identifier(
    tmp_path: Path, bad_file: str, site: str
) -> None:
    backend, provider, consumer, consumer_root = _multi_project_fixture(tmp_path)
    if bad_file == "provider":
        provider.write_text(f"class Widget:\n    pass\n{_FULLWIDTH_X} = 1\n", encoding="utf-8")
    else:
        consumer.write_text(
            f"from library import Widget\n\n\ndef h():\n    return Widget()\n\n{_FULLWIDTH_X} = 1\n",
            encoding="utf-8",
        )
    before = (provider.read_bytes(), consumer.read_bytes())

    with pytest.raises(ToolInputError, match=r"^multi_project_rename: rope cannot match") as exc_info:
        await backend.multi_project_rename(
            [str(consumer_root)], str(provider), line=0, character=7, new_name="Gadget", apply=True,
        )

    assert site in str(exc_info.value).replace("\\", "/")
    assert (provider.read_bytes(), consumer.read_bytes()) == before


@pytest.mark.asyncio
async def test_autoimport_search_surfaces_backend_failure(
    rope_backend: tuple[RopeBackend, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, _module = rope_backend

    def fail_search(self: AutoImport, name: str, exact_match: bool = False) -> list[tuple[str, str]]:
        raise RuntimeError("simulated AutoImport search failure")

    monkeypatch.setattr(AutoImport, "search", fail_search)

    with pytest.raises(RopeError, match="simulated AutoImport search failure"):
        await backend.autoimport_search("Widget")


@pytest.mark.asyncio
async def test_autoimport_search_returns_rope_statement_contract(
    rope_backend: tuple[RopeBackend, Path],
) -> None:
    backend, _module = rope_backend

    results = await backend.autoimport_search("add")

    assert ("from calc import add", "add") in results


@pytest.mark.asyncio
async def test_autoimport_builds_lazily_without_process_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rope.contrib.autoimport.sqlite as rope_autoimport_sqlite  # type: ignore[import-untyped]

    def no_process_pool(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("AutoImport must not spawn a process pool")

    monkeypatch.setattr(rope_autoimport_sqlite, "ProcessPoolExecutor", no_process_pool)
    (tmp_path / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
    )
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    try:
        assert backend._autoimport is None  # pyright: ignore[reportPrivateUsage]

        results = await backend.autoimport_search("add")

        assert ("from calc import add", "add") in results
        assert backend._autoimport is not None  # pyright: ignore[reportPrivateUsage]
    finally:
        backend.close()


def _generate_fixture(tmp_path: Path, source: str) -> tuple[RopeBackend, Path]:
    module = tmp_path / "usage.py"
    module.write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return backend, module


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "source", "expected"),
    [
        ("function", "def main():\n    return compute(1, 2)\n", "    def compute(arg0, arg1):\n        pass\n"),
        ("class", "item = Widget()\n", "class Widget(object):\n    pass\n"),
        ("variable", "print(missing_value)\n", "missing_value = None"),
    ],
)
async def test_generate_code_preview_inserts_definition(
    tmp_path: Path, kind: str, source: str, expected: str,
) -> None:
    """Real rope: each in-file kind previews a stub definition without writing it."""
    backend, module = _generate_fixture(tmp_path, source)
    name_line, name_col = next(
        (index, line.find(token))
        for index, line in enumerate(source.splitlines())
        for token in ("compute", "Widget", "missing_value")
        if token in line
    )

    result = await backend.generate_code(str(module), name_line, name_col, kind, apply=False)

    assert result.applied is False
    assert [Path(edit.file_path).resolve() for edit in result.edits] == [module.resolve()]
    assert expected in result.edits[0].new_text
    assert module.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
async def test_generate_code_apply_writes_function_stub(tmp_path: Path) -> None:
    """apply=True writes the generated function stub into the usage module."""
    source = "def main():\n    return compute(1, 2)\n"
    backend, module = _generate_fixture(tmp_path, source)

    result = await backend.generate_code(str(module), 1, 11, "function", apply=True)

    assert result.applied is True
    assert "    def compute(arg0, arg1):\n        pass\n" in module.read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["module", "package"])
async def test_generate_code_module_and_package_preview_adds_import(tmp_path: Path, kind: str) -> None:
    """Real rope: module/package kinds build a change set whose text edit imports the new name."""
    source = "helpers.run()\n"
    backend, module = _generate_fixture(tmp_path, source)

    result = await backend.generate_code(str(module), 0, 0, kind, apply=False)

    assert result.applied is False
    assert [Path(edit.file_path).resolve() for edit in result.edits] == [module.resolve()]
    assert "import helpers" in result.edits[0].new_text
    assert not (tmp_path / "helpers.py").exists()
    assert not (tmp_path / "helpers").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "created"),
    [("module", "helpers.py"), ("package", "helpers/__init__.py")],
)
async def test_generate_code_module_and_package_apply_creates_resource(
    tmp_path: Path, kind: str, created: str,
) -> None:
    """Real rope: apply=True creates the new module/package as well as writing the import."""
    source = "helpers.run()\n"
    backend, module = _generate_fixture(tmp_path, source)

    result = await backend.generate_code(str(module), 0, 0, kind, apply=True)

    assert result.applied is True
    assert (tmp_path / created).is_file()
    assert "import helpers" in module.read_text(encoding="utf-8")
    assert str(module.resolve()) in {str(Path(path).resolve()) for path in result.files_affected}
    # Post-apply diagnostics read every listed path, so folders are never listed.
    assert all(Path(path).is_file() for path in result.files_affected)
    assert (tmp_path / created).resolve() in {Path(op.path).resolve() for op in result.file_operations}


@pytest.mark.asyncio
async def test_generate_code_module_apply_keeps_existing_resource(tmp_path: Path) -> None:
    """A module that already exists is refused without touching it or the usage file."""
    source = "helpers.run()\n"
    backend, module = _generate_fixture(tmp_path, source)
    existing = tmp_path / "helpers.py"
    existing.write_text("KEEP = 1\n", encoding="utf-8")

    with pytest.raises(RopeError):
        await backend.generate_code(str(module), 0, 0, "module", apply=True)

    assert existing.read_text(encoding="utf-8") == "KEEP = 1\n"
    assert module.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["method", "Function", " function "])
async def test_generate_code_rejects_invalid_kind(tmp_path: Path, kind: str) -> None:
    source = "def main():\n    return compute(1, 2)\n"
    backend, module = _generate_fixture(tmp_path, source)

    with pytest.raises(ToolInputError, match=r"Unsupported generation kind.*\(parameter: kind\)$"):
        await backend.generate_code(str(module), 1, 11, kind, apply=False)

    assert module.read_text(encoding="utf-8") == source


def _resolved(path: str | None) -> Path | None:
    return None if path is None else Path(path).resolve()


def _file_ops(result: RefactorResult) -> list[tuple[str, Path | None, Path | None]]:
    return [(op.kind, _resolved(op.path), _resolved(op.new_path)) for op in result.file_operations]


def _move_fixture(tmp_path: Path, *, importer: bool) -> tuple[RopeBackend, Path, Path]:
    module = tmp_path / "mod.py"
    module.write_text("VALUE = 1\n", encoding="utf-8")
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "__init__.py").write_text("", encoding="utf-8")
    if importer:
        (tmp_path / "user.py").write_text("import mod\n\nprint(mod.VALUE)\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return backend, module, dest


@pytest.mark.asyncio
async def test_module_to_package_preview_lists_folder_and_move(tmp_path: Path) -> None:
    """Real rope: the preview names the new package folder and the module move, not an identity edit."""
    module = tmp_path / "pkgmod.py"
    module.write_text("VALUE = 1\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    result = await backend.module_to_package(str(module), apply=False)

    root = tmp_path.resolve()
    assert result.applied is False
    assert result.edits == []
    assert _file_ops(result) == [
        ("create_folder", root / "pkgmod", None),
        ("move", root / "pkgmod.py", root / "pkgmod" / "__init__.py"),
    ]
    assert [Path(path).resolve() for path in result.files_affected] == [root / "pkgmod" / "__init__.py"]
    assert module.is_file()
    assert not (tmp_path / "pkgmod").exists()


@pytest.mark.asyncio
async def test_module_to_package_apply_creates_package(tmp_path: Path) -> None:
    module = tmp_path / "pkgmod.py"
    module.write_text("VALUE = 1\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    result = await backend.module_to_package(str(module), apply=True)

    assert result.applied is True
    assert not module.exists()
    assert (tmp_path / "pkgmod" / "__init__.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert [Path(path).resolve() for path in result.files_affected] == [
        (tmp_path / "pkgmod" / "__init__.py").resolve(),
    ]


@pytest.mark.asyncio
async def test_move_module_preview_lists_move_without_importers(tmp_path: Path) -> None:
    """Real rope: a module nobody imports still reports its move in preview."""
    backend, module, dest = _move_fixture(tmp_path, importer=False)

    result = await backend.move_module(str(module), str(dest), apply=False)

    assert result.applied is False
    assert result.edits == []
    assert _file_ops(result) == [("move", module.resolve(), (dest / "mod.py").resolve())]
    assert [Path(path).resolve() for path in result.files_affected] == [(dest / "mod.py").resolve()]
    assert module.is_file()
    assert not (dest / "mod.py").exists()


@pytest.mark.asyncio
async def test_move_module_apply_moves_file_and_rewrites_importers(tmp_path: Path) -> None:
    """apply=True performs rope's move instead of writing only the importer edits."""
    backend, module, dest = _move_fixture(tmp_path, importer=True)
    user = tmp_path / "user.py"

    result = await backend.move_module(str(module), str(dest), apply=True)

    assert result.applied is True
    assert not module.exists()
    assert (dest / "mod.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert "dest.mod" in user.read_text(encoding="utf-8")
    assert _file_ops(result) == [("move", module.resolve(), (dest / "mod.py").resolve())]
    assert sorted(Path(path).resolve() for path in result.files_affected) == sorted(
        [(dest / "mod.py").resolve(), user.resolve()]
    )


@pytest.mark.asyncio
async def test_commit_change_stack_reports_file_operations(tmp_path: Path) -> None:
    """A move made under a change stack is kept on commit and listed in the committed result."""
    backend, module, dest = _move_fixture(tmp_path, importer=False)

    await backend.begin_change_stack()
    staged = await backend.move_module(str(module), str(dest), apply=True)
    committed = await backend.commit_change_stack()

    expected = [("move", module.resolve(), (dest / "mod.py").resolve())]
    assert _file_ops(staged) == expected
    assert _file_ops(committed) == expected
    assert [Path(path).resolve() for path in committed.files_affected] == [(dest / "mod.py").resolve()]
    assert not module.exists()
    assert (dest / "mod.py").is_file()


_HISTORY_SOURCE = "value = 1\nprint(value)\n"


def _history_fixture(tmp_path: Path) -> tuple[RopeBackend, Path]:
    module = tmp_path / "sample.py"
    module.write_text(_HISTORY_SOURCE, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return backend, module


@pytest.mark.asyncio
async def test_undo_on_empty_history_is_invalid_input(tmp_path: Path) -> None:
    """Empty undo history is the caller's state error, not a redacted backend failure."""
    backend, module = _history_fixture(tmp_path)

    with pytest.raises(ToolInputError, match=r"nothing to undo for count=1; the undo history holds 0"):
        await backend.undo()

    assert module.read_text(encoding="utf-8") == _HISTORY_SOURCE


@pytest.mark.asyncio
async def test_redo_on_empty_history_is_invalid_input(tmp_path: Path) -> None:
    backend, module = _history_fixture(tmp_path)

    with pytest.raises(ToolInputError, match=r"nothing to redo for count=1; the redo history holds 0"):
        await backend.redo()

    assert module.read_text(encoding="utf-8") == _HISTORY_SOURCE


@pytest.mark.asyncio
async def test_undo_count_beyond_history_undoes_nothing(tmp_path: Path) -> None:
    """A count larger than the history is rejected before the loop: no partial undo."""
    backend, module = _history_fixture(tmp_path)
    # A committed change stack records exactly one rope history entry.
    await backend.begin_change_stack()
    await backend.rename(str(module), 0, 0, "count", apply=True)
    await backend.commit_change_stack()
    renamed = module.read_text(encoding="utf-8")
    assert renamed == "count = 1\nprint(count)\n"

    with pytest.raises(ToolInputError, match=r"count=2; the undo history holds 1"):
        await backend.undo(2)

    assert module.read_text(encoding="utf-8") == renamed
    await backend.undo(1)
    assert module.read_text(encoding="utf-8") == _HISTORY_SOURCE


@pytest.mark.asyncio
async def test_commit_change_stack_without_begin_is_invalid_input(tmp_path: Path) -> None:
    backend, module = _history_fixture(tmp_path)

    with pytest.raises(ToolInputError, match=r"commit_change_stack: no active change stack"):
        await backend.commit_change_stack()

    assert module.read_text(encoding="utf-8") == _HISTORY_SOURCE


@pytest.mark.asyncio
async def test_rollback_change_stack_without_begin_is_invalid_input(tmp_path: Path) -> None:
    backend, module = _history_fixture(tmp_path)

    with pytest.raises(ToolInputError, match=r"rollback_change_stack: no active change stack"):
        await backend.rollback_change_stack()

    assert module.read_text(encoding="utf-8") == _HISTORY_SOURCE


@pytest.mark.asyncio
async def test_begin_change_stack_twice_is_invalid_input(tmp_path: Path) -> None:
    backend, module = _history_fixture(tmp_path)
    await backend.begin_change_stack()

    with pytest.raises(ToolInputError, match=r"begin_change_stack: a change stack is already active"):
        await backend.begin_change_stack()

    # The first stack is still active and usable; the project is unchanged.
    await backend.rollback_change_stack()
    assert module.read_text(encoding="utf-8") == _HISTORY_SOURCE


# ── Caller-input errors are ToolInputError naming the parameter (bl-0036) ──


@pytest.mark.parametrize(
    ("line", "character", "parameter"),
    [
        (-1, 0, "line"),
        (0, -1, "character"),
        (99, 0, "line"),
        (0, 99, "character"),
    ],
)
def test_position_errors_are_invalid_input(
    rope_backend: tuple[RopeBackend, Path], line: int, character: int, parameter: str,
) -> None:
    backend, module = rope_backend

    with pytest.raises(ToolInputError, match=rf"\(parameter: {parameter}\)$"):
        backend._position_to_offset(str(module), line, character)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_range_position_error_names_prefixed_parameter(
    rope_backend: tuple[RopeBackend, Path],
) -> None:
    backend, module = rope_backend

    with pytest.raises(ToolInputError, match=r"^end_line 99 is out of range.*\(parameter: end_line\)$"):
        await backend.extract_method(
            str(module),
            start_line=1,
            start_character=4,
            end_line=99,
            end_character=0,
            method_name="compute_value",
            apply=False,
        )


@pytest.mark.asyncio
async def test_path_outside_workspace_is_invalid_input(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "pkg").mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("value = 1\n", encoding="utf-8")
    backend = RopeBackend(_config(workspace))
    backend.initialize()

    with pytest.raises(ToolInputError, match=r"outside the workspace root.*\(parameter: file_path\)$"):
        await backend.rename(str(outside), 0, 0, "renamed", apply=False)
    with pytest.raises(ToolInputError, match=r"\(parameter: source_path\)$"):
        await backend.move_module(str(outside), str(workspace / "pkg"), apply=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "parameter"),
    [
        (SignatureOperation(op="add", index=0), "operations[0].name"),
        (SignatureOperation(op="remove"), "operations[0].index"),
        (SignatureOperation(op="reorder"), "operations[0].new_order"),
        (SignatureOperation(op="inline_default"), "operations[0].index"),
        (SignatureOperation(op="rename", index=0), "operations[0].new_name"),
        (SignatureOperation.model_construct(op="bogus"), "operations[0].op"),
        (SignatureOperation.model_construct(op="Normalize"), "operations[0].op"),
        (SignatureOperation.model_construct(op=" normalize "), "operations[0].op"),
    ],
)
async def test_change_signature_operation_errors_are_invalid_input(
    tmp_path: Path, operation: SignatureOperation, parameter: str,
) -> None:
    module = tmp_path / "sig.py"
    module.write_text("def f(a):\n    return a\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()

    with pytest.raises(ToolInputError, match=rf"\(parameter: {re.escape(parameter)}\)$"):
        await backend.change_signature(str(module), 0, 4, [operation], apply=False, correct_edits=_unchanged)

    assert module.read_text(encoding="utf-8") == "def f(a):\n    return a\n"


def _split_fixture(tmp_path: Path) -> tuple[RopeBackend, Path, Path, Path]:
    source = tmp_path / "source.py"
    alpha = tmp_path / "alpha.py"
    beta = tmp_path / "beta.py"
    source.write_text("class Alpha:\n    pass\n\nclass Beta:\n    pass\n", encoding="utf-8")
    alpha.write_text("", encoding="utf-8")
    beta.write_text("", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return backend, source, alpha, beta


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="UNC paths exist only on Windows")
@pytest.mark.parametrize("unc", [r"\\unc-srv\share\t.py", r"\\?\UNC\unc-srv\share\t.py", r"\\.\pipe\unc-srv"])
@pytest.mark.parametrize("position", ["target_modules", "source_file"])
async def test_split_module_rejects_unc_paths_before_resolving(tmp_path: Path, unc: str, position: str) -> None:
    """``target_modules`` keys and ``source_file`` reach ``resolve()`` through the sink, which refuses UNC first."""
    backend, source, alpha, _beta = _split_fixture(tmp_path)
    real_resolve = Path.resolve

    def guarded_resolve(self: Path, *args: object, **kwargs: object) -> Path:
        if "unc-srv" in str(self):
            raise AssertionError(f"resolve reached {self}")
        return real_resolve(self, *args, **kwargs)  # type: ignore[arg-type]

    source_arg, targets = (
        (str(source), {str(alpha): ["Alpha"], unc: ["Beta"]})
        if position == "target_modules"
        else (unc, {str(alpha): ["Alpha"], str(tmp_path / "beta.py"): ["Beta"]})
    )
    with (
        patch.object(Path, "resolve", guarded_resolve),
        pytest.raises(ToolInputError, match=rf"UNC or device-namespace path.*parameter: {position}"),
    ):
        await backend.split_module(source_arg, targets, apply=False)


@pytest.mark.asyncio
async def test_split_module_non_python_source_is_invalid_input(tmp_path: Path) -> None:
    backend, _source, alpha, beta = _split_fixture(tmp_path)
    notes = tmp_path / "notes.txt"
    notes.write_text("Alpha\n", encoding="utf-8")

    with pytest.raises(ToolInputError, match=r"must be an existing Python file.*\(parameter: source_file\)$"):
        await backend.split_module(str(notes), {str(alpha): ["Alpha"], str(beta): ["Beta"]}, apply=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("targets", "message"),
    [
        ({"alpha": ["Alpha"]}, "at least two target modules"),
        ({"alpha": ["Alpha"], "source": ["Beta"]}, "must differ from source_file"),
        ({"alpha": ["Alpha"], "beta": []}, "has no symbols"),
        ({"alpha": ["Alpha"], "beta": ["not valid"]}, "is not a valid Python identifier"),
        ({"alpha": ["Alpha"], "beta": ["class"]}, "is a Python keyword"),
        ({"alpha": ["Alpha"], "beta": ["\uff22eta"]}, "is not NFKC-normalized"),
        ({"alpha": ["Alpha"], "beta": ["Alpha"]}, "Duplicate split_module symbol"),
        ({"alpha": ["Alpha"], "outside": ["Beta"]}, "outside the workspace root"),
    ],
)
async def test_split_module_invalid_targets_are_invalid_input(
    tmp_path: Path, targets: dict[str, list[str]], message: str,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    backend, source, alpha, beta = _split_fixture(workspace)
    outside = tmp_path / "outside.py"
    outside.write_text("", encoding="utf-8")
    paths = {"source": source, "alpha": alpha, "beta": beta, "outside": outside}
    target_modules = {str(paths[key]): symbols for key, symbols in targets.items()}

    with pytest.raises(ToolInputError, match=rf"{message}.*\(parameter: target_modules\)$"):
        await backend.split_module(str(source), target_modules, apply=False)


@pytest.mark.asyncio
async def test_uninitialized_backend_stays_rope_error(tmp_path: Path) -> None:
    module = tmp_path / "calc.py"
    module.write_text("value = 1\n", encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))

    with pytest.raises(RopeError, match="rope backend is not initialized") as excinfo:
        await backend.rename(str(module), 0, 0, "renamed", apply=False)

    assert not isinstance(excinfo.value, ToolInputError)


# --- change_signature rename: body binding, call values, default (rope-signature-rename-bindings) ---


def _rename_backend(tmp_path: Path, files: dict[str, str]) -> RopeBackend:
    for name, text in files.items():
        (tmp_path / name).write_bytes(text.encode("utf-8"))
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    return backend


def _rename_op(index: int, new_name: str = "renamed", default: str | None = None) -> SignatureOperation:
    return SignatureOperation(op="rename", index=index, new_name=new_name, default=default)


def _edit_text(result: RefactorResult, module: Path) -> str:
    return next(e for e in result.edits if Path(e.file_path).resolve() == module.resolve()).new_text


@pytest.mark.asyncio
@pytest.mark.parametrize("apply", [False, True])
async def test_rename_keeps_body_binding_and_call_argument_values(tmp_path: Path, apply: bool) -> None:
    """Preview and apply rename the body binding and keep both call arguments."""
    source = "def f(a, b):\n    return a + b\n\n\nf(1, 2)\nf(1, b=3)\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    result = await backend.change_signature(str(module), 0, 4, [_rename_op(1)], apply=apply, correct_edits=_unchanged)
    expected = "def f(a, renamed):\n    return a + renamed\n\n\nf(1, 2)\nf(1, 3)\n"
    assert _edit_text(result, module) == expected
    assert module.read_text(encoding="utf-8") == (expected if apply else source)


@pytest.mark.asyncio
async def test_rename_keeps_the_original_default(tmp_path: Path) -> None:
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": "def f(a, b=5):\n    return a + b\n\n\nf(1)\nf(1, 2)\nf(b=7, a=1)\n"})
    result = await backend.change_signature(str(module), 0, 4, [_rename_op(1)], apply=False, correct_edits=_unchanged)
    assert _edit_text(result, module) == (
        "def f(a, renamed=5):\n    return a + renamed\n\n\nf(1)\nf(1, 2)\nf(1, 7)\n"
    )
    replaced = await backend.change_signature(
        str(module), 0, 4, [_rename_op(1, default="9")], apply=False, correct_edits=_unchanged
    )
    assert _edit_text(replaced, module).startswith("def f(a, renamed=9):")


@pytest.mark.asyncio
async def test_rename_updates_recursion_methods_and_other_files(tmp_path: Path) -> None:
    files = {
        "m.py": (
            "class C:\n    def m(self, a, b):\n        if a:\n            return self.m(a - 1, b=b)\n"
            "        return b\n\n\nC().m(1, b=2)\n"
        ),
        "other.py": "from m import C\n\nC().m(3, b=4)\nC().m(5, 6)\n",
    }
    backend = _rename_backend(tmp_path, files)
    # Position on a call site in another file: the definition module is still patched.
    result = await backend.change_signature(
        str(tmp_path / "other.py"), 2, 4, [_rename_op(2)], apply=False, correct_edits=_unchanged
    )
    assert _edit_text(result, tmp_path / "m.py") == (
        "class C:\n    def m(self, a, renamed):\n        if a:\n            return self.m(a - 1, renamed)\n"
        "        return renamed\n\n\nC().m(1, 2)\n"
    )
    assert _edit_text(result, tmp_path / "other.py") == "from m import C\n\nC().m(3, 4)\nC().m(5, 6)\n"


@pytest.mark.asyncio
async def test_rename_of_a_crlf_file_renames_body_and_calls(tmp_path: Path) -> None:
    """CRLF sources are spliced at the right byte offsets (rope hands over newline-normalized text)."""
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": "def f(a, b):\r\n    return b\r\n\r\n\r\nf(1, b=2)\r\n"})
    result = await backend.change_signature(str(module), 0, 4, [_rename_op(1)], apply=False, correct_edits=_unchanged)
    assert _edit_text(result, module).replace("\r\n", "\n") == "def f(a, renamed):\n    return renamed\n\n\nf(1, 2)\n"


@pytest.mark.asyncio
async def test_rename_locates_the_definition_when_a_call_above_it_changes_line_count(tmp_path: Path) -> None:
    source = "def g():\n    return f(1,\n             b=2)\n\n\ndef f(a, b):\n    return b\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    result = await backend.change_signature(str(module), 5, 4, [_rename_op(1)], apply=False, correct_edits=_unchanged)
    text = _edit_text(result, module)
    assert "def f(a, renamed):\n    return renamed\n" in text
    assert "f(1, 2)" in text


@pytest.mark.asyncio
async def test_two_renames_with_reorder_and_closures(tmp_path: Path) -> None:
    source = "def f(a, b):\n    def g():\n        return a, b\n    return g\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source + "\n\nf(1, 2)\n"})
    ops = [_rename_op(0, "x"), _rename_op(1, "y"), SignatureOperation(op="reorder", new_order=[1, 0])]
    result = await backend.change_signature(str(module), 0, 4, ops, apply=False, correct_edits=_unchanged)
    assert _edit_text(result, module) == (
        "def f(y, x):\n    def g():\n        return x, y\n    return g\n\n\nf(2, 1)\n"
    )


@pytest.mark.asyncio
async def test_rename_chain_collapses_and_removed_parameter_is_not_renamed(tmp_path: Path) -> None:
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": "def f(a, b):\n    return a + b\n"})
    chained = await backend.change_signature(
        str(module), 0, 4, [_rename_op(1, "mid"), _rename_op(1, "last")], apply=False, correct_edits=_unchanged
    )
    assert _edit_text(chained, module) == "def f(a, last):\n    return a + last\n"
    removed = await backend.change_signature(
        str(module), 0, 4, [_rename_op(1, "mid"), SignatureOperation(op="remove", index=1)], apply=False,
        correct_edits=_unchanged
    )
    assert _edit_text(removed, module) == "def f(a):\n    return a + b\n"


_REFUSED_RENAMES = [
    pytest.param(
        "def f(a, b):\n    def g():\n        nonlocal b\n    return g\n", [_rename_op(1)], "nonlocal", id="nonlocal"
    ),
    pytest.param("def f(a, b):\n    return b + renamed\n", [_rename_op(1)], "already used", id="new-name-in-body"),
    pytest.param("def f(a, b):\n    return locals(), b\n", [_rename_op(1)], "locals", id="locals"),
    pytest.param(
        "import sys\n\n\ndef f(a, b):\n    return sys._getframe().f_locals['b']\n",
        [_rename_op(1)],
        "reads local variables by name",
        id="frame",
    ),
    pytest.param(
        "def f(a, b):\n    return b\n", [_rename_op(0, "x"), _rename_op(1, "a")], "swap or cycle", id="swap"
    ),
    pytest.param(
        "def f(a, b, *, c):\n    return b + c\n", [_rename_op(1)], "keyword-only parameters", id="keyword-only"
    ),
    pytest.param(
        "def f(a, b):\n    return b\n",
        [_rename_op(1), SignatureOperation(op="add", index=2, name="b")],
        "reuses the old name",
        id="add-reuses-old-name",
    ),
    pytest.param(
        "def f(a, b):\n    return [x for x in a for b in x]\n",
        [_rename_op(1)],
        "differs from the original",
        id="comprehension-shadow",
    ),
    pytest.param(
        "def f(a, b):\n    return f'{b=}'\n", [_rename_op(1)], "differs from the original", id="fstring-debug"
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "ops", "message"), _REFUSED_RENAMES)
async def test_refused_rename_leaves_every_file_untouched_when_applied(
    tmp_path: Path, source: str, ops: list[SignatureOperation], message: str
) -> None:
    module = tmp_path / "m.py"
    caller = tmp_path / "caller.py"
    backend = _rename_backend(tmp_path, {"m.py": source, "caller.py": "from m import f\n\nf(1, 2)\n"})
    line = next(i for i, text in enumerate(source.splitlines()) if text.startswith("def f"))
    with pytest.raises(ToolInputError, match=message):
        await backend.change_signature(str(module), line, 4, ops, apply=True, correct_edits=_unchanged)
    assert module.read_text(encoding="utf-8") == source
    assert caller.read_text(encoding="utf-8") == "from m import f\n\nf(1, 2)\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ops", "parameter"),
    [
        ([_rename_op(9)], "operations[0].index"),
        ([_rename_op(1, "class")], "operations[0].new_name"),
        ([_rename_op(1, "a")], "operations[0].new_name"),
        ([_rename_op(1, "ﬁle")], "operations[0].new_name"),
        ([_rename_op(0, "x", default="1")], "operations[0].default"),
    ],
)
async def test_rename_rejects_invalid_targets(tmp_path: Path, ops: list[SignatureOperation], parameter: str) -> None:
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": "def f(a, b):\n    return b\n"})
    with pytest.raises(ToolInputError, match=re.escape(parameter)):
        await backend.change_signature(str(module), 0, 4, ops, apply=False, correct_edits=_unchanged)


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["add", "rename", "remove", "normalize"])
async def test_change_signature_refuses_async_functions(tmp_path: Path, op: str) -> None:
    """rope yields no edit (or drops the parameter) for ``async def``; every operation is refused."""
    source = "async def f(a, b):\n    return a + b\n\n\nasync def g():\n    return await f(1, 2)\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    operation = {
        "add": SignatureOperation(op="add", index=2, name="z", default="0"),
        "rename": _rename_op(1),
        "remove": SignatureOperation(op="remove", index=1),
        "normalize": SignatureOperation(op="normalize"),
    }[op]
    with pytest.raises(ToolInputError, match="async"):
        await backend.change_signature(str(module), 0, 10, [operation], apply=True, correct_edits=_unchanged)
    assert module.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
async def test_rename_of_a_file_with_a_byte_order_mark_is_never_partial(tmp_path: Path) -> None:
    """A BOM must never produce a partial rewrite: the rename is consistent or refused with the file untouched."""
    module = tmp_path / "m.py"
    raw = b"\xef\xbb\xbfdef f(a, b):\n    return b\n\n\nf(1, 2)\n"
    module.write_bytes(raw)
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    try:
        await backend.change_signature(str(module), 0, 4, [_rename_op(1)], apply=True, correct_edits=_unchanged)
    except ToolInputError:
        assert module.read_bytes() == raw
    else:
        assert module.read_text(encoding="utf-8-sig") == "def f(a, renamed):\n    return renamed\n\n\nf(1, 2)\n"


_BEHAVIOUR_SOURCES = [
    pytest.param(
        "def f(a, b):\n    before = b\n    r = [(b := x) for x in a]\n    return before, b\n",
        ([1, 2, 3], 0),
        id="walrus-in-comprehension",
    ),
    pytest.param(
        "def f(a, b):\n    match a:\n        case dict(b=1):\n            return b\n    return b\n",
        ({"b": 1}, 7),
        id="keyword-pattern",
    ),
    pytest.param("def f(a, b):\n    class C:\n        b = 4\n    return C.b + b\n", (0, 3), id="class-body-binding"),
    pytest.param("def f(a, b):\n    def g():\n        return a, b\n    return g()\n", (1, 2), id="closure"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "args"), _BEHAVIOUR_SOURCES)
async def test_applied_rename_behaves_like_the_original(tmp_path: Path, source: str, args: tuple[object, ...]) -> None:
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    before = tmp_path / "before.py"
    before.write_text(source, encoding="utf-8")
    expected = runpy.run_path(str(before))["f"](*args)
    await backend.change_signature(str(module), 0, 4, [_rename_op(1)], apply=True, correct_edits=_unchanged)
    assert runpy.run_path(str(module))["f"](*args) == expected


_SAME_NAME_DEFINITIONS = [
    pytest.param("def f(a, b):\n    return b\n\n\ndef f(a, b):\n    return b\n", 0, 4, id="redefinition"),
    pytest.param(
        "if True:\n    def f(a, b):\n        return b\nelse:\n    def f(a, b):\n        return -b\n",
        1,
        8,
        id="conditional",
    ),
    pytest.param(
        "from typing import overload\n\n\n@overload\ndef f(a, b): ...\n\n\n@overload\ndef f(a, b, c): ...\n\n\n"
        "def f(a, b, c=0):\n    return b\n",
        4,
        4,
        id="overload",
    ),
    pytest.param(
        "class C:\n    @property\n    def x(self):\n        return 1\n\n    @x.setter\n    def x(self, b):\n"
        "        self._x = b\n",
        6,
        8,
        id="property-setter",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "line", "character"), _SAME_NAME_DEFINITIONS)
async def test_rename_refuses_when_rope_also_rewrites_another_definition_with_the_name(
    tmp_path: Path, source: str, line: int, character: int
) -> None:
    """rope rewrites every same-named ``def`` header; their bodies would keep the old name, so the rename is refused."""
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    with pytest.raises(ToolInputError, match="another definition named"):
        await backend.change_signature(
            str(module), line, character, [_rename_op(1)], apply=True, correct_edits=_unchanged
        )
    assert module.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
async def test_rename_leaves_a_same_named_method_of_another_class_alone(tmp_path: Path) -> None:
    """Observed: rope rewrites only the method resolving to the target; ``B.m`` is untouched and not refused."""
    source = (
        "class A:\n    def m(self, a, b):\n        return b\n\n\n"
        "class B:\n    def m(self, a, b):\n        return b\n\n\n"
        "A().m(1, 2)\nB().m(1, 2)\n"
    )
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    result = await backend.change_signature(str(module), 1, 8, [_rename_op(2)], apply=False, correct_edits=_unchanged)
    assert _edit_text(result, module) == source.replace(
        "    def m(self, a, b):\n        return b\n\n\nclass B",
        "    def m(self, a, renamed):\n        return renamed\n\n\nclass B",
        1,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    ["import builtins\n    return builtins.locals(), b", "import builtins\n    return builtins.eval('b')"],
    ids=["builtins-locals", "builtins-eval"],
)
async def test_rename_refuses_attribute_spelled_dynamic_access(tmp_path: Path, body: str) -> None:
    source = f"def f(a, b):\n    {body}\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    with pytest.raises(ToolInputError, match="reads local variables by name"):
        await backend.change_signature(str(module), 0, 4, [_rename_op(1)], apply=True, correct_edits=_unchanged)
    assert module.read_text(encoding="utf-8") == source


# --- change_signature: every operation refuses a rewrite of another same-named definition ---

_ADD_Z = SignatureOperation(op="add", index=2, name="z", default="0")
_REMOVE_B_OP = SignatureOperation(op="remove", index=1)
_REORDER_OP = SignatureOperation(op="reorder", new_order=[1, 0])
_REDEFINITION = "def f(a, b):\n    return a\n\n\ndef f(a, b):\n    return b\n\n\nf(1, 2)\n"
_REDEFINITION_DEFAULTED = "def f(a, b=1):\n    return a\n\n\ndef f(a, b=1):\n    return b\n\n\nf(1)\n"
_OVERLOADED = (
    "from typing import overload\n\n\n@overload\ndef f(a, b): ...\n\n\n@overload\ndef f(a, b): ...\n\n\n"
    "def f(a, b):\n    return a\n\n\nf(1, 2)\n"
)
_PROPERTY = (
    "class C:\n    @property\n    def x(self):\n        return 1\n\n    @x.setter\n    def x(self, b):\n"
    "        self._x = b\n"
)
_CONDITIONAL = "if True:\n    def f(a, b):\n        return a\nelse:\n    def f(a, b):\n        return b\n\n\nf(1, 2)\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "line", "character", "operation"),
    [
        pytest.param(_REDEFINITION, 0, 4, _ADD_Z, id="redefinition-target-first-add"),
        pytest.param(_REDEFINITION, 4, 4, _ADD_Z, id="redefinition-target-last-add"),
        pytest.param(_REDEFINITION, 0, 4, _REMOVE_B_OP, id="redefinition-target-first-remove"),
        pytest.param(_REDEFINITION, 4, 4, _REMOVE_B_OP, id="redefinition-target-last-remove"),
        pytest.param(_REDEFINITION, 0, 4, _REORDER_OP, id="redefinition-reorder"),
        pytest.param(
            _REDEFINITION_DEFAULTED, 4, 4, SignatureOperation(op="inline_default", index=1),
            id="redefinition-inline-default",
        ),
        pytest.param(_CONDITIONAL, 1, 8, _REMOVE_B_OP, id="conditional-remove"),
        pytest.param(_CONDITIONAL, 4, 8, _ADD_Z, id="conditional-add"),
        pytest.param(_OVERLOADED, 4, 4, _REMOVE_B_OP, id="overload-stub-remove"),
        pytest.param(_OVERLOADED, 11, 4, _ADD_Z, id="overload-implementation-add"),
        pytest.param(_PROPERTY, 6, 8, _ADD_Z, id="property-setter-add"),
        pytest.param(
            _PROPERTY.replace("def x(self, b)", "def x(self, b=1)"), 6, 8,
            SignatureOperation(op="inline_default", index=1), id="property-setter-inline-default",
        ),
    ],
)
async def test_signature_operations_refuse_when_rope_rewrites_another_same_named_definition(
    tmp_path: Path, source: str, line: int, character: int, operation: SignatureOperation
) -> None:
    """rope gives every same-named ``def`` the target's header; no operation may write that, rename or not."""
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    with pytest.raises(ToolInputError, match=r"another definition named '[fx]'.*\(parameter: line\)$"):
        await backend.change_signature(str(module), line, character, [operation], apply=True, correct_edits=_unchanged)
    assert module.read_text(encoding="utf-8") == source


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(SignatureOperation(op="add", index=4, name="z", default="0"), id="add"),
        pytest.param(SignatureOperation(op="remove", index=2), id="remove"),
        pytest.param(SignatureOperation(op="reorder", new_order=[0, 2, 1, 3]), id="reorder"),
        pytest.param(SignatureOperation(op="inline_default", index=3), id="inline-default"),
    ],
)
@pytest.mark.parametrize("target", ["A", "B"])
async def test_signature_operations_leave_a_same_named_method_of_another_class_alone(
    tmp_path: Path, operation: SignatureOperation, target: str
) -> None:
    """Observed: rope rewrites only the method resolving to the target; the other class is not refused."""
    header = "    def m(self, a, b, c=1):\n        return b\n"
    source = f"class A:\n{header}\n\nclass B:\n{header}\n\nA().m(1, 2)\nB().m(1, 2)\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    result = await backend.change_signature(
        str(module), 1 if target == "A" else 6, 8, [operation], apply=False, correct_edits=_unchanged
    )
    other = "class B:\n" if target == "A" else "class A:\n"
    assert f"{other}{header}" in _edit_text(result, module)
    assert _edit_text(result, module).count("def m(self, a, b, c=1):") == 1


@pytest.mark.asyncio
async def test_identical_header_rewrite_of_unannotated_same_named_definitions_is_accepted(tmp_path: Path) -> None:
    """``normalize`` re-emits the same unannotated header: nothing differs, so nothing is refused."""
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": _REDEFINITION + "f(b=2, a=1)\n"})
    result = await backend.change_signature(
        str(module), 0, 4, [SignatureOperation(op="normalize")], apply=False, correct_edits=_unchanged
    )
    assert _edit_text(result, module).count("def f(a, b):") == 2
    assert _edit_text(result, module).endswith("f(1, 2)\nf(1, 2)\n")


@pytest.mark.asyncio
async def test_annotated_same_named_definition_is_refused_even_when_its_parameters_are_unchanged(
    tmp_path: Path,
) -> None:
    """rope drops annotations when it re-emits a header, so the other definition would lose them."""
    source = "def f(a: int, b):\n    return a\n\n\ndef f(a: int, b):\n    return b\n\n\nf(b=2, a=1)\n"
    module = tmp_path / "m.py"
    backend = _rename_backend(tmp_path, {"m.py": source})
    with pytest.raises(ToolInputError, match="another definition named 'f'"):
        await backend.change_signature(
            str(module), 0, 4, [SignatureOperation(op="normalize")], apply=True, correct_edits=_unchanged
        )
    assert module.read_text(encoding="utf-8") == source


# --- change_signature refuses keyword-only and positional-only targets (rope-signature-override-and-kwonly-gaps) ---

_SEPARATOR_OPERATIONS = [
    pytest.param(SignatureOperation(op="add", index=1, name="c"), id="add"),
    pytest.param(SignatureOperation(op="add", index=1, name="c", default="2"), id="add-default"),
    pytest.param(SignatureOperation(op="remove", index=0), id="remove"),
    pytest.param(SignatureOperation(op="reorder", new_order=[0]), id="reorder"),
    pytest.param(SignatureOperation(op="inline_default", index=1), id="inline-default"),
    pytest.param(SignatureOperation(op="rename", index=0, new_name="q"), id="rename"),
    pytest.param(SignatureOperation(op="normalize"), id="normalize"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", _SEPARATOR_OPERATIONS)
@pytest.mark.parametrize(
    ("source", "position", "kind"),
    [
        pytest.param("def f(a, *, k=1):\n    return a\n\n\nf(1, k=2)\n", (0, 4), "keyword-only", id="kwonly-default"),
        pytest.param(
            "def f(a, b=1, *, k, j=2):\n    return a\n\n\nf(1, k=2)\n", (0, 4), "keyword-only", id="kwonly-required"
        ),
        pytest.param("def f(*, k=1):\n    return k\n\n\nf(k=2)\n", (0, 4), "keyword-only", id="only-kwonly"),
        pytest.param(
            "class C:\n    def m(self, a, *, k=1):\n        return a\n\n\nC().m(1)\n",
            (1, 8),
            "keyword-only",
            id="method",
        ),
        pytest.param(
            "class C:\n    def __init__(self, a, *, k=1):\n        pass\n\n\nC(1)\n", (0, 6), "keyword-only",
            id="constructor-from-class-name",
        ),
        pytest.param("def f(a, b, /, c=1):\n    return a\n\n\nf(1, 2)\n", (0, 4), "positional-only", id="posonly"),
        pytest.param("def f(a=1, /, b=2):\n    return a\n\n\nf()\n", (0, 4), "positional-only", id="posonly-default"),
    ],
)
async def test_change_signature_refuses_keyword_only_and_positional_only_targets(
    tmp_path: Path, operation: SignatureOperation, source: str, position: tuple[int, int], kind: str
) -> None:
    """rope has no representation for ``*`` and ``/``: it emits unparseable headers or drops the ``/``."""
    with pytest.raises(ToolInputError, match=rf"{kind} parameters.*\(parameter: line\)$"):
        await _change_signature(tmp_path, source, [operation], line=position[0], character=position[1])

    assert (tmp_path / "m.py").read_text(encoding="utf-8") == source


@pytest.mark.asyncio
async def test_change_signature_still_rewrites_a_target_when_another_function_has_separators(tmp_path: Path) -> None:
    """Only the target's own parameters decide: a keyword-only or positional-only neighbour is irrelevant."""
    source = "def g(a, /, *, k):\n    return a\n\n\ndef f(a, b):\n    return a\n\n\nf(1, 2)\ng(1, k=2)\n"
    result = await _change_signature(tmp_path, source, [SignatureOperation(op="remove", index=1)], line=4)

    assert "def f(a):" in result.edits[0].new_text
    assert "def g(a, /, *, k):" in result.edits[0].new_text


async def _run_at(
    tmp_path: Path, source: str, needle: str, delta: int, tool: str, *arguments: str
) -> str:
    """Write *source*, run *tool* at ``needle + delta`` with ``apply=True`` and return the file."""
    module = tmp_path / "m.py"
    module.write_bytes(source.encode("utf-8"))
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    offset = source.index(needle) + delta
    line = source.count("\n", 0, offset)
    character = offset - (source.rfind("\n", 0, offset) + 1)
    await getattr(backend, tool)(str(module), line, character, *arguments, apply=True)
    return module.read_bytes().decode("utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "after", "default"),
    [
        pytest.param("def f(a: int = 2) -> int:", "def f(a: int = 2, p=K) -> int:", "", id="annotated"),
        pytest.param("def f(a, *, b=1):", "def f(a, *, b=1, p=K):", "", id="keyword-only"),
        pytest.param("def f(a, *args):", "def f(a, *args, p=K):", "", id="varargs"),
        pytest.param("def f(a, /):", "def f(a, /, p=K):", "", id="positional-only"),
        pytest.param("def f(a, **kw: int):", "def f(a, p=K, **kw: int):", "", id="annotated-kwargs"),
        pytest.param("def f(**kw):", "def f(p=K, **kw):", "", id="only-kwargs"),
        pytest.param("def f():", "def f(p=K):", "", id="no-parameters"),
        pytest.param("def f(\n    a,  # c)\n):", "def f(\n    a, p=K  # c)\n):", "", id="comment-and-comma"),
        pytest.param("def f(a=2**3):", "def f(a=2**3, p=K):", "", id="power-in-default"),
        pytest.param(
            "def f(a=lambda x, **k: 1):", "def f(a=lambda x, **k: 1, p=K):", "", id="kwargs-in-lambda-default"
        ),
        pytest.param("def f[T, **P](a: T):", "def f[T, **P](a: T, p=K):", "", id="param-spec"),
        pytest.param("def f[T=int, **P=[int]](a: T):", "def f[T=int, **P=[int]](a: T, p=K):", "", id="param-default"),
        pytest.param("def f(a):", "def f(a, p=7):", "7", id="explicit-default"),
    ],
)
async def test_introduce_parameter_keeps_the_header(tmp_path: Path, before: str, after: str, default: str) -> None:
    """The new parameter is inserted into the header; nothing else in the header changes."""
    source = f"K = 1\n{before}\n    return K\n"

    written = await _run_at(tmp_path, source, "return K", 7, "introduce_parameter", "p", default)

    assert written == f"K = 1\n{after}\n    return p\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "needle", "delta", "expected"),
    [
        pytest.param("def f(a): return {K: 1}\n", "{K", 1, "def f(a, p=K): return {p: 1}\n", id="dict-body"),
        pytest.param(
            "def f(a: K = K): return K\n", "return K", 7, "def f(a: K = K, p=K): return p\n", id="annotated"
        ),
    ],
)
async def test_introduce_parameter_keeps_a_one_line_header(
    tmp_path: Path, source: str, needle: str, delta: int, expected: str
) -> None:
    """A colon inside the header or body of a one-liner does not move the header/body boundary."""
    written = await _run_at(tmp_path, f"K = 1\n{source}", needle, delta, "introduce_parameter", "p", "")

    assert written == f"K = 1\n{expected}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "name", "default", "message"),
    [
        pytest.param("", "p", "1, q", "default_value", id="default-is-two-arguments"),
        pytest.param("", "p", "1)#", "default_value", id="default-closes-the-header"),
        pytest.param("", "c=0", "", "parameter_name", id="name-carries-a-default"),
        pytest.param("    global K\n", "K", "", "introduce_parameter.*does not compile", id="global-collision"),
    ],
)
async def test_introduce_parameter_refuses_output_that_cannot_compile(
    tmp_path: Path, body: str, name: str, default: str, message: str
) -> None:
    """A bad name or default, or a result that does not compile, is refused before anything is written."""
    source = f"K = 1\ndef f(a):\n{body}    return K\n"

    with pytest.raises(ToolInputError, match=message):
        await _run_at(tmp_path, source, "return K", 7, "introduce_parameter", name, default)

    _assert_untouched(tmp_path, {"m.py": source})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "source", "needle", "expected"),
    [
        pytest.param(
            "inline_parameter",
            "async def f(x=7):\n    return x\nf()\n",
            "x=",
            "async def f(x=7):\n    return x\nf(7)\n",
            id="async-default",
        ),
        pytest.param(
            "inline_parameter",
            "def f(a: int, b: int = 2) -> int:\n    return b\nf(1)\n",
            "b: int",
            "def f(a: int, b: int = 2) -> int:\n    return b\nf(1, 2)\n",
            id="annotated",
        ),
        pytest.param(
            "inline",
            "def f(a: int, b: int = 2, **kw: str):\n    return b\nf(1)\n",
            "b: int",
            "def f(a: int, b: int = 2, **kw: str):\n    return b\nf(1, 2)\n",
            id="annotated-through-inline-variable",
        ),
        pytest.param(
            "inline_parameter",
            "def f[T](a: T, b=2):\n    return b\nf(1)\n",
            "b=2",
            "def f[T](a: T, b=2):\n    return b\nf(1, 2)\n",
            id="generic",
        ),
        pytest.param(
            "inline_parameter",
            "\ufeffdef f(a, b=2):\n    return b\nf(1)\n",
            "b=2",
            "\ufeffdef f(a, b=2):\n    return b\nf(1, 2)\n",
            id="bom",
        ),
        pytest.param(
            "inline_parameter",
            "def f(a, b: dict = {'k': 1}) -> None: return {a: b}\nf(1)\n",
            "b:",
            "def f(a, b: dict = {'k': 1}) -> None: return {a: b}\nf(1, {'k': 1})\n",
            id="one-line",
        ),
    ],
)
async def test_inline_parameter_keeps_the_header(
    tmp_path: Path, tool: str, source: str, needle: str, expected: str
) -> None:
    """Call sites receive the default; the definition header keeps its annotations and type parameters."""
    assert await _run_at(tmp_path, source, needle, 0, tool) == expected


_TWO_DEFS = "def f(a, b=2):\n    return b\ndef f(a, b=3):\n    return b\nf(1)\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "needle", "delta", "message"),
    [
        pytest.param("def f(a, b=2, *r):\n    return b\nf(1)\n", "b=2", 0, r"\*args", id="varargs"),
        pytest.param("def f(a, *, b=2):\n    return b\nf(1)\n", "b=2", 0, "keyword-only", id="keyword-only-target"),
        pytest.param(
            "def f(a, b=2, *, c=3):\n    return b\nf(1)\n", "b=2", 0, "keyword-only", id="keyword-only-neighbour"
        ),
        pytest.param("def f(a, /, b=2):\n    return b\nf(1)\n", "b=2", 0, "positional-only", id="positional-only"),
        pytest.param(_TWO_DEFS, "b=2", 0, "same name", id="duplicate-def-cursor-in-header"),
        pytest.param(_TWO_DEFS, "return b", 7, "same name", id="duplicate-def-cursor-in-body"),
    ],
)
async def test_inline_parameter_refuses_signatures_it_cannot_keep(
    tmp_path: Path, source: str, needle: str, delta: int, message: str
) -> None:
    """A target rope cannot represent, or resolves to another definition, is refused and names the tool."""
    with pytest.raises(ToolInputError, match=f"inline_parameter.*{message}"):
        await _run_at(tmp_path, source, needle, delta, "inline_parameter")

    _assert_untouched(tmp_path, {"m.py": source})


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["", "\ufeff\n"], ids=["plain", "bom"])
async def test_inline_method_refuses_a_result_that_does_not_compile(tmp_path: Path, prefix: str) -> None:
    """Inlining an awaiting body at module level is refused, with or without a byte-order mark."""
    source = f"{prefix}async def f(a):\n    await a\n    return 1\nx = f(1)\n"

    with pytest.raises(ToolInputError, match="inline_method.*does not compile"):
        await _run_at(tmp_path, source, "f(a", 0, "inline_method")

    assert (tmp_path / "m.py").read_bytes() == source.encode("utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "needle", "delta", "public_name"),
    [
        ("inline_method", "f()", 0, "inline_method"),
        ("inline", "await f()", 6, "inline_variable"),
        ("inline_parameter", "f()", 0, "inline_parameter"),
    ],
)
async def test_inline_refuses_async_body_that_would_await_an_integer(
    tmp_path: Path, tool: str, needle: str, delta: int, public_name: str
) -> None:
    source = "async def f():\n    return 1\n\nasync def g():\n    return await f()\n"

    with pytest.raises(ToolInputError, match=f"{public_name}.*async function body"):
        await _run_at(tmp_path, source, needle, delta, tool)

    _assert_untouched(tmp_path, {"m.py": source})


@pytest.mark.asyncio
async def test_transaction_inline_step_refuses_and_names_the_transaction(tmp_path: Path) -> None:
    """A transaction step reaching a refused signature aborts and leaves the file as it was."""
    source = "def f(a, b=2, *, c=3):\n    return b\nf(1)\n"
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    backend = RopeBackend(_config(tmp_path))
    backend.initialize()
    step = {"file_path": str(tmp_path / "m.py"), "line": 0, "character": 9}

    result = await backend.apply_transaction([("inline_method", step)])

    assert result["committed"] is False
    assert re.search("refactor_transaction.*keyword-only", result["error"])
    _assert_untouched(tmp_path, {"m.py": source})
