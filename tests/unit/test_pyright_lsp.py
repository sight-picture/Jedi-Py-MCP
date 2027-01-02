"""Unit tests for LSP transport and Pyright backend behavior."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from python_refactor_mcp.backends.pyright_lsp import PyrightLSPClient, path_to_uri, uri_to_path
from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import LspFeatureUnsupportedError, PyrightError, ToolInputError
from python_refactor_mcp.models import CallHierarchyItem, Position, Range, TypeHierarchyItem
from python_refactor_mcp.tools.analysis.diagnostics import get_diagnostics, get_workspace_diagnostics
from python_refactor_mcp.tools.search._helpers import open_target_files
from python_refactor_mcp.util.lsp_client import (
    JSONDict,
    JSONValue,
    LSPClient,
    encode_lsp_message,
    read_lsp_message,
)
from tests.helpers import make_config


class FakeLSPClient:
    """Simple fake transport for Pyright backend unit tests."""

    def __init__(self, responses: dict[str, JSONDict | None] | None = None) -> None:
        self._responses = responses or {}
        self.notifications: list[tuple[str, dict[str, JSONValue]]] = []
        self.requests: list[tuple[str, dict[str, JSONValue]]] = []
        self.handlers: dict[str, object] = {}

    def is_alive(self) -> bool:
        return True

    def register_notification_handler(self, method: str, handler: object) -> None:
        self.handlers[method] = handler

    async def start(self, command: list[str]) -> None:
        _ = command

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        self.requests.append((method, params))
        return self._responses.get(method, {"jsonrpc": "2.0", "id": 1, "result": None}) or {
            "jsonrpc": "2.0",
            "id": 1,
            "result": None,
        }

    async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
        self.notifications.append((method, params))

    async def shutdown(self) -> None:
        return


class LSPClientHarness(LSPClient):
    """Test helper exposing narrow wrappers around protected internals."""

    def add_pending_future(self, request_id: int, future: asyncio.Future[JSONDict]) -> None:
        """Attach a pending future keyed by request id."""
        self._pending[request_id] = future

    async def route_message(self, message: JSONDict) -> None:
        """Route a decoded message through the internal dispatcher."""
        await self._route_message(message)

    def pending_count(self) -> int:
        """Return the number of request futures still owned by the client."""
        return len(self._pending)

    def set_subprocess_manager(self, manager: Any) -> None:
        """Replace the subprocess manager with a narrow transport fake."""
        self._subprocess_mgr = manager


class PyrightClientHarness(PyrightLSPClient):
    """Test helper allowing transport replacement without external protected access."""

    def set_client(self, client: LSPClient) -> None:
        """Replace the transport client used by the backend."""
        self._client = client


@pytest.mark.asyncio
async def test_lsp_message_framing_round_trip() -> None:
    """Verify LSP message framing can be encoded and decoded."""
    payload: JSONDict = {"jsonrpc": "2.0", "id": 1, "method": "test", "params": {"a": 1}}
    encoded = encode_lsp_message(payload)

    reader = asyncio.StreamReader()
    reader.feed_data(encoded)
    reader.feed_eof()

    decoded = await read_lsp_message(reader)
    assert decoded == payload


@pytest.mark.asyncio
async def test_request_response_id_correlation() -> None:
    """Verify pending request futures resolve by matching response id."""
    client = LSPClientHarness()

    loop = asyncio.get_running_loop()
    future: asyncio.Future[JSONDict] = loop.create_future()
    client.add_pending_future(22, future)

    await client.route_message({"jsonrpc": "2.0", "id": 22, "result": {"ok": True}})
    result = await future
    assert result["result"] == {"ok": True}


@pytest.mark.asyncio
async def test_request_response_id_correlation_with_string_id() -> None:
    """Verify pending request futures resolve when server returns string numeric ids."""
    client = LSPClientHarness()

    loop = asyncio.get_running_loop()
    future: asyncio.Future[JSONDict] = loop.create_future()
    client.add_pending_future(23, future)

    await client.route_message({"jsonrpc": "2.0", "id": "23", "result": {"ok": True}})
    result = await future
    assert result["result"] == {"ok": True}


def _written_responses(process: MagicMock) -> list[JSONDict]:
    """Decode every LSP frame the fake process stdin received."""
    decoded: list[JSONDict] = []
    for call in process.stdin.write.call_args_list:
        _, _, body = call.args[0].partition(b"\r\n\r\n")
        decoded.append(json.loads(body))
    return decoded


def _client_with_fake_stdin() -> tuple[LSPClientHarness, MagicMock]:
    client = LSPClientHarness()
    process = MagicMock()
    process.stdin = MagicMock()
    process.stdin.drain = AsyncMock()
    manager = MagicMock()
    manager.process = process
    client.set_subprocess_manager(manager)
    return client, process


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_fields", "expected_result"),
    [
        pytest.param(
            {
                "params": {
                    "items": [
                        {"section": "python", "scopeUri": "file:///workspace/one.py"},
                        {"section": "python.analysis", "scopeUri": "file:///workspace/two.py"},
                        {"section": "pyright", "scopeUri": "file:///workspace/three.py"},
                    ]
                }
            },
            [None, None, None],
            id="multiple-items",
        ),
        pytest.param({"params": {"items": [{"section": "python"}]}}, [None], id="one-item"),
        pytest.param({"params": {"items": []}}, [], id="empty-items"),
        pytest.param({"params": {}}, [], id="missing-items"),
        pytest.param({"params": {"items": "python"}}, [], id="string-items"),
        pytest.param({"params": {"items": {"section": "python"}}}, [], id="object-items"),
        pytest.param({}, [], id="missing-params"),
        pytest.param({"params": ["python"]}, [], id="non-object-params"),
    ],
)
async def test_server_request_sharing_pending_id_is_answered(
    request_fields: JSONDict,
    expected_result: list[JSONValue],
) -> None:
    """Answer configuration requests without disturbing pending client requests or notifications."""
    client, process = _client_with_fake_stdin()
    future: asyncio.Future[JSONDict] = asyncio.get_running_loop().create_future()
    client.add_pending_future(7, future)
    received: list[JSONDict] = []

    async def _handler(params: JSONDict) -> None:
        received.append(params)

    client.register_notification_handler("textDocument/publishDiagnostics", _handler)
    await client.route_message(
        {"jsonrpc": "2.0", "id": 7, "method": "workspace/configuration", **request_fields}
    )

    assert not future.done()
    assert client.pending_count() == 1
    expected_response = [{"jsonrpc": "2.0", "id": 7, "result": expected_result}]
    assert _written_responses(process) == expected_response

    diagnostics: JSONDict = {"uri": "file:///workspace/one.py", "diagnostics": []}
    await client.route_message(
        {"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": diagnostics}
    )
    assert received == [diagnostics]
    assert _written_responses(process) == expected_response

    response: JSONDict = {"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}
    await client.route_message(response)
    assert future.done()
    assert future.result() == response
    assert client.pending_count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "params"),
    [
        pytest.param("window/workDoneProgress/create", {"token": "indexing"}, id="progress"),
        pytest.param(
            "client/registerCapability",
            {"registrations": [{"id": "watched-files", "method": "workspace/didChangeWatchedFiles"}]},
            id="capability-registration",
        ),
    ],
)
async def test_server_request_with_non_numeric_string_id_is_answered(method: str, params: JSONDict) -> None:
    """A server request whose id is not a numeric key still gets its response."""
    client, process = _client_with_fake_stdin()
    await client.route_message({"jsonrpc": "2.0", "id": "req-1", "method": method, "params": params})
    assert _written_responses(process) == [{"jsonrpc": "2.0", "id": "req-1", "result": None}]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_id", [True, 1.5, {"id": 1}, [1]], ids=["bool", "float", "dict", "list"])
async def test_method_message_with_malformed_id_is_never_routed_as_response_or_notification(
    bad_id: JSONValue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A message carrying ``method`` is dropped when its id is not an LSP id: not a response, not a notification."""
    client, process = _client_with_fake_stdin()
    future: asyncio.Future[JSONDict] = asyncio.get_running_loop().create_future()
    client.add_pending_future(1, future)
    received: list[JSONDict] = []

    async def _handler(params: JSONDict) -> None:
        received.append(params)

    client.register_notification_handler("custom/request", _handler)

    with caplog.at_level("WARNING"):
        await client.route_message({"jsonrpc": "2.0", "id": bad_id, "method": "custom/request", "params": {"a": 1}})

    assert [record.getMessage() for record in caplog.records] == [
        f"Dropping server message custom/request with malformed id of type {type(bad_id).__name__}"
    ]
    assert not future.done()
    assert client.pending_count() == 1
    assert received == []
    assert _written_responses(process) == []


@pytest.mark.asyncio
async def test_notification_routing() -> None:
    """Verify notifications are dispatched to registered handlers."""
    client = LSPClientHarness()
    received: list[JSONDict] = []

    async def _handler(params: JSONDict) -> None:
        received.append(params)

    client.register_notification_handler("textDocument/publishDiagnostics", _handler)

    await client.route_message(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": "file:///tmp/a.py", "diagnostics": []},
        }
    )

    assert received == [{"uri": "file:///tmp/a.py", "diagnostics": []}]


@pytest.mark.asyncio
async def test_request_write_failure_does_not_orphan_pending_future() -> None:
    """A transport failure before awaiting the response still releases request state."""
    client = LSPClientHarness()
    process = MagicMock()
    process.stdin = MagicMock()
    process.stdin.drain = AsyncMock(side_effect=BrokenPipeError("closed"))
    manager = MagicMock()
    manager.require_process.return_value = process
    client.set_subprocess_manager(manager)

    with pytest.raises(BrokenPipeError, match="closed"):
        await client.send_request("shutdown", {})

    assert client.pending_count() == 0


def test_windows_uri_conversion_round_trip() -> None:
    """Verify URI/path conversion handles Windows drive-letter URIs."""
    uri = "file:///c:/repo/main.py"
    path = uri_to_path(uri)

    if os.name == "nt":
        assert path.endswith("repo\\main.py")
    else:
        assert path.endswith("c:/repo/main.py") or path.endswith("C:/repo/main.py")

    converted = path_to_uri(path)
    assert converted.lower().startswith("file:///")


@pytest.mark.asyncio
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["LF", "CRLF"])
async def test_ensure_file_open_deduplicates(tmp_path: Path, newline: str) -> None:
    """Open once and preserve disk line endings on both open and change."""
    sample = tmp_path / "sample.py"
    initial = f"x = 1{newline}"
    sample.write_text(initial, encoding="utf-8", newline="")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient()
    backend.set_client(cast(LSPClient, fake_client))

    await backend.ensure_file_open(str(sample))
    await backend.ensure_file_open(str(sample))

    did_open_calls = [name for name, _ in fake_client.notifications if name == "textDocument/didOpen"]
    assert len(did_open_calls) == 1
    document = fake_client.notifications[0][1]["textDocument"]
    assert isinstance(document, dict)
    assert document["text"] == initial

    # An edit on disk is re-synchronized by the next open, not ignored.
    edited = f"x = 2{newline}"
    sample.write_text(edited, encoding="utf-8", newline="")
    await backend.ensure_file_open(str(sample))

    assert [name for name, _ in fake_client.notifications] == ["textDocument/didOpen", "textDocument/didChange"]
    assert fake_client.notifications[1][1]["contentChanges"] == [{"text": edited}]


@pytest.mark.asyncio
async def test_call_hierarchy_mapping_uses_incoming_and_outgoing_payloads(tmp_path: Path) -> None:
    """Verify call hierarchy request payloads are formed correctly."""
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )

    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "callHierarchy/incomingCalls": {
                "jsonrpc": "2.0",
                "id": 2,
                "result": [
                    {
                        "from": {
                            "name": "caller",
                            "kind": 12,
                            "uri": path_to_uri(str(tmp_path / "a.py")),
                            "range": {
                                "start": {"line": 1, "character": 0},
                                "end": {"line": 1, "character": 6},
                            },
                        }
                    },
                    {
                        "from": {
                            "name": "caller_without_range",
                            "kind": 12,
                            "uri": path_to_uri(str(tmp_path / "a.py")),
                        }
                    },
                ],
            },
            "callHierarchy/outgoingCalls": {
                "jsonrpc": "2.0",
                "id": 3,
                "result": [
                    {
                        "to": {
                            "name": "callee",
                            "kind": 12,
                            "uri": path_to_uri(str(tmp_path / "b.py")),
                            "range": {
                                "start": {"line": 2, "character": 0},
                                "end": {"line": 2, "character": 6},
                            },
                        }
                    }
                ],
            },
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    item = CallHierarchyItem(
        name="target",
        kind="function",
        file_path=str(tmp_path / "c.py"),
        range=Range(start=Position(line=0, character=0), end=Position(line=0, character=6)),
    )

    incoming = await backend.get_incoming_calls(item)
    outgoing = await backend.get_outgoing_calls(item)

    assert incoming and incoming[0].name == "caller"
    assert incoming[1].name == "caller_without_range"
    assert incoming[1].range == Range(start=Position(line=0, character=0), end=Position(line=0, character=0))
    assert outgoing and outgoing[0].name == "callee"


