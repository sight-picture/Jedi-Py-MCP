"""Unit tests for the Jedi backend implementation."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jedi  # type: ignore[import-untyped]
import pytest

from python_refactor_mcp.backends import jedi_backend as jedi_backend_module
from python_refactor_mcp.backends.jedi_backend import JediBackend
from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import ConfigError, JediError
from python_refactor_mcp.util.shared import is_network_or_device_path
from tests.helpers import Gate, make_config, start_before_timeout, until


@pytest.fixture
def jedi_backend(tmp_path: Path) -> tuple[JediBackend, Path]:
    """Create an initialized Jedi backend with a simple fixture module."""
    source = (
        "class MyThing:\n"
        "    pass\n\n"
        "def make_thing() -> MyThing:\n"
        "    item = MyThing()\n"
        "    return item\n"
    )
    module = tmp_path / "example.py"
    module.write_text(source, encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = JediBackend(config)
    backend.initialize()
    return backend, module


@pytest.mark.asyncio
async def test_get_references_finds_constructor_and_definition(jedi_backend: tuple[JediBackend, Path]) -> None:
    """References include definition and call site for a class name."""
    backend, module = jedi_backend

    references = await backend.get_references(str(module), 4, 11)

    assert len(references) >= 2
    assert all(ref.file_path == str(module.resolve()) for ref in references)


@pytest.mark.asyncio
async def test_goto_definition_returns_class_location(jedi_backend: tuple[JediBackend, Path]) -> None:
    """Goto definition resolves usage to class definition location."""
    backend, module = jedi_backend

    definitions = await backend.goto_definition(str(module), 4, 11)

    assert definitions
    class_location = definitions[0]
    assert class_location.file_path == str(module.resolve())
    assert class_location.range.start.line == 0


@pytest.mark.asyncio
async def test_infer_type_returns_typeinfo(jedi_backend: tuple[JediBackend, Path]) -> None:
    """Type inference returns a Jedi-backed TypeInfo model."""
    backend, module = jedi_backend

    type_info = await backend.infer_type(str(module), 5, 11)

    assert type_info is not None
    assert type_info.source == "jedi"
    assert type_info.type_string


@pytest.mark.asyncio
async def test_line_conversion_is_zero_based(jedi_backend: tuple[JediBackend, Path]) -> None:
    """Location models returned from Jedi use 0-based line numbers."""
    backend, module = jedi_backend

    definitions = await backend.goto_definition(str(module), 4, 11)

    assert definitions
    assert definitions[0].range.start.line == 0
    assert definitions[0].range.start.character == 6


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "cursor", "name", "position"),
    [
        (None, (4, 6), "make_thing", (3, 4)),
        (None, (1, 6), "MyThing", (0, 6)),
        (
            "class Worker:\n    async   def \\\n          run(self):\n        return 42\n",
            (3, 10),
            "run",
            (2, 10),
        ),
    ],
)
async def test_get_context_fallback_matches_jedi_definition_name_position(
    jedi_backend: tuple[JediBackend, Path],
    monkeypatch: pytest.MonkeyPatch,
    source: str | None,
    cursor: tuple[int, int],
    name: str,
    position: tuple[int, int],
) -> None:
    """The AST fallback points to the definition name, even across a continued header."""
    backend, module = jedi_backend
    if source is not None:
        module.write_text(source, encoding="utf-8")

    context = await backend.get_context(str(module), *cursor)
    assert context is not None and context.full_name
    assert context.name == name
    assert (context.line, context.character) == position

    monkeypatch.setattr(jedi.Script, "get_context", lambda self, **kwargs: SimpleNamespace(type="module", name=""))
    fallback = await backend.get_context(str(module), *cursor)
    assert fallback is not None
    assert fallback.name == context.name
    assert (fallback.line, fallback.character) == (context.line, context.character)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "keyword", "name_column", "force_module"),
    [
        ("def f(x):\n    \\\nassert x\nassert True\n", (2, 0), 4, False),
        ("def f(x):\n    assert x\nassert True\n", (1, 4), 4, True),
        ("async def f(π): assert π\nassert True\n", (0, 16), 10, True),
    ],
)
async def test_get_context_recovers_assert_scope_without_changing_module_scope(
    jedi_backend: tuple[JediBackend, Path],
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    keyword: tuple[int, int],
    name_column: int,
    force_module: bool,
) -> None:
    backend, module = jedi_backend
    module.write_text(source, encoding="utf-8")
    path = str(module.resolve())
    line, column = keyword
    expression = await backend.get_context(path, line, column + 7)
    if force_module:
        named_module = SimpleNamespace(type="module", name="example", full_name="example")
        monkeypatch.setattr(jedi.Script, "get_context", lambda self, **kwargs: named_module)

    statement = await backend.get_context(path, line, column)
    for scope in (statement, expression):
        assert scope is not None
        assert (scope.kind, scope.name, scope.file_path) == ("function", "f", path)
        assert (scope.line, scope.character) == (0, name_column)

    for module_line in (0, line + 1):
        scope = await backend.get_context(path, module_line, 0)
        assert scope is not None
        assert (scope.kind, scope.name, scope.full_name) == ("module", "example", "example")
        assert (scope.file_path, scope.line, scope.character) == (path, 0, 0)


@pytest.mark.asyncio
async def test_get_signatures_returns_signature_info(jedi_backend: tuple[JediBackend, Path]) -> None:
    """Jedi signatures API returns a structured signature model at call sites."""
    backend, module = jedi_backend
    sig_module = module.parent / "sig_example.py"
    sig_module.write_text(
        "def greet(name: str, times: int) -> str:\n"
        "    return name * times\n"
        "\n"
        "value = greet(\n",
        encoding="utf-8",
    )

    signature = await backend.get_signatures(str(sig_module), 3, 13)

    if signature is not None:
        assert signature.label.startswith("greet")


_UNC_ENV = r"\\server\share\venv"
_DEVICE_ENV = r"\\.\pipe\conda"
_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="UNC and device paths are Windows-only")

# (VIRTUAL_ENV, CONDA_PREFIX); "local" becomes a directory under tmp_path.
_AMBIENT_CASES = [
    pytest.param((_UNC_ENV, "local"), id="unc-venv-local-conda"),
    pytest.param(("local", _DEVICE_ENV), id="local-venv-device-conda"),
    pytest.param((_UNC_ENV, None), id="unc-venv-only"),
    pytest.param((None, _UNC_ENV), id="unc-conda-only"),
]


def _interpreter_in(environment: str) -> str:
    """Return the interpreter the fake Jedi environment reports for *environment*."""
    return environment if environment.endswith(".exe") else os.path.join(environment, "Scripts", "python.exe")


@dataclass
class _AmbientSetup:
    """An uninitialized backend plus what the ambient-environment fakes observed."""

    backend: JediBackend
    local_interpreters: list[str]
    blocked_probes: list[str]


@pytest.fixture
def ambient_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[_AmbientSetup]:
    """Set both ambient variables and record filesystem probes of blocked values.

    Blocked values are answered without delegating, and Jedi environment creation is
    faked, so no case can reach a real share or device.
    """
    blocked_probes: list[str] = []
    local_interpreters: list[str] = []
    for name, value in zip(("VIRTUAL_ENV", "CONDA_PREFIX"), request.param, strict=True):
        if value is None:
            monkeypatch.delenv(name, raising=False)
            continue
        if value == "local":
            value = str(tmp_path / name.lower())
            local_interpreters.append(_interpreter_in(value))
        monkeypatch.setenv(name, value)

    def recording(real: Callable[..., Any], blocked_answer: Callable[[str], object]) -> Callable[..., Any]:
        def probe(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, str | os.PathLike) and is_network_or_device_path(str(path)):
                blocked_probes.append(str(path))
                return blocked_answer(str(path))
            return real(path, *args, **kwargs)

        return probe

    def fake_create_environment(path: str, *, safe: bool = True) -> SimpleNamespace:
        return SimpleNamespace(executable=_interpreter_in(str(path)), path=str(path), version_info=(3, 14, 0))

    def no_detected_python(workspace_root: Path) -> tuple[Path, Path | None]:
        raise ConfigError("no interpreter")

    monkeypatch.setattr(os.path, "realpath", recording(os.path.realpath, lambda path: path))
    monkeypatch.setattr(os.path, "isfile", recording(os.path.isfile, lambda path: False))
    monkeypatch.setattr(os.path, "exists", recording(os.path.exists, lambda path: False))
    for target in ("jedi", "jedi.api.environment", "jedi.api.project"):
        monkeypatch.setattr(f"{target}.create_environment", fake_create_environment)
    monkeypatch.setattr(jedi, "find_system_environments", lambda: [])
    monkeypatch.setattr("python_refactor_mcp.util.python_detect.detect_python", no_detected_python)

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    jedi.api.environment._get_cached_default_environment.clear_cache()
    yield _AmbientSetup(JediBackend(config), local_interpreters, blocked_probes)
    jedi.api.environment._get_cached_default_environment.clear_cache()


@_WINDOWS_ONLY
@pytest.mark.parametrize("ambient_setup", _AMBIENT_CASES, indirect=True)
def test_implicit_project_environment_skips_network_or_device_values(ambient_setup: _AmbientSetup) -> None:
    """Without a venv, the project environment comes from a local value or this interpreter."""
    ambient_setup.backend.initialize()

    environment = ambient_setup.backend._require_project().get_environment()

    assert ambient_setup.blocked_probes == []
    assert environment.executable == next(iter(ambient_setup.local_interpreters), sys.executable)


@_WINDOWS_ONLY
@pytest.mark.asyncio
@pytest.mark.parametrize("ambient_setup", _AMBIENT_CASES, indirect=True)
async def test_list_environments_skips_network_or_device_values(ambient_setup: _AmbientSetup) -> None:
    """Listing reports only the local ambient environments and never probes the others."""
    environments = await ambient_setup.backend.list_environments()

    assert ambient_setup.blocked_probes == []
    assert [environment.path for environment in environments] == ambient_setup.local_interpreters


@pytest.mark.parametrize("how", ["running", "timeout", "cancel"])
async def test_jedi_calls_run_one_at_a_time_across_workspaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Guards: Jedi state is process-wide, so no call starts until the running one returns."""
    backends: list[tuple[JediBackend, str]] = []
    for name in ("a", "b"):
        root = tmp_path / name
        root.mkdir()
        module = root / "m.py"
        module.write_text("x = 1\n", encoding="utf-8")
        backend = JediBackend(make_config(root))
        backend.initialize()
        backends.append((backend, str(module)))
    (first_backend, first_module), (second_backend, second_module) = backends
    gate = Gate()
    monkeypatch.setattr(jedi.Script, "get_names", gate)
    try:
        first_backend._timeout = 0.05 if how == "timeout" else 30.0
        second_backend._timeout = 30.0
        with monkeypatch.context() as patch:
            if how == "timeout":
                start_before_timeout(patch, jedi_backend_module._JEDI_EXECUTOR, gate.entered)
            first = asyncio.ensure_future(first_backend.get_names(first_module))
            await until(gate.entered.is_set)
        if how == "cancel":
            first.cancel()
        if how != "running":
            with pytest.raises(asyncio.CancelledError if how == "cancel" else JediError):
                await first
        second = asyncio.ensure_future(second_backend.get_names(second_module))

        assert not await asyncio.to_thread(gate.entered_again.wait, 0.5)
    finally:
        gate.open.set()
    assert await second == []
    if how == "running":
        assert await first == []
    assert gate.events == ["enter1", "exit1", "enter2", "exit2"]