@pytest.mark.asyncio
async def test_document_symbol_mapping_returns_outline_items(tmp_path: Path) -> None:
    """Verify documentSymbol payloads map into hierarchical outline items."""
    sample = tmp_path / "sample.py"
    sample.write_text("def f():\n    pass\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/documentSymbol": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [
                    {
                        "name": "f",
                        "kind": 12,
                        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 1, "character": 0}},
                        "selectionRange": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 5}},
                    },
                    {
                        "name": "incomplete",
                        "kind": 12,
                        "range": {"end": {"line": 3, "character": 5}},
                    },
                    {
                        "name": "needs_coordinate_defaults",
                        "kind": 12,
                        "range": {"start": {"line": 2.9}, "end": {"line": 4, "character": 7}},
                    },
                ],
            }
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    result = await backend.get_document_symbols(str(sample))

    assert [item.name for item in result] == ["f", "incomplete", "needs_coordinate_defaults"]
    assert [item.range for item in result] == [
        Range(start=Position(line=0, character=0), end=Position(line=1, character=0)),
        Range(start=Position(line=0, character=0), end=Position(line=0, character=0)),
        Range(start=Position(line=2, character=0), end=Position(line=4, character=7)),
    ]


@pytest.mark.asyncio
async def test_completion_mapping_returns_items(tmp_path: Path) -> None:
    """Verify completion responses are mapped to completion models."""
    sample = tmp_path / "sample.py"
    sample.write_text("value.\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/completion": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "items": [
                        {
                            "label": "append",
                            "kind": 6,
                            "detail": "(value: object) -> None",
                            "insertText": "append",
                            "documentation": {"value": "Append an item."},
                        }
                    ]
                },
            }
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    result = await backend.get_completions(str(sample), 0, 6)

    assert len(result) == 1
    assert result[0].label == "append"


@pytest.mark.asyncio
async def test_signature_help_mapping_returns_active_signature(tmp_path: Path) -> None:
    """Verify signature help responses map to project models."""
    sample = tmp_path / "sample.py"
    sample.write_text("func(\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/signatureHelp": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "activeSignature": 0,
                    "activeParameter": 1,
                    "signatures": [
                        {
                            "label": "func(a: int, b: str)",
                            "documentation": {"value": "doc"},
                            "parameters": [
                                {"label": "a: int"},
                                {"label": "b: str"},
                            ],
                        }
                    ],
                },
            }
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    result = await backend.get_signature_help(str(sample), 0, 5)

    assert result is not None
    assert result.active_parameter == 1
    assert result.parameters[1].label == "b: str"


@pytest.mark.asyncio
async def test_workspace_symbol_mapping_returns_symbol_info(tmp_path: Path) -> None:
    """Verify workspace symbols are converted into SymbolInfo models."""
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "workspace/symbol": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [
                    {
                        "name": "Widget",
                        "kind": 5,
                        "containerName": "module",
                        "location": {
                            "uri": path_to_uri(str(tmp_path / "sample.py")),
                            "range": {"start": {"line": 2, "character": 0}, "end": {"line": 2, "character": 6}},
                        },
                    }
                ],
            }
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    result = await backend.workspace_symbol("Widget")

    assert len(result) == 1
    assert result[0].name == "Widget"


@pytest.mark.asyncio
async def test_implementation_mapping_returns_locations(tmp_path: Path) -> None:
    """Verify implementation responses reuse location mapping correctly."""
    sample = tmp_path / "sample.py"
    sample.write_text("pass\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/implementation": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [
                    {
                        "uri": path_to_uri(str(sample)),
                        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 4}},
                    }
                ],
            }
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    result = await backend.get_implementation(str(sample), 0, 0)

    assert len(result) == 1
    assert result[0].file_path == str(sample.resolve())


def test_encode_message_has_valid_content_length() -> None:
    """Verify encoded messages include correct content length header."""
    payload: JSONDict = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
    encoded = encode_lsp_message(payload)
    header, body = encoded.split(b"\r\n\r\n", maxsplit=1)

    header_text = header.decode("ascii")
    length_value = int(header_text.split(":", maxsplit=1)[1].strip())
    assert length_value == len(body)

    decoded_body = json.loads(body.decode("utf-8"))
    assert decoded_body == payload


@pytest.mark.asyncio
async def test_declaration_and_type_definition_mapping(tmp_path: Path) -> None:
    """Verify declaration and typeDefinition responses map into location models."""
    sample = tmp_path / "sample.py"
    sample.write_text("value = 1\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/declaration": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "uri": path_to_uri(str(sample)),
                    "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 5}},
                },
            },
            "textDocument/typeDefinition": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [
                    {
                        "uri": path_to_uri(str(sample)),
                        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 5}},
                    }
                ],
            },
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    declarations = await backend.get_declaration(str(sample), 0, 0)
    type_definitions = await backend.get_type_definition(str(sample), 0, 0)

    assert len(declarations) == 1
    assert len(type_definitions) == 1


@pytest.mark.asyncio
async def test_document_highlights_and_prepare_rename_mapping(tmp_path: Path) -> None:
    """Verify document highlights and prepareRename payloads map correctly."""
    sample = tmp_path / "sample.py"
    sample.write_text("value = other\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/documentHighlight": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [
                    {
                        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 5}},
                        "kind": 3,
                    }
                ],
            },
            "textDocument/prepareRename": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 5}},
                    "placeholder": "value",
                },
            },
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    highlights = await backend.get_document_highlights(str(sample), 0, 1)
    rename = await backend.prepare_rename(str(sample), 0, 1)

    assert len(highlights) == 1
    assert highlights[0].kind == "write"
    assert rename is not None
    assert rename.placeholder == "value"


_OTHER_RANGE: dict[str, JSONValue] = {
    "start": {"line": 0, "character": 8},
    "end": {"line": 0, "character": 13},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "character", "expected_placeholder"),
    [
        pytest.param(_OTHER_RANGE, 10, "other", id="bare-range"),
        pytest.param({"range": _OTHER_RANGE, "placeholder": "renamed"}, 10, "renamed", id="range-with-placeholder"),
        pytest.param({"defaultBehavior": True}, 10, "other", id="default-behavior-inside-word"),
        pytest.param({"defaultBehavior": True}, 13, "other", id="default-behavior-word-end"),
    ],
)
async def test_prepare_rename_maps_every_lsp_reply_shape(
    tmp_path: Path,
    result: JSONValue,
    character: int,
    expected_placeholder: str,
) -> None:
    """Verify each LSP PrepareRenameResult shape yields the identifier range."""
    backend, _, sample = _position_harness(
        tmp_path,
        {"textDocument/prepareRename": {"jsonrpc": "2.0", "id": 1, "result": result}},
    )

    rename = await backend.prepare_rename(str(sample), 0, character)

    assert rename is not None
    assert rename.range.start == Position(line=0, character=8)
    assert rename.range.end == Position(line=0, character=13)
    assert rename.placeholder == expected_placeholder


# "s = '<astral>' + other": the astral code point is 1 Python char but 2 UTF-16
# units, so ``other`` spans code points 10-15 and LSP characters 11-16.
_ASTRAL_LINE = "s = '\U0001f600' + other\n"
_ASTRAL_OTHER_RANGE: dict[str, JSONValue] = {
    "start": {"line": 0, "character": 11},
    "end": {"line": 0, "character": 16},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "character"),
    [
        pytest.param({"defaultBehavior": True}, 13, id="default-behavior-inside-word"),
        pytest.param({"defaultBehavior": True}, 11, id="default-behavior-word-start"),
        pytest.param(_ASTRAL_OTHER_RANGE, 13, id="bare-range-placeholder-slice"),
    ],
)
async def test_prepare_rename_uses_utf16_columns_after_astral_character(
    tmp_path: Path,
    result: JSONValue,
    character: int,
) -> None:
    """Verify an astral character before the identifier keeps range and placeholder aligned."""
    backend, _, sample = _position_harness(
        tmp_path,
        {"textDocument/prepareRename": {"jsonrpc": "2.0", "id": 1, "result": result}},
    )
    sample.write_text(_ASTRAL_LINE, encoding="utf-8")

    rename = await backend.prepare_rename(str(sample), 0, character)

    assert rename is not None
    assert rename.range.start == Position(line=0, character=11)
    assert rename.range.end == Position(line=0, character=16)
    assert rename.placeholder == "other"


@pytest.mark.asyncio
async def test_prepare_rename_rejects_cursor_on_astral_character(tmp_path: Path) -> None:
    """Verify a cursor on the surrogate pair itself is not mistaken for an identifier."""
    backend, _, sample = _position_harness(
        tmp_path,
        {"textDocument/prepareRename": {"jsonrpc": "2.0", "id": 1, "result": {"defaultBehavior": True}}},
    )
    sample.write_text(_ASTRAL_LINE, encoding="utf-8")

    assert await backend.prepare_rename(str(sample), 0, 6) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "character"),
    [
        pytest.param(None, 10, id="null"),
        pytest.param({"defaultBehavior": False}, 10, id="default-behavior-false"),
        pytest.param({"defaultBehavior": True}, 6, id="default-behavior-off-identifier"),
        pytest.param({"unexpected": 1}, 10, id="unknown-dict"),
    ],
)
async def test_prepare_rename_rejects_non_renameable_replies(
    tmp_path: Path,
    result: JSONValue,
    character: int,
) -> None:
    """Verify null, rejected, and unrecognized prepareRename replies map to None."""
    backend, _, sample = _position_harness(
        tmp_path,
        {"textDocument/prepareRename": {"jsonrpc": "2.0", "id": 1, "result": result}},
    )

    assert await backend.prepare_rename(str(sample), 0, character) is None


@pytest.mark.asyncio
async def test_inlay_semantic_and_folding_mapping(tmp_path: Path) -> None:
    """Verify inlay hints, semantic tokens, and folding ranges map correctly."""
    sample = tmp_path / "sample.py"
    sample.write_text("def f(x):\n    return x\n", encoding="utf-8")

    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(
        responses={
            "textDocument/inlayHint": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [
                    {
                        "position": {"line": 0, "character": 6},
                        "label": ": int",
                        "kind": 1,
                        "paddingLeft": True,
                        "paddingRight": False,
                    }
                ],
            },
            "textDocument/semanticTokens/full": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"data": [0, 0, 3, 12, 1]},
            },
            "textDocument/foldingRange": {
                "jsonrpc": "2.0",
                "id": 1,
                "result": [{"startLine": 0, "endLine": 1, "kind": "region"}],
            },
        }
    )
    backend.set_client(cast(LSPClient, fake_client))

    hints = await backend.get_inlay_hints(str(sample), 0, 0, 1, 0)
    tokens = await backend.get_semantic_tokens(str(sample))
    ranges = await backend.get_folding_ranges(str(sample))

    assert len(hints) == 1
    assert hints[0].kind == "type"
    assert len(tokens) == 1
    assert tokens[0].token_type == "function"
    assert len(ranges) == 1
    assert ranges[0].start_line == 0


def _position_harness(
    tmp_path: Path, responses: dict[str, JSONDict | None]
) -> tuple[PyrightClientHarness, FakeLSPClient, Path]:
    """Build a Pyright harness with a fake transport seeded with ``responses``."""
    sample = tmp_path / "sample.py"
    # Four lines (0-3), each wide enough that the coordinates exercised by the
    # envelope-shape tests below (e.g. line 3 / char 7) stay in range.
    sample.write_text(
        "value = other\nalpha = beta\ngamma = delta\nepsilon = zeta\n",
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
    backend = PyrightClientHarness(config)
    fake_client = FakeLSPClient(responses=responses)
    backend.set_client(cast(LSPClient, fake_client))
    return backend, fake_client, sample


@pytest.mark.asyncio
async def test_position_request_definition_builds_text_document_and_position(tmp_path: Path) -> None:
    """_position_request sends the canonical textDocument+position envelope with no extras."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    await backend.get_definition(str(sample), 3, 7)

    recorded = [params for method, params in fake_client.requests if method == "textDocument/definition"]
    assert len(recorded) == 1
    assert recorded[0] == {
        "textDocument": {"uri": path_to_uri(str(sample.resolve()))},
        "position": {"line": 3, "character": 7},
    }
    assert "context" not in recorded[0]


@pytest.mark.asyncio
async def test_position_request_hover_builds_text_document_and_position(tmp_path: Path) -> None:
    """_position_request forms a hover payload with exactly textDocument and position keys."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/hover": {"jsonrpc": "2.0", "id": 1, "result": None}},
    )

    await backend.get_hover(str(sample), 1, 4)

    recorded = [params for method, params in fake_client.requests if method == "textDocument/hover"]
    assert len(recorded) == 1
    assert recorded[0] == {
        "textDocument": {"uri": path_to_uri(str(sample.resolve()))},
        "position": {"line": 1, "character": 4},
    }


@pytest.mark.asyncio
async def test_position_request_references_merges_extra_params_without_clobber(tmp_path: Path) -> None:
    """_position_request merges extra_params (context) alongside the envelope keys."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/references": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    await backend.get_references(str(sample), 2, 5, include_declaration=True)

    recorded = [params for method, params in fake_client.requests if method == "textDocument/references"]
    assert len(recorded) == 1
    assert recorded[0] == {
        "textDocument": {"uri": path_to_uri(str(sample.resolve()))},
        "position": {"line": 2, "character": 5},
        "context": {"includeDeclaration": True},
    }


@pytest.mark.asyncio
async def test_position_request_rejects_reserved_extra_params(tmp_path: Path) -> None:
    """Future callers cannot replace the canonical document or position envelope."""
    backend, fake_client, sample = _position_harness(tmp_path, {})

    with pytest.raises(ValueError, match="reserved LSP envelope keys: position, textDocument"):
        await backend._position_request(
            "textDocument/references",
            str(sample.resolve()),
            0,
            0,
            extra_params={
                "textDocument": {"uri": "file:///wrong.py"},
                "position": {"line": 99, "character": 99},
            },
        )

    assert fake_client.requests == []


@pytest.mark.asyncio
async def test_position_request_opens_file_before_request(tmp_path: Path) -> None:
    """_position_request opens the document (didOpen) before issuing the request."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    await backend.get_definition(str(sample), 0, 0)

    did_open = [name for name, _ in fake_client.notifications if name == "textDocument/didOpen"]
    request_methods = [name for name, _ in fake_client.requests]
    assert did_open == ["textDocument/didOpen"]
    assert "textDocument/definition" in request_methods


@pytest.mark.asyncio
async def test_position_request_declaration_fallback_to_definition_preserved(tmp_path: Path) -> None:
    """get_declaration still falls back to get_definition on an unhandled-method error."""
    sample_uri = path_to_uri(str((tmp_path / "sample.py").resolve()))
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {
            "textDocument/declaration": {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -32601, "message": "Unhandled method textDocument/declaration"},
            },
            "textDocument/definition": {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "uri": sample_uri,
                    "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 5}},
                },
            },
        },
    )

    locations = await backend.get_declaration(str(sample), 0, 0)

    requested = [method for method, _ in fake_client.requests]
    assert "textDocument/declaration" in requested
    assert "textDocument/definition" in requested
    assert len(locations) == 1


@pytest.mark.asyncio
async def test_position_request_rejects_line_beyond_eof(tmp_path: Path) -> None:
    """An out-of-range line raises a structured error instead of a silent empty result."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/references": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    with pytest.raises(ToolInputError, match=r"^line 999999 is out of range"):
        await backend.get_references(str(sample), 999_999, 0, include_declaration=True)

    # The bad coordinate must short-circuit before any LSP round-trip.
    requested = [method for method, _ in fake_client.requests]
    assert "textDocument/references" not in requested


@pytest.mark.asyncio
async def test_position_request_rejects_character_beyond_line_length(tmp_path: Path) -> None:
    """A character past the line's end raises a structured error, not a silent empty result."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    # Line 0 is "value = other" (13 chars); character 99 is past its end.
    with pytest.raises(ToolInputError, match=r"^character 99 is out of range"):
        await backend.get_definition(str(sample), 0, 99)

    requested = [method for method, _ in fake_client.requests]
    assert "textDocument/definition" not in requested


@pytest.mark.asyncio
async def test_position_request_bounds_character_by_utf16_line_length(tmp_path: Path) -> None:
    """The end-of-line bound counts UTF-16 units, so an astral character widens it by two."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )
    # _ASTRAL_LINE is 15 code points but 16 UTF-16 units; 16 is the end of ``other``.
    sample.write_text(_ASTRAL_LINE, encoding="utf-8")

    assert await backend.get_definition(str(sample), 0, 16) == []
    requested = [method for method, _ in fake_client.requests]
    assert "textDocument/definition" in requested

    with pytest.raises(ToolInputError, match=r"^character 17 is out of range: line 0 has 16 UTF-16 code unit"):
        await backend.get_definition(str(sample), 0, 17)


@pytest.mark.asyncio
async def test_position_request_rejects_negative_coordinate(tmp_path: Path) -> None:
    """A negative line or character raises a structured error."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    with pytest.raises(ToolInputError, match=r"^line must be non-negative"):
        await backend.get_definition(str(sample), -1, 0)
    with pytest.raises(ToolInputError, match=r"^character must be non-negative"):
        await backend.get_definition(str(sample), 0, -1)

    requested = [method for method, _ in fake_client.requests]
    assert "textDocument/definition" not in requested


@pytest.mark.asyncio
async def test_position_request_rejects_nonexistent_file_as_input_error(tmp_path: Path) -> None:
    """A nonexistent file_path is caller input: ToolInputError naming file_path, no didOpen."""
    backend, fake_client, _sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )
    missing = tmp_path / "does_not_exist.py"

    with pytest.raises(ToolInputError, match=r"^file_path does not exist") as excinfo:
        await backend.get_definition(str(missing), 0, 0)

    assert not isinstance(excinfo.value, PyrightError)
    assert fake_client.notifications == []
    assert fake_client.requests == []


@pytest.mark.asyncio
async def test_position_request_unreadable_file_stays_backend_error(tmp_path: Path) -> None:
    """An existing but undecodable file is a backend failure and keeps the PyrightError shape."""
    backend, fake_client, _sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )
    undecodable = tmp_path / "not_utf8.py"
    undecodable.write_bytes(b"name = '\xff\xfe'\n")

    with pytest.raises(PyrightError, match="Cannot read file"):
        await backend.get_definition(str(undecodable), 0, 0)

    assert fake_client.requests == []


@pytest.mark.asyncio
async def test_position_request_allows_in_range_zero_result(tmp_path: Path) -> None:
    """A valid in-range coordinate with no results still returns empty (happy path preserved)."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/references": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )

    # Line 3 "epsilon = zeta" is valid; character 14 == end-of-line is allowed.
    references = await backend.get_references(str(sample), 3, 14, include_declaration=True)

    assert references == []
    requested = [method for method, _ in fake_client.requests]
    assert "textDocument/references" in requested


@pytest.mark.asyncio
async def test_warm_position_request_reads_source_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Warm validation reuses refresh content instead of reading the file twice."""
    backend, _fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )
    await backend.ensure_file_open(str(sample))
    original_read_text = Path.read_text
    reads: list[Path] = []

    def _tracked_read_text(path: Path, *args: object, **kwargs: object) -> str:
        reads.append(path)
        return original_read_text(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", _tracked_read_text)

    await backend.get_definition(str(sample), 0, 0)

    assert reads == [sample.resolve()]


@pytest.mark.asyncio
async def test_warm_position_request_refreshes_cached_source(tmp_path: Path) -> None:
    """External source changes update both Pyright and position validation."""
    backend, fake_client, sample = _position_harness(
        tmp_path,
        {"textDocument/definition": {"jsonrpc": "2.0", "id": 1, "result": []}},
    )
    await backend.ensure_file_open(str(sample))
    sample.write_text(sample.read_text(encoding="utf-8") + "new_line = 1\n", encoding="utf-8")

    await backend.get_definition(str(sample), 4, 0)

    methods = [method for method, _ in fake_client.requests]
    assert "textDocument/definition" in methods
    assert any("didChange" in notification[0] for notification in fake_client.notifications)


# ── Unsupported LSP features (selectionRange / inlayHint / semanticTokens) ──


class StartableHarness(PyrightLSPClient):
    """Pyright harness whose ``start``/restart handshake runs on fake transports."""

    def __init__(self, config: ServerConfig, responses: dict[str, JSONDict | None]) -> None:
        self._fake_responses = responses
        self.fakes: list[FakeLSPClient] = []
        super().__init__(config)

    def _make_client(self) -> LSPClient:
        fake = FakeLSPClient(responses=self._fake_responses)
        self.fakes.append(fake)
        return cast(LSPClient, fake)

    def reseed(self, responses: dict[str, JSONDict | None]) -> None:
        """Replace the responses future fake transports are built with."""
        self._fake_responses = responses

    async def restart(self) -> None:
        """Expose the crash-restart path for tests."""
        await self._restart()


def _initialize_reply(capabilities: JSONDict) -> JSONDict:
    return {"jsonrpc": "2.0", "id": 1, "result": {"capabilities": capabilities}}


def _startable_harness(
    tmp_path: Path, responses: dict[str, JSONDict | None]
) -> tuple[StartableHarness, Path]:
    sample = tmp_path / "sample.py"
    sample.write_text("value = other\n", encoding="utf-8")
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    return StartableHarness(config, responses), sample


def _type_hierarchy_item(path: str) -> TypeHierarchyItem:
    """Build a minimal type hierarchy item for supertypes/subtypes requests."""
    origin = Position(line=0, character=0)
    return TypeHierarchyItem(name="Sample", kind="class", file_path=path, range=Range(start=origin, end=origin))


_UNSUPPORTED_FEATURES = [
    pytest.param(
        "selectionRangeProvider",
        "textDocument/selectionRange",
        lambda backend, path: backend.get_selection_range(path, [Position(line=0, character=0)]),
        id="selection-range",
    ),
    pytest.param(
        "inlayHintProvider",
        "textDocument/inlayHint",
        lambda backend, path: backend.get_inlay_hints(path, 0, 0, 1, 0),
        id="inlay-hint",
    ),
    pytest.param(
        "semanticTokensProvider",
        "textDocument/semanticTokens/full",
        lambda backend, path: backend.get_semantic_tokens(path),
        id="semantic-tokens",
    ),
    pytest.param(
        "implementationProvider",
        "textDocument/implementation",
        lambda backend, path: backend.get_implementation(path, 0, 0),
        id="implementation",
    ),
    pytest.param(
        "typeHierarchyProvider",
        "textDocument/prepareTypeHierarchy",
        lambda backend, path: backend.prepare_type_hierarchy(path, 0, 0),
        id="prepare-type-hierarchy",
    ),
    pytest.param(
        "typeHierarchyProvider",
        "typeHierarchy/supertypes",
        lambda backend, path: backend.get_supertypes(_type_hierarchy_item(path)),
        id="supertypes",
    ),
    pytest.param(
        "typeHierarchyProvider",
        "typeHierarchy/subtypes",
        lambda backend, path: backend.get_subtypes(_type_hierarchy_item(path)),
        id="subtypes",
    ),
    pytest.param(
        "typeDefinitionProvider",
        "textDocument/typeDefinition",
        lambda backend, path: backend.get_type_definition(path, 0, 0),
        id="type-definition",
    ),
    pytest.param(
        "foldingRangeProvider",
        "textDocument/foldingRange",
        lambda backend, path: backend.get_folding_ranges(path),
        id="folding-range",
    ),
]


@pytest.mark.asyncio
async def test_start_cancellation_shuts_down_the_attempted_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled start must not leave the attempted language-server process running."""
    started = asyncio.Event()
    clients: list[Any] = []

    class HangingStart(FakeLSPClient):
        shutdowns = 0

        async def start(self, command: list[str]) -> None:
            _ = command
            started.set()
            await asyncio.Event().wait()

        async def shutdown(self) -> None:
            self.shutdowns += 1

    def make_client() -> LSPClient:
        clients.append(HangingStart())
        return cast(LSPClient, clients[-1])

    backend, _ = _startable_harness(tmp_path, {})
    monkeypatch.setattr(backend, "_make_client", make_client)
    task = asyncio.create_task(backend.start())
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert clients[-1].shutdowns == 1


@pytest.mark.asyncio
async def test_start_cleanup_failure_does_not_mask_startup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenStart(FakeLSPClient):
        async def start(self, command: list[str]) -> None:
            raise FileNotFoundError("no pyright here")

        async def shutdown(self) -> None:
            raise OSError("cannot terminate")

    backend, _ = _startable_harness(tmp_path, {})
    monkeypatch.setattr(backend, "_make_client", lambda: cast(LSPClient, BrokenStart()))

    with pytest.raises(PyrightError, match="Unable to start pyright") as error:
        await backend.start()

    assert "no pyright here" in str(error.value)


@pytest.mark.asyncio
async def test_start_and_restart_record_server_capabilities(tmp_path: Path) -> None:
    """Both handshakes store the advertised capabilities that gate feature calls."""
    backend, sample = _startable_harness(
        tmp_path,
        {"initialize": _initialize_reply({"hoverProvider": True})},
    )

    await backend.start()
    with pytest.raises(LspFeatureUnsupportedError):
        await backend.get_inlay_hints(str(sample), 0, 0, 1, 0)

    backend.reseed(
        {
            "initialize": _initialize_reply({"inlayHintProvider": True}),
            "textDocument/inlayHint": {"jsonrpc": "2.0", "id": 1, "result": []},
        }
    )
    await backend.restart()

    assert await backend.get_inlay_hints(str(sample), 0, 0, 1, 0) == []
    restarted = backend.fakes[-1]
    assert [method for method, _ in restarted.requests] == ["initialize", "textDocument/inlayHint"]
    assert [method for method, _ in restarted.notifications][:2] == [
        "initialized",
        "workspace/didChangeConfiguration",
    ]


@pytest.mark.asyncio
async def test_initialize_declares_only_unnecessary_diagnostic_tag_support(tmp_path: Path) -> None:
    """Pyright sends unused hints only with tag 1 declared; no pushed-diagnostic feature is claimed."""
    backend, _ = _startable_harness(tmp_path, {"initialize": _initialize_reply({})})

    await backend.start()

    method, params = backend.fakes[-1].requests[0]
    assert method == "initialize"
    declared = cast(Any, params)["capabilities"]["textDocument"]["publishDiagnostics"]
    assert declared == {"tagSupport": {"valueSet": [1]}}


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider_key", "method", "call"), _UNSUPPORTED_FEATURES)
async def test_unadvertised_capability_raises_without_sending_request(
    tmp_path: Path,
    provider_key: str,
    method: str,
    call: Any,
) -> None:
    """A capability Pyright did not advertise fails fast with LSP_UNSUPPORTED."""
    backend, sample = _startable_harness(
        tmp_path,
        {"initialize": _initialize_reply({"hoverProvider": True})},
    )
    await backend.start()

    with pytest.raises(LspFeatureUnsupportedError, match=provider_key) as raised:
        await call(backend, str(sample))

    assert raised.value.code == "LSP_UNSUPPORTED"
    assert method not in [sent for sent, _ in backend.fakes[-1].requests]


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider_key", "method", "call"), _UNSUPPORTED_FEATURES)
async def test_unhandled_method_reply_raises_unsupported(
    tmp_path: Path,
    provider_key: str,
    method: str,
    call: Any,
) -> None:
    """A -32601 Unhandled method reply raises instead of returning an empty list."""
    _ = provider_key
    backend, _, sample = _position_harness(
        tmp_path,
        {
            method: {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -32601, "message": f"Unhandled method {method}"},
            }
        },
    )

    with pytest.raises(LspFeatureUnsupportedError, match="unhandled by Pyright"):
        await call(backend, str(sample))


# ── Request timeout on the post-restart retry ──


class DiesThenHangsClient(FakeLSPClient):
    """Transport whose first request dies with the process; the retry never completes."""

    def __init__(self) -> None:
        super().__init__()
        self.alive = True
        self.send_count = 0

    def is_alive(self) -> bool:
        return self.alive

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        self.requests.append((method, params))
        self.send_count += 1
        if self.send_count == 1:
            self.alive = False
            raise PyrightError("Pyright process exited during request")
        await asyncio.Event().wait()
        raise AssertionError("unreachable: the retry must be cancelled by its timeout")


class RetryTimeoutHarness(PyrightClientHarness):
    """Harness with a no-op restart and a short request timeout."""

    def __init__(self, config: ServerConfig) -> None:
        super().__init__(config)
        self._request_timeout_seconds = 0.2
        self.restart_count = 0

    async def _restart(self) -> None:
        self.restart_count += 1

    async def request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        """Expose the timeout/restart request path for tests."""
        return await self._request(method, params)


@pytest.mark.asyncio
async def test_post_restart_retry_timeout_raises_pyright_error(tmp_path: Path) -> None:
    """A retry that hangs after a crash-restart raises PyrightError, not a raw TimeoutError."""
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = RetryTimeoutHarness(config)
    client = DiesThenHangsClient()
    backend.set_client(cast(LSPClient, client))

    with pytest.raises(PyrightError, match=r"^textDocument/hover request timed out after 0\.2s$") as raised:
        await backend.request("textDocument/hover", {})

    assert isinstance(raised.value.__cause__, TimeoutError)
    assert backend.restart_count == 1
    assert client.send_count == 2


class DiagnosticsHarness(PyrightClientHarness):
    """Expose transport setup and notifications for diagnostics tests."""

    def set_timeout(self, seconds: float) -> None:
        self._request_timeout_seconds = seconds

    def has_stamp(self, path: str) -> bool:
        return path in self._file_stamps

    def is_tracked(self, path: str) -> bool:
        return path in self._open_files or path in self._file_contents or path in self._file_stamps

    def scan_state(self) -> tuple[dict[str, int], set[str]]:
        return dict(self._scan_refs), set(self._scan_owned)

    async def close_for_test(self, path: str) -> None:
        """The real ``_close_document`` (tests replace the instance attribute)."""
        await PyrightLSPClient._close_document(self, path)

    async def hold_lock_then_release_scan(self, path: str) -> None:
        """Release a claimed scan while the document lock is held, then cancel the waiting release."""
        await self._claim_for_scan({path})
        async with self._document_lock:
            release = asyncio.create_task(self._release_from_scan({path}))
            await asyncio.sleep(0)  # let the release block on the lock
            release.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await release

    async def sync_peers(self, transport: LSPClient) -> None:
        await self._sync_peer_documents(transport)

    async def select_transport(self, *, disconnected: LSPClient | None = None) -> LSPClient:
        return await super()._ensure_healthy(disconnected=disconnected)


def _diagnostics_harness(tmp_path: Path, client: FakeLSPClient) -> tuple[DiagnosticsHarness, Path]:
    sample = tmp_path / "sample.py"
    sample.write_text("x: int = 'bad'\n", encoding="utf-8")
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = DiagnosticsHarness(config)
    backend.set_client(cast(LSPClient, client))
    return backend, sample


def _diagnostic_item(message: str) -> JSONDict:
    return {
        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}},
        "message": message,
        "severity": 1,
    }


def _hint_report(*, mixed: bool) -> FakeLSPClient:
    items: list[JSONValue] = []
    if mixed:
        error = _diagnostic_item("broken")
        error["range"] = {"start": {"line": 0, "character": 1}, "end": {"line": 0, "character": 2}}
        items.append(error)
    items.append({**_diagnostic_item("unused"), "severity": 4, "code": "unusedLocal"})
    return FakeLSPClient(responses={"textDocument/diagnostic": {"result": {"kind": "full", "items": items}}})


@pytest.mark.asyncio
async def test_internal_diagnostics_still_exclude_hints_except_on_full_pulls(tmp_path: Path) -> None:
    backend, sample = _diagnostics_harness(tmp_path, _hint_report(mixed=True))

    single = await backend.get_diagnostics(str(sample))
    batch = await backend.get_diagnostics_many([str(sample)])
    scan = await backend.get_diagnostics_many([str(sample)], close_opened=True)
    with_hints = await backend.get_diagnostics_with_hints_many([str(sample)], concurrency=1)

    assert [item.message for item in single] == ["broken"]
    for filtered in (batch, scan):
        assert [[item.message for item in cast(Any, slot)] for slot in filtered] == [["broken"]]
    assert [sorted(item.message for item in cast(Any, slot)) for slot in with_hints] == [["broken", "unused"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["single", "batch", "workspace"])
async def test_public_diagnostics_include_hints_before_filtering_and_limiting(tmp_path: Path, scope: str) -> None:
    backend, sample = _diagnostics_harness(tmp_path, _hint_report(mixed=True))
    config = make_config(tmp_path)
    path = str(sample) if scope == "single" else None
    paths = [str(sample)] if scope == "batch" else None

    default = await get_diagnostics(backend, path, file_paths=paths, config=config)
    assert [(item.severity, item.message) for item in default] == [("hint", "unused"), ("error", "broken")]
    hints = await get_diagnostics(backend, path, file_paths=paths, config=config, severity_filter="hint")
    assert hints == default[:1]
    assert await get_diagnostics(backend, path, file_paths=paths, config=config, limit=1) == hints
    suppressed = await get_diagnostics(backend, path, file_paths=paths, config=config, suppress_codes=["unusedLocal"])
    assert suppressed == default[1:]


@pytest.mark.asyncio
async def test_workspace_diagnostics_count_hint_only_files_until_suppressed(tmp_path: Path) -> None:
    backend, sample = _diagnostics_harness(tmp_path, _hint_report(mixed=False))
    config = make_config(tmp_path)
    summary = await get_workspace_diagnostics(backend, config)
    assert summary.total_count == 1
    (row,) = summary.items
    assert Path(row.file_path) == sample
    assert row.hint_count == row.total_count == 1
    suppressed = await get_workspace_diagnostics(backend, config, suppress_codes=["unusedLocal"])
    assert suppressed.total_count == 0 and suppressed.items == []


@pytest.mark.asyncio
async def test_get_diagnostics_request_timeout_is_backend_error(tmp_path: Path) -> None:
    class HangingClient(FakeLSPClient):
        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            await asyncio.Event().wait()
            raise AssertionError("Request should have been cancelled at the deadline")

    backend, sample = _diagnostics_harness(tmp_path, HangingClient())
    backend.set_timeout(0.1)

    with pytest.raises(PyrightError, match=r"textDocument/diagnostic request timed out") as raised:
        await backend.get_diagnostics(str(sample))

    assert isinstance(raised.value.__cause__, TimeoutError)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "report",
    [
        None,
        {"kind": "unchanged", "resultId": "1"},
        {"kind": "full"},
        {"kind": "full", "items": [None]},
        {"kind": "full", "items": [{"message": "malformed", "range": {}}]},
        {"kind": "full", "items": [{
            "message": "invalid coordinate",
            "range": {"start": {"line": float("inf"), "character": 0}, "end": {"line": 1, "character": 0}},
        }]},
        {"kind": "full", "items": [{
            "message": "boolean coordinate",
            "range": {"start": {"line": True, "character": 0}, "end": {"line": 1, "character": 0}},
        }]},
    ],
)
async def test_get_diagnostics_rejects_invalid_full_report(tmp_path: Path, report: JSONValue) -> None:
    client = FakeLSPClient(responses={"textDocument/diagnostic": {"result": report}})
    backend, sample = _diagnostics_harness(tmp_path, client)

    with pytest.raises(PyrightError, match="textDocument/diagnostic report"):
        await backend.get_diagnostics(str(sample))


@pytest.mark.asyncio
async def test_get_diagnostics_reports_unsupported_method(tmp_path: Path) -> None:
    client = FakeLSPClient(responses={"textDocument/diagnostic": {"error": {"code": -32601}}})
    backend, sample = _diagnostics_harness(tmp_path, client)

    with pytest.raises(LspFeatureUnsupportedError, match="textDocument/diagnostic"):
        await backend.get_diagnostics(str(sample))


@pytest.mark.asyncio
async def test_post_edit_diagnostics_use_current_contents(tmp_path: Path) -> None:
    class EditingClient(FakeLSPClient):
        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            assert method == "textDocument/diagnostic"
            edited = any(name == "textDocument/didChange" for name, _ in self.notifications)
            items = [] if edited else [_diagnostic_item("before edit")]
            return {"result": {"kind": "full", "items": items}}

    client = EditingClient()
    backend, sample = _diagnostics_harness(tmp_path, client)
    path = str(sample)
    uri = path_to_uri(path)
    await backend.ensure_file_open(path)
    assert [item.message for item in await backend.get_diagnostics(path)] == ["before edit"]

    sample.write_text("x: int = 1\n", encoding="utf-8", newline="")
    await backend.notify_file_changed(path)

    assert await backend.get_diagnostics(path) == []
    assert client.notifications[-1] == (
        "textDocument/didChange",
        {"textDocument": {"uri": uri, "version": 2}, "contentChanges": [{"text": "x: int = 1\n"}]},
    )


@pytest.mark.asyncio
async def test_get_diagnostics_rejects_deleted_warm_file(tmp_path: Path) -> None:
    client = FakeLSPClient()
    backend, sample = _diagnostics_harness(tmp_path, client)
    await backend.ensure_file_open(str(sample))
    sample.unlink()

    with pytest.raises(ToolInputError, match="file_path does not exist"):
        await backend.get_diagnostics(str(sample))

    assert client.requests == []


@pytest.mark.asyncio
async def test_concurrent_diagnostics_reopen_after_transport_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class RestartClient(FakeLSPClient):
        def __init__(self, *, crash: bool) -> None:
            super().__init__()
            self.crash = crash
            self.alive = True
            self.started = False

        def is_alive(self) -> bool:
            return self.alive

        async def start(self, command: list[str]) -> None:
            self.started = True

        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            if method == "initialize":
                assert self.started
                return {"result": {"capabilities": {}}}
            if self.crash:
                raise BrokenPipeError("closed")
            requested = params["textDocument"]
            assert isinstance(requested, dict)
            opened = [
                payload["textDocument"]
                for name, payload in self.notifications
                if name == "textDocument/didOpen"
            ]
            assert any(
                isinstance(document, dict) and document["uri"] == requested["uri"]
                for document in opened
            )
            return {"result": {"kind": "full", "items": [_diagnostic_item("after restart")]}}

    first = RestartClient(crash=True)
    second = RestartClient(crash=False)
    backend, sample = _diagnostics_harness(tmp_path, first)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: second)
    other = tmp_path / "other.py"
    other.write_text("x = 1\n", encoding="utf-8")

    diagnostics = await asyncio.gather(
        backend.get_diagnostics(str(sample)),
        backend.get_diagnostics(str(other)),
    )

    assert [[item.message for item in result] for result in diagnostics] == [
        ["after restart"],
        ["after restart"],
    ]
    assert [name for name, _ in second.notifications].count("textDocument/didOpen") == 2


@pytest.mark.asyncio
async def test_edit_sync_recovers_from_disconnected_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class DisconnectedWriter(FakeLSPClient):
        async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
            if method == "textDocument/didChange":
                raise BrokenPipeError("closed")
            await super().send_notification(method, params)

    backend, sample = _diagnostics_harness(tmp_path, DisconnectedWriter())
    replacement = FakeLSPClient({"initialize": {"result": {"capabilities": {}}}})
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)
    await backend.ensure_file_open(str(sample))
    sample.write_text("x = 2\n", encoding="utf-8", newline="")

    await backend.notify_file_changed(str(sample))

    assert replacement.notifications[-1] == (
        "textDocument/didOpen",
        {"textDocument": {
            "uri": path_to_uri(str(sample)),
            "version": 1,
            "languageId": "python",
            "text": "x = 2\n",
        }},
    )


@pytest.mark.asyncio
async def test_edit_sync_reports_failed_respawn_as_backend_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class OfflineClient(FakeLSPClient):
        def is_alive(self) -> bool:
            return False

        async def start(self, command: list[str]) -> None:
            raise FileNotFoundError(command[0])

    backend, sample = _diagnostics_harness(tmp_path, OfflineClient())
    monkeypatch.setattr(backend, "_startup_command", ["missing-pyright"])
    monkeypatch.setattr(backend, "_make_client", OfflineClient)

    with pytest.raises(PyrightError, match="Could not restart") as error:
        await backend.notify_file_changed(str(sample))

    assert isinstance(error.value.__cause__, FileNotFoundError)


@pytest.mark.asyncio
async def test_restart_reports_teardown_failure_as_backend_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class ShutdownFailure(FakeLSPClient):
        async def shutdown(self) -> None:
            raise OSError("cannot terminate process")

    backend, _ = _diagnostics_harness(tmp_path, ShutdownFailure())
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])

    with pytest.raises(PyrightError, match="Could not stop the previous") as error:
        await backend.restart_server()

    assert isinstance(error.value.__cause__, OSError)


@pytest.mark.asyncio
async def test_diagnostic_preparation_uses_replacement_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = FakeLSPClient()
    replacement = FakeLSPClient({
        "initialize": {"result": {"capabilities": {}}},
        "textDocument/diagnostic": {"result": {"kind": "full", "items": []}},
    })
    backend, sample = _diagnostics_harness(tmp_path, old)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)
    swapped = False

    async def restart_after_selecting_transport(
        *, disconnected: LSPClient | None = None
    ) -> LSPClient:
        nonlocal swapped
        transport = await backend.select_transport(disconnected=disconnected)
        if not swapped:
            swapped = True
            await backend.restart_server()
        return transport

    monkeypatch.setattr(backend, "_ensure_healthy", restart_after_selecting_transport)

    assert await backend.get_diagnostics(str(sample)) == []
    assert old.notifications == []
    assert old.requests == []
    assert [name for name, _ in replacement.notifications].count("textDocument/didOpen") == 1
    assert [name for name, _ in replacement.requests] == ["initialize", "textDocument/diagnostic"]


@pytest.mark.asyncio
async def test_interrupted_did_open_replaces_transport_before_next_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class StalledOpen(FakeLSPClient):
        async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
            await super().send_notification(method, params)
            if method == "textDocument/didOpen":
                await asyncio.Event().wait()

    old = StalledOpen()
    replacement = FakeLSPClient({
        "initialize": {"result": {"capabilities": {}}},
        "textDocument/diagnostic": {"result": {"kind": "full", "items": []}},
    })
    backend, sample = _diagnostics_harness(tmp_path, old)
    backend.set_timeout(0.1)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)

    with pytest.raises(PyrightError, match="textDocument/diagnostic request timed out"):
        await backend.get_diagnostics(str(sample))

    assert await backend.get_diagnostics(str(sample)) == []
    assert [name for name, _ in old.notifications] == ["textDocument/didOpen"]
    assert [name for name, _ in replacement.notifications].count("textDocument/didOpen") == 1


# ── Ignore comments are Pyright's to apply, not the client's ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        pytest.param('x: int = "x"; s = "# type: ignore"\n', id="ignore-text-in-string"),
        pytest.param('x: int = "x"  # pyright: ignore[reportFoo]\n', id="selective-ignore-other-rule"),
        pytest.param('x: int = "x"  # type: ignore\n', id="type-ignore-when-server-still-reports"),
        pytest.param("x = 1  # type: ignore\n", id="unnecessary-ignore-reported-on-comment-line"),
    ],
)
async def test_get_diagnostics_returns_what_pyright_reports_regardless_of_ignore_text(
    source: str, tmp_path: Path
) -> None:
    """Whatever the server reports is returned; suppression is Pyright's, honoring its config."""
    client = FakeLSPClient({
        "textDocument/diagnostic": {"result": {"kind": "full", "items": [_diagnostic_item("reported")]}},
    })
    backend, sample = _diagnostics_harness(tmp_path, client)
    sample.write_text(source, encoding="utf-8")

    assert [item.message for item in await backend.get_diagnostics(str(sample))] == ["reported"]


# ── File-bound requests reopen the document on a replacement session ──


class _DiesOnRequestClient(FakeLSPClient):
    """Transport whose process dies on the first non-initialize request."""

    def __init__(self) -> None:
        super().__init__()
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        self.requests.append((method, params))
        self.alive = False
        raise BrokenPipeError("closed")


class _RequiresDidOpenClient(FakeLSPClient):
    """Replacement transport that rejects a document request sent before didOpen."""

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        self.requests.append((method, params))
        if method == "initialize":
            return {"result": {"capabilities": {}}}
        document = params["textDocument"]
        assert isinstance(document, dict)
        opened: list[JSONValue] = []
        for name, payload in self.notifications:
            opened_document = payload.get("textDocument")
            if name == "textDocument/didOpen" and isinstance(opened_document, dict):
                opened.append(opened_document["uri"])
        assert document["uri"] in opened, f"{method} replayed before didOpen on the replacement"
        return {"result": None}


_FILE_BOUND_CALLS: dict[str, Any] = {
    "documentSymbol": lambda backend, path: backend.get_document_symbols(path),
    "selectionRange": lambda backend, path: backend.get_selection_range(path, [Position(line=0, character=0)]),
    "codeAction": lambda backend, path: backend.get_code_actions(
        path, Range(start=Position(line=0, character=0), end=Position(line=0, character=1)), []
    ),
    "inlayHint": lambda backend, path: backend.get_inlay_hints(path, 0, 0, 0, 1),
    "semanticTokens": lambda backend, path: backend.get_semantic_tokens(path),
    "foldingRange": lambda backend, path: backend.get_folding_ranges(path),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", sorted(_FILE_BOUND_CALLS))
async def test_file_bound_request_reopens_document_on_replacement_session(
    feature: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash mid-request replays on the replacement only after the document is opened there."""
    old = _DiesOnRequestClient()
    replacement = _RequiresDidOpenClient()
    backend, sample = _diagnostics_harness(tmp_path, old)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)

    await _FILE_BOUND_CALLS[feature](backend, str(sample))

    assert [name for name, _ in replacement.notifications].count("textDocument/didOpen") == 1


@pytest.mark.asyncio
async def test_non_positional_request_resyncs_edited_document(tmp_path: Path) -> None:
    """A warm document edited on disk is re-synchronized before a non-positional request."""
    client = FakeLSPClient()
    backend, sample = _diagnostics_harness(tmp_path, client)

    await backend.get_document_symbols(str(sample))
    sample.write_text("y: int = 2\n", encoding="utf-8", newline="")
    await backend.get_document_symbols(str(sample))

    changes = [payload for name, payload in client.notifications if name == "textDocument/didChange"]
    assert len(changes) == 1
    assert changes[0]["contentChanges"] == [{"text": "y: int = 2\n"}]


class _SessionClient(FakeLSPClient):
    """Initializable transport answering references with one location per opened document."""

    def __init__(self) -> None:
        super().__init__({"initialize": {"result": {"capabilities": {"referencesProvider": True}}}})

    def opened_uris(self) -> list[str]:
        uris: list[str] = []
        for name, payload in self.notifications:
            document = payload.get("textDocument")
            if name == "textDocument/didOpen" and isinstance(document, dict):
                uris.append(str(document["uri"]))
        return uris

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        if method != "textDocument/references":
            return await super().send_request(method, params)
        span: JSONDict = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}
        return {"result": [{"uri": uri, "range": span} for uri in self.opened_uris()]}


class _FailsInitializeClient(_SessionClient):
    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        raise RuntimeError("initialize failed")


class _FailsSecondDidOpenClient(_SessionClient):
    def __init__(self, failure: BaseException) -> None:
        super().__init__()
        self._failure = failure

    async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
        await super().send_notification(method, params)
        if len(self.opened_uris()) == 2:
            raise self._failure


def _restartable_harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    current: FakeLSPClient,
    *replacements: FakeLSPClient,
) -> DiagnosticsHarness:
    backend, _ = _diagnostics_harness(tmp_path, current)
    remaining = iter(replacements)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: next(remaining))
    return backend


def _python_files(tmp_path: Path, *names: str) -> list[Path]:
    files = [tmp_path / f"{name}.py" for name in names]
    for path in files:
        path.write_text("VALUE = 1\n", encoding="utf-8")
    return files


@pytest.mark.asyncio
@pytest.mark.parametrize("first_restart_fails", [False, True], ids=["restart", "failed-restart-then-restart"])
async def test_restart_reopens_the_scan_open_set(
    first_restart_fails: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A references scan answers the same after a restart, even one that first failed."""
    failing = [_FailsInitializeClient()] if first_restart_fails else []
    backend = _restartable_harness(tmp_path, monkeypatch, _SessionClient(), *failing, _SessionClient())
    files = _python_files(tmp_path, "a", "b")
    await open_target_files(backend, files)
    before = await backend.get_references(str(files[0]), 0, 0, True)

    if first_restart_fails:
        with pytest.raises(PyrightError, match="Could not restart"):
            await backend.restart_server()
    await backend.restart_server()

    assert len(before) == 2
    assert await backend.get_references(str(files[0]), 0, 0, True) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "raised"),
    [(BrokenPipeError("gone"), PyrightError), (asyncio.CancelledError(), asyncio.CancelledError)],
    ids=["raises", "cancelled"],
)
async def test_failed_replay_keeps_the_open_set(
    failure: BaseException,
    raised: type[BaseException],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A replay interrupted part-way loses no document: the next restart opens them all."""
    final = _SessionClient()
    backend = _restartable_harness(
        tmp_path, monkeypatch, _SessionClient(), _FailsSecondDidOpenClient(failure), final
    )
    files = _python_files(tmp_path, "a", "b")
    await open_target_files(backend, files)

    with pytest.raises(raised):
        await backend.restart_server()
    await backend.restart_server()

    assert final.opened_uris() == [path_to_uri(str(path)) for path in files]


@pytest.mark.asyncio
async def test_replay_skips_a_deleted_document(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A document deleted before the restart is dropped from the open set, not fatal."""
    replacement, later = _SessionClient(), _SessionClient()
    backend = _restartable_harness(tmp_path, monkeypatch, _SessionClient(), replacement, later)
    first, deleted, last = _python_files(tmp_path, "a", "b", "c")
    await open_target_files(backend, [first, deleted, last])
    deleted.unlink()

    await backend.restart_server()
    deleted.write_text("VALUE = 1\n", encoding="utf-8")
    await backend.restart_server()

    survivors = [path_to_uri(str(path)) for path in (first, last)]
    assert replacement.opened_uris() == survivors
    assert later.opened_uris() == survivors


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement_disconnects", [False, True], ids=["recovers", "stays-down"])
async def test_ensure_file_open_replaces_a_disconnected_transport(
    replacement_disconnects: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transport lost during the open is replaced once; a second loss is a backend error."""

    class Disconnected(_SessionClient):
        async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
            if method == "textDocument/didOpen":
                raise BrokenPipeError("gone")
            await super().send_notification(method, params)

    replacement = Disconnected() if replacement_disconnects else _SessionClient()
    backend = _restartable_harness(tmp_path, monkeypatch, Disconnected(), replacement)
    sample = _python_files(tmp_path, "a")[0]

    if replacement_disconnects:
        with pytest.raises(PyrightError, match="disconnected while synchronizing"):
            await backend.ensure_file_open(str(sample))
    else:
        await backend.ensure_file_open(str(sample))
        assert replacement.opened_uris() == [path_to_uri(str(sample))]


@pytest.mark.asyncio
async def test_batch_resync_reports_a_twice_disconnected_transport_as_backend_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The batch resync never leaks a raw pipe error when the replacement transport drops too."""
    sample, peer = _python_files(tmp_path, "a", "b")

    class DropsChanges(_SessionClient):
        async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
            if method == "textDocument/didChange":
                raise BrokenPipeError("gone")
            await super().send_notification(method, params)

    class EditedAfterReopen(DropsChanges):
        async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
            await super().send_notification(method, params)
            if method == "textDocument/didOpen":
                peer.write_text("VALUE = 'edited again'\n", encoding="utf-8")

    backend = _restartable_harness(tmp_path, monkeypatch, DropsChanges(), EditedAfterReopen())
    await backend.ensure_file_open(str(peer))
    peer.write_text("VALUE = 'edited'\n", encoding="utf-8")

    with pytest.raises(PyrightError, match="disconnected while synchronizing"):
        await backend.get_diagnostics_many([str(sample)])


@pytest.mark.asyncio
async def test_batch_diagnostics_propagate_programming_errors(tmp_path: Path) -> None:
    """A programming error in one pull is raised, not recorded as that file's failure."""

    class Broken(FakeLSPClient):
        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            raise TypeError("bug")

    backend, sample = _diagnostics_harness(tmp_path, Broken())

    with pytest.raises(TypeError, match="bug"):
        await backend.get_diagnostics_many([str(sample)])


class ClosableClientHarness(PyrightClientHarness):
    """Expose the request path for shutdown tests."""

    async def request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        return await self._request(method, params)


class LifecycleLSPClient(FakeLSPClient):
    """Fake transport that records whether its process is up, optionally gating ``start``."""

    def __init__(self) -> None:
        super().__init__({"initialize": {"result": {"capabilities": {}}}})
        self.alive = False
        self.start_calls = 0
        self.entered_start = asyncio.Event()
        self.start_gate: asyncio.Event | None = None

    def is_alive(self) -> bool:
        return self.alive

    async def start(self, command: list[str]) -> None:
        _ = command
        self.start_calls += 1
        self.entered_start.set()
        if self.start_gate is not None:
            await self.start_gate.wait()
        self.alive = True

    async def shutdown(self) -> None:
        self.alive = False


def _closable_harness(tmp_path: Path, client: FakeLSPClient) -> ClosableClientHarness:
    config = ServerConfig(
        workspace_root=tmp_path,
        python_executable=Path("python"),
        venv_path=None,
        pyright_executable="pyright-langserver",
        pyrightconfig_path=None,
        rope_prefs={},
    )
    backend = ClosableClientHarness(config)
    backend.set_client(cast(LSPClient, client))
    return backend


@pytest.mark.asyncio
async def test_request_after_shutdown_does_not_respawn_pyright(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request that outlives ``shutdown`` fails instead of starting an unowned process."""
    old = LifecycleLSPClient()
    old.alive = True
    backend = _closable_harness(tmp_path, old)
    spawned = LifecycleLSPClient()
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: spawned)

    await backend.shutdown()

    with pytest.raises(PyrightError, match="shut down"):
        await backend.request("textDocument/hover", {})
    assert spawned.start_calls == 0
    assert backend.is_running is False


@pytest.mark.asyncio
async def test_shutdown_during_a_restart_leaves_no_live_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart begun before ``shutdown`` is stopped, whichever side finishes first."""
    old = LifecycleLSPClient()
    old.alive = True
    replacement = LifecycleLSPClient()
    start_gate = asyncio.Event()
    replacement.start_gate = start_gate
    backend = _closable_harness(tmp_path, old)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)

    restart = asyncio.create_task(backend.restart_server())
    await replacement.entered_start.wait()
    shutdown = asyncio.create_task(backend.shutdown())
    await asyncio.sleep(0)
    assert not shutdown.done()  # queued behind the restart lock
    start_gate.set()

    with pytest.raises(PyrightError):
        await restart
    await shutdown
    assert replacement.alive is False
    assert backend.is_running is False


@pytest.mark.asyncio
async def test_restart_server_still_restarts_an_open_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = LifecycleLSPClient()
    old.alive = True
    replacement = LifecycleLSPClient()
    backend = _closable_harness(tmp_path, old)
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)

    assert await backend.restart_server() == "Pyright server restarted successfully"

    assert replacement.start_calls == 1
    assert replacement.alive is True
    assert backend.is_running is True


# ── Open-document resync before diagnostics ───────────────────────────


class OrderedClient(FakeLSPClient):
    """Fake transport that records notifications and requests in one ordered log."""

    def __init__(self) -> None:
        super().__init__(responses={"textDocument/diagnostic": {"result": {"kind": "full", "items": []}}})
        self.events: list[tuple[str, str, str]] = []

    async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
        document = params["textDocument"]
        assert isinstance(document, dict)
        self.events.append(("notify", method, str(document["uri"])))
        await super().send_notification(method, params)

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        document = params.get("textDocument")  # workspace and hierarchy requests name none
        uri = str(document["uri"]) if isinstance(document, dict) else ""
        self.events.append(("request", method, uri))
        return await super().send_request(method, params)

    def methods_for(self, path: Path, kind: str = "notify") -> list[str]:
        uri = path_to_uri(str(path))
        return [method for event, method, target in self.events if event == kind and target == uri]


def _bump_mtime(path: Path) -> None:
    """Move the file's mtime so the stat stamp differs without sleeping."""
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))


def _hierarchy_node(path: Path) -> JSONDict:
    return {"uri": path_to_uri(str(path)), "name": "x", "kind": 12, "range": _FIRST_LINE.model_dump()}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prepare", "follow", "method", "edge"),
    [
        ("prepare_call_hierarchy", "get_incoming_calls", "callHierarchy/incomingCalls", "from"),
        ("prepare_call_hierarchy", "get_outgoing_calls", "callHierarchy/outgoingCalls", "to"),
        ("prepare_type_hierarchy", "get_supertypes", "typeHierarchy/supertypes", None),
        ("prepare_type_hierarchy", "get_subtypes", "typeHierarchy/subtypes", None),
    ],
)
async def test_hierarchy_rejects_resynced_positions_without_sending(
    tmp_path: Path, prepare: str, follow: str, method: str, edge: str | None
) -> None:
    sent, release = asyncio.Event(), asyncio.Event()
    peer = tmp_path / "peer.py"
    peer.write_text("x = 1\n", encoding="utf-8")

    class HierarchyClient(OrderedClient):
        async def send_request(self, name: str, params: dict[str, JSONValue]) -> JSONDict:
            await super().send_request(name, params)
            if name == method:
                child = _hierarchy_node(peer)
                return {"result": [{edge: child} if edge else child]}
            sent.set()
            await release.wait()
            return {"result": [_hierarchy_node(sample)]}

    client = HierarchyClient()
    backend, sample = _diagnostics_harness(tmp_path, client)
    if os.name == "nt":
        await backend.ensure_file_open(str(peer.with_name("PEER.py")))
    await backend.ensure_file_open(str(peer))
    prepare_items, expand = getattr(backend, prepare), getattr(backend, follow)
    pending = asyncio.create_task(prepare_items(str(sample), 0, 0))
    await asyncio.wait_for(sent.wait(), timeout=2)
    sample.write_text("\nx = 2\n", encoding="utf-8")
    await backend.ensure_file_open(str(sample))
    release.set()
    (stale,) = await pending
    (root,) = await prepare_items(str(sample), 1, 0)
    with pytest.raises(PyrightError, match="stale"):
        await expand(stale)
    assert all(name != method for name, _ in client.requests)

    peer.write_text("\nx = 3\n", encoding="utf-8")
    await backend.ensure_file_open(str(peer.with_name("PEER.py") if os.name == "nt" else peer))
    (descendant,) = await expand(root)
    assert set(descendant.model_dump()) == {"name", "kind", "file_path", "range", "detail"}
    with pytest.raises(PyrightError, match="stale"):
        await expand(descendant)
    await backend.close_for_test(str(sample))
    with pytest.raises(PyrightError, match="stale"):
        await expand(root)
    await backend.ensure_file_open(str(sample))
    with pytest.raises(PyrightError, match="stale"):
        await expand(root)
    assert [name for name, _ in client.requests].count(method) == 1


@pytest.mark.asyncio
async def test_hierarchy_replay_rejects_equal_version_from_previous_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = FakeLSPClient()
    backend, sample = _diagnostics_harness(tmp_path, old)
    replacement = FakeLSPClient({"initialize": {"result": {"capabilities": {}}}})
    monkeypatch.setattr(backend, "_startup_command", ["fake-pyright"])
    monkeypatch.setattr(backend, "_make_client", lambda: replacement)
    monkeypatch.setattr(old, "send_request", AsyncMock(return_value={"result": [_hierarchy_node(sample)]}))
    (item,) = await backend.prepare_call_hierarchy(str(sample), 0, 0)
    monkeypatch.setattr(old, "send_request", AsyncMock(side_effect=BrokenPipeError("gone")))
    with pytest.raises(PyrightError, match="stale"):
        await backend.get_incoming_calls(item)
    assert any(name == "textDocument/didOpen" for name, _ in replacement.notifications)
    assert all(name != "callHierarchy/incomingCalls" for name, _ in replacement.requests)


async def _open_dependency(tmp_path: Path) -> tuple[DiagnosticsHarness, OrderedClient, Path, Path]:
    client = OrderedClient()
    backend, importer = _diagnostics_harness(tmp_path, client)
    dependency = tmp_path / "dep.py"
    dependency.write_text("VALUE = 1\n", encoding="utf-8")
    await backend.get_diagnostics(str(dependency))
    client.events.clear()
    return backend, client, importer, dependency


@pytest.mark.asyncio
async def test_get_diagnostics_resyncs_edited_open_dependency(tmp_path: Path) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    dependency.write_text("VALUE = 'changed'\n", encoding="utf-8", newline="")

    await backend.get_diagnostics(str(importer))

    uri = path_to_uri(str(dependency))
    change = next(payload for name, payload in client.notifications if name == "textDocument/didChange")
    assert change == {
        "textDocument": {"uri": uri, "version": 2},
        "contentChanges": [{"text": "VALUE = 'changed'\n"}],
    }
    order = [(event, method) for event, method, _target in client.events]
    assert order.index(("notify", "textDocument/didChange")) < order.index(("request", "textDocument/diagnostic"))


_FIRST_LINE = Range(start=Position(line=0, character=0), end=Position(line=0, character=1))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "method"),
    [
        (lambda backend, path: backend.get_hover(path, 0, 0), "textDocument/hover"),
        (lambda backend, path: backend.get_references(path, 0, 0, True), "textDocument/references"),
        (lambda backend, path: backend.get_code_actions(path, _FIRST_LINE, []), "textDocument/codeAction"),
        (lambda backend, path: backend.get_inlay_hints(path, 0, 0, 0, 1), "textDocument/inlayHint"),
        (lambda backend, path: backend.get_semantic_tokens(path), "textDocument/semanticTokens/full"),
        (lambda backend, path: backend.workspace_symbol("VALUE"), "workspace/symbol"),
    ],
    ids=["hover", "references", "code_actions", "inlay_hints", "semantic_tokens", "workspace_symbol"],
)
async def test_semantic_request_resyncs_edited_open_dependency(
    tmp_path: Path,
    call: Callable[[PyrightLSPClient, str], Awaitable[object]],
    method: str,
) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    dependency.write_text("VALUE = 'changed'\n", encoding="utf-8")

    await call(backend, str(importer))

    assert client.methods_for(dependency) == ["textDocument/didChange"]
    order = [(event, name) for event, name, _target in client.events]
    assert order.index(("notify", "textDocument/didChange")) < order.index(("request", method))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        lambda backend, path: backend.get_document_symbols(path),
        lambda backend, path: backend.get_folding_ranges(path),
        lambda backend, path: backend.get_selection_range(path, [Position(line=0, character=0)]),
        # A follow-up carries positions from its prepare request, which already resynchronized.
        lambda backend, path: backend.get_incoming_calls(
            CallHierarchyItem(name="x", kind="function", file_path=path, range=_FIRST_LINE)
        ),
    ],
    ids=["document_symbols", "folding_ranges", "selection_range", "incoming_calls"],
)
async def test_syntactic_and_follow_up_requests_leave_open_dependency_alone(
    tmp_path: Path, call: Callable[[PyrightLSPClient, str], Awaitable[object]]
) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    dependency.write_text("VALUE = 'changed'\n", encoding="utf-8")

    await call(backend, str(importer))

    assert client.methods_for(dependency) == []


@pytest.mark.asyncio
async def test_get_diagnostics_leaves_unchanged_open_dependency_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    reads: list[Path] = []
    original = Path.read_text

    def counting_read(self: Path, *args: Any, **kwargs: Any) -> str:
        reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read)

    await backend.get_diagnostics(str(importer))

    assert client.methods_for(dependency) == []
    assert dependency not in reads  # stat stamp equal: the dependency is not re-read


@pytest.mark.asyncio
async def test_get_diagnostics_stamp_change_with_same_text_sends_no_change(tmp_path: Path) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    _bump_mtime(dependency)

    await backend.get_diagnostics(str(importer))

    assert client.methods_for(dependency) == []
    assert not any(name == "textDocument/didChange" for name, _ in client.notifications)


@pytest.mark.asyncio
async def test_get_diagnostics_closes_deleted_open_dependency(tmp_path: Path) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    dependency.unlink()

    assert await backend.get_diagnostics(str(importer)) == []

    assert client.methods_for(dependency) == ["textDocument/didClose"]
    assert not backend.is_tracked(str(dependency))
    client.events.clear()
    await backend.get_diagnostics(str(importer))
    assert client.methods_for(dependency) == []  # closed once, not on every call


@pytest.mark.asyncio
async def test_get_diagnostics_closes_unreadable_open_dependency(tmp_path: Path) -> None:
    backend, client, importer, dependency = await _open_dependency(tmp_path)
    dependency.write_bytes(b"\xff\xfe\x00bad")

    assert await backend.get_diagnostics(str(importer)) == []

    assert client.methods_for(dependency) == ["textDocument/didClose"]
    assert not backend.is_tracked(str(dependency))


@pytest.mark.asyncio
async def test_get_diagnostics_requested_file_missing_still_raises_input_error(tmp_path: Path) -> None:
    backend, client, _importer, dependency = await _open_dependency(tmp_path)
    dependency.unlink()

    with pytest.raises(ToolInputError, match="file_path does not exist"):
        await backend.get_diagnostics(str(dependency))

    assert client.methods_for(dependency) == []  # the requested file is rejected, not silently closed


@pytest.mark.asyncio
async def test_stamp_is_captured_before_the_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An edit landing between the read and the stat must still be resynchronized."""
    client = OrderedClient()
    backend, importer = _diagnostics_harness(tmp_path, client)
    dependency = tmp_path / "dep.py"
    dependency.write_text("VALUE = 1\n", encoding="utf-8")
    original = Path.read_text
    raced = False

    def racing_read(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal raced
        text = original(self, *args, **kwargs)
        if self == dependency and not raced:
            raced = True
            dependency.write_text("VALUE = 'raced'\n", encoding="utf-8")
            _bump_mtime(dependency)
        return text

    monkeypatch.setattr(Path, "read_text", racing_read)
    await backend.get_diagnostics(str(dependency))  # opens the OLD text; the file changes right after the read
    client.events.clear()

    await backend.get_diagnostics(str(importer))

    assert client.methods_for(dependency) == ["textDocument/didChange"]


@pytest.mark.asyncio
async def test_failed_change_send_drops_the_stamp_so_the_next_call_retries(tmp_path: Path) -> None:
    class FailingChange(OrderedClient):
        fail = True

        async def send_notification(self, method: str, params: dict[str, JSONValue]) -> None:
            if method == "textDocument/didChange" and self.fail:
                self.fail = False
                raise RuntimeError("send interrupted")
            await super().send_notification(method, params)

    client = FailingChange()
    backend, importer = _diagnostics_harness(tmp_path, client)
    dependency = tmp_path / "dep.py"
    dependency.write_text("VALUE = 1\n", encoding="utf-8")
    await backend.get_diagnostics(str(dependency))
    dependency.write_text("VALUE = 22\n", encoding="utf-8")  # size differs: no reliance on mtime resolution

    with pytest.raises(RuntimeError, match="send interrupted"):
        await backend.get_diagnostics(str(importer))
    assert not backend.has_stamp(str(dependency))
    client.events.clear()

    await backend.get_diagnostics(str(importer))

    assert client.methods_for(dependency) == ["textDocument/didChange"]
    assert backend.has_stamp(str(dependency))


@pytest.mark.asyncio
async def test_peer_resync_refuses_a_replaced_transport(tmp_path: Path) -> None:
    backend, _client, _importer, _dependency = await _open_dependency(tmp_path)
    stale = cast(LSPClient, OrderedClient())

    with pytest.raises(PyrightError, match="session changed"):
        await backend.sync_peers(stale)


@pytest.mark.asyncio
async def test_get_diagnostics_many_resyncs_open_documents_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from python_refactor_mcp.backends import pyright_lsp

    backend, client, importer, dependency = await _open_dependency(tmp_path)
    second = tmp_path / "second.py"
    second.write_text("y = 1\n", encoding="utf-8")
    stats: list[str] = []
    original = pyright_lsp.stamp_of

    def counting_stamp(path: str) -> tuple[int, int]:
        stats.append(path)
        return original(path)

    monkeypatch.setattr(pyright_lsp, "stamp_of", counting_stamp)

    results = await backend.get_diagnostics_many([str(importer), str(second)])

    assert [type(item) for item in results] == [list, list]
    assert stats.count(str(dependency)) == 1  # one sweep for the batch, not one per file


@pytest.mark.asyncio
async def test_get_diagnostics_many_returns_failures_per_path(tmp_path: Path) -> None:
    client = OrderedClient()
    backend, importer = _diagnostics_harness(tmp_path, client)
    missing = tmp_path / "missing.py"

    results = await backend.get_diagnostics_many([str(missing), str(importer)], concurrency=2)

    assert isinstance(results[0], ToolInputError)
    assert results[1] == []


@pytest.mark.asyncio
async def test_get_diagnostics_many_stops_at_the_first_failure_when_asked(tmp_path: Path) -> None:
    client = OrderedClient()
    backend, importer = _diagnostics_harness(tmp_path, client)
    missing = tmp_path / "missing.py"

    results = await backend.get_diagnostics_many([str(missing), str(importer)], stop_on_error=True)

    assert len(results) == 1
    assert isinstance(results[0], ToolInputError)
    assert client.methods_for(importer) == []  # the later file was never opened


@pytest.mark.asyncio
async def test_get_diagnostics_many_propagates_cancellation(tmp_path: Path) -> None:
    class CancellingClient(OrderedClient):
        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            raise asyncio.CancelledError

    backend, importer = _diagnostics_harness(tmp_path, CancellingClient())

    with pytest.raises(asyncio.CancelledError):
        await backend.get_diagnostics_many([str(importer)], concurrency=4)


@pytest.mark.asyncio
async def test_get_diagnostics_many_cancels_sibling_pulls_when_one_is_cancelled(tmp_path: Path) -> None:
    sibling_started = asyncio.Event()
    sibling_cancelled = asyncio.Event()

    class SplitClient(OrderedClient):
        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            document = params["textDocument"]
            assert isinstance(document, dict)
            if str(document["uri"]).endswith("a.py"):
                await sibling_started.wait()
                raise asyncio.CancelledError
            sibling_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                sibling_cancelled.set()
                raise
            raise AssertionError("unreachable")

    backend, _importer = _diagnostics_harness(tmp_path, SplitClient())
    first = tmp_path / "a.py"
    second = tmp_path / "b.py"
    first.write_text("x = 1\n", encoding="utf-8")
    second.write_text("y = 1\n", encoding="utf-8")

    with pytest.raises(asyncio.CancelledError):
        await backend.get_diagnostics_many([str(first), str(second)], concurrency=2)

    assert sibling_cancelled.is_set()  # the surviving pull was cancelled and awaited, not left running


@pytest.mark.asyncio
async def test_get_diagnostics_many_validates_its_modes(tmp_path: Path) -> None:
    backend, importer = _diagnostics_harness(tmp_path, OrderedClient())

    with pytest.raises(ValueError, match="stop_on_error"):
        await backend.get_diagnostics_many([str(importer)], concurrency=2, stop_on_error=True)
    with pytest.raises(ValueError, match="concurrency"):
        await backend.get_diagnostics_many([str(importer)], concurrency=0)
    assert await backend.get_diagnostics_many([]) == []


# ── start() refuses a closed backend ──────────────────────────────────


def _candidate_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clients: list[LifecycleLSPClient]
) -> tuple[ClosableClientHarness, list[LifecycleLSPClient]]:
    """A backend whose candidate commands each get the next scripted client; also returns the spawn log."""
    backend = _closable_harness(tmp_path, LifecycleLSPClient())
    spawned: list[LifecycleLSPClient] = []
    pending = iter(clients)

    def make() -> LSPClient:
        client = next(pending)
        spawned.append(client)
        return cast(LSPClient, client)

    monkeypatch.setattr(backend, "_candidate_commands", lambda: [[f"fake-{i}"] for i in range(len(clients))])
    monkeypatch.setattr(backend, "_make_client", make)
    return backend, spawned


@pytest.mark.asyncio
async def test_start_after_shutdown_raises_and_spawns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, spawned = _candidate_harness(tmp_path, monkeypatch, [LifecycleLSPClient()])
    await backend.shutdown()

    with pytest.raises(PyrightError, match="shut down"):
        await backend.start()

    assert spawned == []
    assert backend.is_running is False


@pytest.mark.asyncio
async def test_start_on_an_open_backend_still_starts_the_first_working_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = LifecycleLSPClient(), LifecycleLSPClient()
    backend, spawned = _candidate_harness(tmp_path, monkeypatch, [first, second])

    await backend.start()

    assert spawned == [first]
    assert first.alive is True
    assert backend.is_running is True


@pytest.mark.asyncio
async def test_start_twice_raises_and_keeps_the_running_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second ``start`` must not replace (and so orphan) the running transport."""
    first, second = LifecycleLSPClient(), LifecycleLSPClient()
    backend, spawned = _candidate_harness(tmp_path, monkeypatch, [first, second])
    await backend.start()

    with pytest.raises(PyrightError, match="already started"):
        await backend.start()

    assert spawned == [first]
    assert first.alive is True
    assert backend.is_running is True


@pytest.mark.asyncio
async def test_shutdown_during_the_first_candidates_start_stops_it_and_spawns_no_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first candidate comes up after shutdown began: it is stopped, the close error surfaces."""
    first, second = LifecycleLSPClient(), LifecycleLSPClient()
    gate = asyncio.Event()
    first.start_gate = gate
    backend, spawned = _candidate_harness(tmp_path, monkeypatch, [first, second])

    starting = asyncio.create_task(backend.start())
    await first.entered_start.wait()
    shutting_down = asyncio.create_task(backend.shutdown())
    await asyncio.sleep(0)
    assert not shutting_down.done()  # queued behind the start, which holds the restart lock
    gate.set()

    with pytest.raises(PyrightError, match="shut down") as raised:
        await starting
    await shutting_down
    assert "Unable to start" not in str(raised.value)
    assert spawned == [first]
    assert second.start_calls == 0
    assert first.alive is False
    assert backend.is_running is False


@pytest.mark.asyncio
async def test_shutdown_during_a_failing_first_candidate_does_not_try_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate that fails after shutdown began is not recorded as a startup failure that moves on."""

    class FailingStart(LifecycleLSPClient):
        async def start(self, command: list[str]) -> None:
            await super().start(command)
            raise RuntimeError("cannot launch")

    first, second = FailingStart(), LifecycleLSPClient()
    gate = asyncio.Event()
    first.start_gate = gate
    backend, spawned = _candidate_harness(tmp_path, monkeypatch, [first, second])

    starting = asyncio.create_task(backend.start())
    await first.entered_start.wait()
    shutting_down = asyncio.create_task(backend.shutdown())
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(PyrightError, match="shut down") as raised:
        await starting
    await shutting_down
    assert "Unable to start" not in str(raised.value)
    assert spawned == [first]
    assert second.start_calls == 0
    assert backend.is_running is False


@pytest.mark.asyncio
async def test_shutdown_during_the_only_candidate_failing_reports_the_close_not_the_aggregate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last (here: only) candidate fails after shutdown began: a closed backend reports the close."""

    class FailingStart(LifecycleLSPClient):
        async def start(self, command: list[str]) -> None:
            await super().start(command)
            raise RuntimeError("cannot launch")

    only = FailingStart()
    gate = asyncio.Event()
    only.start_gate = gate
    backend, spawned = _candidate_harness(tmp_path, monkeypatch, [only])

    starting = asyncio.create_task(backend.start())
    await only.entered_start.wait()
    shutting_down = asyncio.create_task(backend.shutdown())
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(PyrightError, match="shut down") as raised:
        await starting
    await shutting_down
    assert "Unable to start" not in str(raised.value)
    assert spawned == [only]


@pytest.mark.asyncio
async def test_a_failing_shutdown_of_the_fresh_client_does_not_mask_the_close_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class StubbornShutdown(LifecycleLSPClient):
        async def shutdown(self) -> None:
            raise OSError("cannot terminate")

    first = StubbornShutdown()
    gate = asyncio.Event()
    first.start_gate = gate
    backend, _spawned = _candidate_harness(tmp_path, monkeypatch, [first])

    starting = asyncio.create_task(backend.start())
    await first.entered_start.wait()
    shutting_down = asyncio.create_task(backend.shutdown())
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(PyrightError, match="shut down"):
        await starting
    with pytest.raises(OSError, match="cannot terminate"):
        await shutting_down  # the backend's own shutdown still reports the stuck process


# ── Scan-opened documents are closed again ────────────────────────────


@pytest.mark.asyncio
async def test_get_diagnostics_many_closes_only_the_documents_it_opened(tmp_path: Path) -> None:
    backend, client, _importer, dependency = await _open_dependency(tmp_path)
    fresh = tmp_path / "fresh.py"
    fresh.write_text("y = 1\n", encoding="utf-8")

    results = await backend.get_diagnostics_many([str(dependency), str(fresh)], close_opened=True)

    assert results == [[], []]
    assert client.methods_for(fresh) == ["textDocument/didOpen", "textDocument/didClose"]
    assert not backend.is_tracked(str(fresh))
    assert client.methods_for(dependency) == []  # already open before the call: left open
    assert backend.is_tracked(str(dependency))


@pytest.mark.asyncio
async def test_get_diagnostics_many_keeps_documents_open_by_default(tmp_path: Path) -> None:
    client = OrderedClient()
    backend, importer = _diagnostics_harness(tmp_path, client)

    await backend.get_diagnostics_many([str(importer)])

    assert backend.is_tracked(str(importer))
    assert client.methods_for(importer) == ["textDocument/didOpen"]


@pytest.mark.asyncio
async def test_get_diagnostics_many_closes_opened_documents_even_when_a_pull_fails(tmp_path: Path) -> None:
    client = OrderedClient()
    client._responses["textDocument/diagnostic"] = {"error": {"code": -32603, "message": "boom"}}
    backend, importer = _diagnostics_harness(tmp_path, client)

    results = await backend.get_diagnostics_many([str(importer)], close_opened=True)

    assert isinstance(results[0], PyrightError)
    assert not backend.is_tracked(str(importer))
    assert client.methods_for(importer)[-1] == "textDocument/didClose"


@pytest.mark.asyncio
async def test_closed_scan_document_is_reopened_by_the_next_request(tmp_path: Path) -> None:
    client = OrderedClient()
    backend, importer = _diagnostics_harness(tmp_path, client)
    await backend.get_diagnostics_many([str(importer)], close_opened=True)
    client.events.clear()

    await backend.get_diagnostics(str(importer))

    assert client.methods_for(importer) == ["textDocument/didOpen"]
    opened = [payload for name, payload in client.notifications if name == "textDocument/didOpen"][-1]
    assert opened["textDocument"]["version"] == 2  # type: ignore[index]  # versions stay monotonic across a close


@pytest.mark.asyncio
async def test_get_diagnostics_many_closes_opened_documents_when_cancelled(tmp_path: Path) -> None:
    class CancellingClient(OrderedClient):
        async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
            raise asyncio.CancelledError

    client = CancellingClient()
    backend, importer = _diagnostics_harness(tmp_path, client)

    with pytest.raises(asyncio.CancelledError):
        await backend.get_diagnostics_many([str(importer)], concurrency=2, close_opened=True)

    assert not backend.is_tracked(str(importer))


# ── Scan-opened documents have owners ─────────────────────────────────


class GatedClient(OrderedClient):
    """Blocks the n-th diagnostic request on its own gate, so overlap is scripted, not timed."""

    def __init__(self) -> None:
        super().__init__()
        self.gates: list[asyncio.Event] = []
        self.entered: list[asyncio.Event] = []
        self._calls = 0

    def expect(self, count: int) -> None:
        self.gates = [asyncio.Event() for _ in range(count)]
        self.entered = [asyncio.Event() for _ in range(count)]

    async def send_request(self, method: str, params: dict[str, JSONValue]) -> JSONDict:
        index = self._calls
        self._calls += 1
        if index < len(self.gates):
            self.entered[index].set()
            await self.gates[index].wait()
        return await super().send_request(method, params)


@pytest.mark.asyncio
async def test_overlapping_scans_close_a_shared_document_only_when_the_last_scan_ends(tmp_path: Path) -> None:
    client = GatedClient()
    backend, shared = _diagnostics_harness(tmp_path, client)
    client.expect(2)

    first = asyncio.create_task(backend.get_diagnostics_many([str(shared)], close_opened=True))
    await client.entered[0].wait()
    second = asyncio.create_task(backend.get_diagnostics_many([str(shared)], close_opened=True))
    await client.entered[1].wait()

    client.gates[0].set()
    await first
    assert backend.is_tracked(str(shared))  # the second scan is still pulling it
    assert client.methods_for(shared) == ["textDocument/didOpen"]

    client.gates[1].set()
    await second
    assert not backend.is_tracked(str(shared))
    assert client.methods_for(shared) == ["textDocument/didOpen", "textDocument/didClose"]
    assert backend.scan_state() == ({}, set())


@pytest.mark.asyncio
async def test_scan_does_not_close_a_document_a_concurrent_request_adopted(tmp_path: Path) -> None:
    client = GatedClient()
    backend, shared = _diagnostics_harness(tmp_path, client)
    client.expect(1)

    scan = asyncio.create_task(backend.get_diagnostics_many([str(shared)], close_opened=True))
    await client.entered[0].wait()  # the scan opened the document and is mid-pull
    await backend.get_diagnostics(str(shared))  # an ordinary request now uses it
    client.gates[0].set()
    await scan

    assert backend.is_tracked(str(shared))  # the request's document is not the scan's to close
    assert "textDocument/didClose" not in client.methods_for(shared)
    assert backend.scan_state() == ({}, set())


@pytest.mark.asyncio
async def test_scan_of_an_already_open_document_never_claims_it(tmp_path: Path) -> None:
    client = GatedClient()
    backend, shared = _diagnostics_harness(tmp_path, client)
    await backend.get_diagnostics(str(shared))
    client.events.clear()

    await backend.get_diagnostics_many([str(shared)], close_opened=True)

    assert backend.is_tracked(str(shared))
    assert client.methods_for(shared) == []
    assert backend.scan_state() == ({}, set())


async def _two_scanned_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_close_raises: BaseException
) -> tuple[DiagnosticsHarness, OrderedClient, Path, Path, list[str]]:
    client = OrderedClient()
    backend, first = _diagnostics_harness(tmp_path, client)
    second = tmp_path / "z_second.py"
    second.write_text("y = 1\n", encoding="utf-8")
    real_close = backend.close_for_test
    attempted: list[str] = []

    async def failing_first(path: str) -> None:
        attempted.append(path)
        if len(attempted) == 1:
            raise first_close_raises
        await real_close(path)

    monkeypatch.setattr(backend, "_close_document", failing_first)
    return backend, client, first, second, attempted


@pytest.mark.asyncio
async def test_a_failing_close_does_not_strand_the_other_paths_bookkeeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, client, first, second, attempted = await _two_scanned_paths(
        tmp_path, monkeypatch, OSError("pipe closed")
    )

    results = await backend.get_diagnostics_many([str(first), str(second)], close_opened=True)

    assert results == [[], []]  # the scan's own result is not replaced by the close failure
    assert backend.scan_state() == ({}, set())
    assert len(attempted) == 2  # the second path was still closed after the first failed
    assert not backend.is_tracked(str(second))


@pytest.mark.asyncio
async def test_cancellation_during_a_close_settles_every_path_before_propagating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend, client, first, second, attempted = await _two_scanned_paths(
        tmp_path, monkeypatch, asyncio.CancelledError()
    )

    with pytest.raises(asyncio.CancelledError):
        await backend.get_diagnostics_many([str(first), str(second)], close_opened=True)

    assert backend.scan_state() == ({}, set())
    assert len(attempted) == 2
    assert not backend.is_tracked(str(second))


@pytest.mark.asyncio
async def test_cancellation_while_waiting_for_the_document_lock_still_settles_bookkeeping(
    tmp_path: Path,
) -> None:
    client = OrderedClient()
    backend, sample = _diagnostics_harness(tmp_path, client)
    await backend.hold_lock_then_release_scan(str(sample))

    assert backend.scan_state() == ({}, set())
