"""Grounding, boundary, cancellation and fallback behavior for local intent search."""

from __future__ import annotations

import asyncio
import ctypes
import gc
import hashlib
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import httpx2
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from python_refactor_mcp import tool_registry, tool_runtime
from python_refactor_mcp.backends._threading import run_in_thread, worker_lease_scope
from python_refactor_mcp.errors import ToolInputError
from python_refactor_mcp.tools.search import _intent_source_windows as native
from python_refactor_mcp.tools.search import intent


@pytest.fixture(autouse=True)
def local_model_configuration(monkeypatch):
    monkeypatch.setenv("PYTHON_REFACTOR_MCP_INTENT_MODEL", intent.DEFAULT_MODEL)
    monkeypatch.setenv("PYTHON_REFACTOR_MCP_OLLAMA_URL", "http://127.0.0.1:11434")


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


def test_native_enumeration_rejects_junction_before_listing(source, monkeypatch):
    """A cyclic junction is never opened or enumerated."""
    junction = source.parent / "cycle"
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junction), str(source.parent)],
        check=True,
        capture_output=True,
    )
    opens = []
    original = native._open_native

    def track_open(api, name, parent, access, share=native._SHARE_RW):
        opens.append(name)
        return original(api, name, parent, access, share)

    monkeypatch.setattr(native, "_open_native", track_open)
    result = intent.collect_candidates(source.parent, "workspace")
    assert result.scanned_files == 1
    assert "cycle" not in opens
    (failure,) = result.failures
    assert (failure.file_path, failure.phase, failure.error_type) == (str(junction), "enumerate", "SourceBoundaryError")


def test_native_enumeration_paginates_verified_handles(tmp_path, monkeypatch):
    folder = tmp_path / "nested"
    folder.mkdir()
    for index in range(140):
        (folder / (f"{index:03d}" + "x" * 220 + ".txt")).touch()
    (folder / "zz_source.py").write_bytes(b"def nested_caller(): pass\n")
    api = native._native()
    call = api.file_info
    pages = []

    def count(handle, kind, ptr, size):
        success = call(handle, kind, ptr, size)
        if kind in (native._FILE_ID_EXTD_DIRECTORY_INFO, native._FILE_ID_EXTD_DIRECTORY_RESTART_INFO):
            pages.append((handle, bool(success)))
        return success

    monkeypatch.setattr(api, "file_info", count)
    result = intent.collect_candidates(tmp_path, "nested caller")
    assert result.scanned_files == 1 and result.failures == []
    assert result.candidates[0].hit.symbol.name == "nested_caller"
    assert any(pages.count((handle, True)) > 1 for handle, _ in pages)


def test_native_enumeration_keeps_healthy_siblings(source, monkeypatch):
    hidden = source.parent / "denied"
    hidden.mkdir()
    (hidden / "unread.py").write_bytes(b"def unused(): pass\n")
    original = native._open_native

    def deny(api, name, parent, access, share=native._SHARE_RW):
        if name == "denied":
            raise PermissionError("internal denied fixture")
        return original(api, name, parent, access, share)

    monkeypatch.setattr(native, "_open_native", deny)
    snapshot = intent.collect_candidates(source.parent, "workspace")
    assert snapshot.scanned_files == 1 and snapshot.candidates
    (failure,) = snapshot.failures
    assert (failure.file_path, failure.phase, failure.error_type) == (str(hidden), "enumerate", "PermissionError")


async def test_native_enumeration_identity_mismatch_prevents_source_read_and_model_request(source, monkeypatch):
    entries = native._entries
    mismatches = []

    def change_enumerated_identity(directory, deadline):
        for entry in entries(directory, deadline):
            if entry.name == source.name:
                mismatches.append(entry.name)
                file_id = entry.file_id
                entry = replace(entry, file_id=bytes([file_id[0] ^ 1]) + file_id[1:])
            yield entry

    def unexpected_read(*args):
        pytest.fail("source bytes were read through a handle with the wrong enumerated identity")

    def unexpected_request(request):
        pytest.fail("model request made for a rejected candidate")

    monkeypatch.setattr(native, "_entries", change_enumerated_identity)
    monkeypatch.setattr(native, "_read_file", unexpected_read)
    install_transport(monkeypatch, unexpected_request)
    result = await intent.intent_search(source.parent, "workspace request", 1)

    assert mismatches == [source.name]
    assert result.items == [] and result.candidate_count == result.scanned_files == 0
    assert result.model_status == "not_needed"
    (failure,) = result.scan_failures
    assert (failure.file_path, failure.phase, failure.error_type) == (str(source), "read", "SourceBoundaryError")


@pytest.mark.parametrize("next_offset,name_bytes", [(1, 2), (88, 4), (0, 511), (0, 3), (0, 0)])
def test_native_enumeration_rejects_malformed_records(next_offset, name_bytes):
    page = ctypes.create_string_buffer(native._PAGE_BYTES)
    native._DIRECTORY_ENTRY.pack_into(page, 0, next_offset, 0, name_bytes, b"\1" * 16)
    with pytest.raises(native.DirectoryRecordError):
        list(native._page_entries(page))


def test_verified_handles_attest_volume_root_and_share_separate_pin(tmp_path, monkeypatch):
    original = native._root_identity
    observations = []

    def attest(handle):
        identity = original(handle)
        observations.append((handle.value, identity))
        return identity

    monkeypatch.setattr(native, "_root_identity", attest)
    root = tmp_path / "workspace"
    root.mkdir()
    renamed = tmp_path / "renamed"
    with native.bind_workspace(root, deadline=time.monotonic() + 10, pin=True) as workspace:
        assert workspace.pin is not None
        assert workspace.pin._handle.value != workspace.directory.value
        assert workspace.identity == workspace.pin.identity
        with pytest.raises(PermissionError):
            root.rename(renamed)
        filesystem = native._filesystem(workspace.directory)
        print(f"verified filesystem: {tmp_path.drive} {filesystem}")
        assert filesystem in {"NTFS", "ReFS"}
    assert len({handle for handle, _ in observations}) == 3
    assert len({identity for _, identity in observations}) == 1
    root.rename(renamed)  # The distinct share-delete pin is still live.
    assert renamed.is_dir()


def test_root_identity_rejects_a_divergent_native_volume_handle(source, monkeypatch):
    original = native._root_identity
    calls = 0

    def attest(handle):
        nonlocal calls
        calls += 1
        identity = original(handle)
        if calls == 3:
            return native.SourceIdentity(identity.volume_guid, identity.volume_serial + 1, identity.file_id)
        return identity

    monkeypatch.setattr(native, "_root_identity", attest)
    with pytest.raises(intent.IntentSearchError):
        intent.collect_candidates(source.parent, "workspace")
    assert calls == 3


@pytest.mark.parametrize("mapping", [r"\??\C:\folder", r"\Device\Mup\fixture", r"\Device\Unclassified"])
def test_native_enumeration_checks_drive_mapping_before_open(source, monkeypatch, mapping):
    def report_mapping(name, buffer, size):
        buffer.value = mapping
        return len(mapping)

    monkeypatch.setattr(native._native(), "query_dos_device", report_mapping)
    monkeypatch.setattr(native, "_open_win32", lambda *args: pytest.fail("must reject before opening a drive"))
    with pytest.raises(intent.IntentSearchError):
        intent.collect_candidates(source.parent, "workspace")


def test_regular_file_and_sharing_are_verified(source, monkeypatch):
    root = source.parent
    subdir = root / "directory.py"
    subdir.mkdir()
    original = native._read_file
    reads = []

    def check_sharing(handle, count):
        reads.append(count)
        with pytest.raises(PermissionError):
            source.rename(root / "renamed.py")
        return original(handle, count)

    monkeypatch.setattr(native, "_read_file", check_sharing)
    deadline = time.monotonic() + 10
    with native.bind_workspace(root, deadline=deadline) as workspace:
        with pytest.raises(native.SourceBoundaryError):
            native.read_source(workspace, (subdir.name,), 1000, deadline)
        assert native.read_source(workspace, (source.name,), 1000, deadline).raw == source.read_bytes()
    assert reads == [1001]
    source.rename(root / "renamed.py")


def test_hard_link_is_rejected_before_read(source, monkeypatch):
    with native.bind_workspace(source.parent, deadline=time.monotonic() + 10) as workspace:
        filesystem = native._filesystem(workspace.directory)
    try:
        os.link(source, source.with_suffix(".saved"))
    except OSError as error:
        assert filesystem == "ReFS"
        assert error.winerror in {1, 50}
        print(f"ReFS hard-link result: {error!r}")
        _mock_standard_info(monkeypatch, "NumberOfLinks", 2)
    else:
        print(f"{filesystem} hard-link result: creation succeeded")
    monkeypatch.setattr(native, "_read_file", lambda *args: pytest.fail("linked file content was read"))
    snapshot = intent.collect_candidates(source.parent, "workspace")
    assert snapshot.scanned_files == 0
    (failure,) = snapshot.failures
    assert (failure.phase, failure.error_type) == ("read", "SourceBoundaryError")


def _mock_standard_info(monkeypatch, field, value, *, after=0):
    original = native._info
    checks = 0

    def change(handle, kind, output):
        nonlocal checks
        original(handle, kind, output)
        if kind == native._FILE_STANDARD_INFO:
            checks += 1
            if checks > after:
                setattr(output, field, value)

    monkeypatch.setattr(native, "_info", change)


def test_verified_handle_discards_data_when_delete_pending_after_read(source, monkeypatch):
    _mock_standard_info(monkeypatch, "DeletePending", 1, after=1)
    snapshot = intent.collect_candidates(source.parent, "workspace")
    assert not snapshot.candidates
    (failure,) = snapshot.failures
    assert (failure.phase, failure.error_type) == ("read", "SourceBoundaryError")


def test_source_identity_freshness_uses_exact_components(source, monkeypatch):
    snapshot = intent.collect_candidates(source.parent, "workspace")
    candidate = snapshot.candidates[0]
    case_variant = (candidate.components[0].upper(),)
    seen = []

    def read(workspace, components, limit, deadline):
        seen.append(components)
        return native.Source(components, candidate.identity, source.read_bytes())

    monkeypatch.setattr(native, "read_source", read)
    assert intent._fresh(
        [candidate, candidate, replace(candidate, components=case_variant)], source.parent, snapshot.root_pin
    )
    assert seen == [candidate.components, case_variant]


@pytest.mark.parametrize("abandonment", ["cancel", "timeout"])
async def test_abandoned_running_scan_owns_handles_until_worker_releases(source, monkeypatch, abandonment):
    loop = asyncio.get_running_loop()
    finished_scan = asyncio.Event()
    retired = asyncio.Event()
    pin_closed = asyncio.Event()
    release_worker = Event()
    api = native._native()
    close = api.close
    pins = set()
    closes = []

    def track_close(handle):
        closes.append(handle)
        result = close(handle)
        if handle in pins:
            loop.call_soon_threadsafe(pin_closed.set)
        return result

    def scan():
        snapshot = intent.collect_candidates(source.parent, "workspace")
        pins.add(snapshot.root_pin._handle.value)
        loop.call_soon_threadsafe(finished_scan.set)
        assert release_worker.wait(10)
        return snapshot

    monkeypatch.setattr(api, "close", track_close)
    scope = worker_lease_scope.set(lambda: retired.set)
    try:
        task = asyncio.create_task(
            run_in_thread(scan, timeout=2, error_cls=intent.IntentSearchError, op_name="controlled scan", executor=None)
        )
    finally:
        worker_lease_scope.reset(scope)
    try:
        await asyncio.wait_for(finished_scan.wait(), 5)
        if abandonment == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(intent.IntentSearchError) as failure:
                await task
            assert isinstance(failure.value.__cause__, TimeoutError)
            del failure  # The traceback also owns the completed worker task.
        assert closes and pins.isdisjoint(closes)
    finally:
        release_worker.set()
    del task
    await asyncio.wait_for(retired.wait(), 5)
    gc.collect()  # Timeout tracebacks can form cycles after their last external owner is released.
    await asyncio.wait_for(pin_closed.wait(), 5)
    assert closes.count(next(iter(pins))) == 1


async def test_abandoned_queued_scan_never_opens_handles(monkeypatch):
    loop = asyncio.get_running_loop()
    occupied = asyncio.Event()
    borrowed = asyncio.Event()
    release_executor = Event()

    def occupy():
        loop.call_soon_threadsafe(occupied.set)
        assert release_executor.wait(10)

    def borrow():
        borrowed.set()
        return lambda: None

    def forbidden(*args, **kwargs):
        pytest.fail("abandoned scan opened native handles")

    monkeypatch.setattr(native, "_native", forbidden)
    lease = worker_lease_scope.set(borrow)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            loop.set_default_executor(executor)
            blocker = loop.run_in_executor(None, occupy)
            try:
                await asyncio.wait_for(occupied.wait(), 5)
                task = asyncio.create_task(
                    run_in_thread(
                        native._native,
                        timeout=5,
                        error_cls=intent.IntentSearchError,
                        op_name="queued scan",
                        executor=None,
                    )
                )
                await asyncio.wait_for(borrowed.wait(), 5)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                release_executor.set()
            await blocker
            await loop.run_in_executor(None, lambda: None)
    finally:
        worker_lease_scope.reset(lease)


@pytest.mark.parametrize("transport_failure", [False, True])
async def test_verified_root_pin_releases_after_call_result(source, monkeypatch, transport_failure):
    loop = asyncio.get_running_loop()
    pin_closed = asyncio.Event()
    api = native._native()
    close = api.close
    collect = intent.collect_candidates
    pins = []
    closes = []

    def capture(root, query):
        snapshot = collect(root, query)
        pins.append(snapshot.root_pin._handle.value)
        return snapshot

    def track_close(handle):
        closes.append(handle)
        result = close(handle)
        if pins and handle == pins[0]:
            loop.call_soon_threadsafe(pin_closed.set)
        return result

    def handler(request):
        if transport_failure:
            raise RuntimeError("fixture transport failure")
        return reply(request, ["0"])

    monkeypatch.setattr(api, "close", track_close)
    monkeypatch.setattr(intent, "collect_candidates", capture)
    install_transport(monkeypatch, handler)
    if transport_failure:
        with pytest.raises(RuntimeError, match="fixture transport failure") as failure:
            await intent.intent_search(source.parent, "workspace request", 1)
        assert failure.value.__traceback__ is not None
    else:
        result = await intent.intent_search(source.parent, "workspace request", 1)
        assert result.model_status == "ranked"
    (pin,) = pins
    # The freshness worker's callable owns a pin reference that the executor thread drops only after it has
    # published the call result, so the close can trail the awaiter; wait for it as the abandonment tests do.
    await asyncio.wait_for(pin_closed.wait(), 5)
    assert closes.count(pin) == 1


async def test_cancelled_freshness_keeps_root_pin_until_worker_retires(source, monkeypatch):
    loop = asyncio.get_running_loop()
    entered_freshness = asyncio.Event()
    worker_retired = asyncio.Event()
    pin_closed = asyncio.Event()
    release_worker = Event()
    api = native._native()
    close = api.close
    collect = intent.collect_candidates
    read_source = native.read_source
    pins = []
    closes = []
    leases = 0

    def capture(root, query):
        snapshot = collect(root, query)
        pins.append(snapshot.root_pin._handle.value)
        return snapshot

    def track_close(handle):
        result = close(handle)
        if handle in pins:
            closes.append(handle)
            loop.call_soon_threadsafe(pin_closed.set)
        return result

    def pause_freshness(*args):
        loop.call_soon_threadsafe(entered_freshness.set)
        assert release_worker.wait(10)
        return read_source(*args)

    def borrow():
        nonlocal leases
        leases += 1
        return worker_retired.set if leases == 2 else lambda: None

    monkeypatch.setattr(api, "close", track_close)
    monkeypatch.setattr(intent, "collect_candidates", capture)
    monkeypatch.setattr(native, "read_source", pause_freshness)
    install_transport(monkeypatch, lambda request: reply(request, ["0"]))
    scope = worker_lease_scope.set(borrow)
    try:
        task = asyncio.create_task(intent.intent_search(source.parent, "workspace request", 1))
    finally:
        worker_lease_scope.reset(scope)
    try:
        await asyncio.wait_for(entered_freshness.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(pins) == 1 and closes == []
        assert not worker_retired.is_set()
    finally:
        release_worker.set()
        if entered_freshness.is_set():
            await asyncio.wait_for(worker_retired.wait(), 5)
    await asyncio.wait_for(pin_closed.wait(), 5)
    assert closes == pins


def test_unicode_name_uses_utf16_range(tmp_path):
    (tmp_path / "unicode.py").write_text('def 𝕘():\n    """Transmit counter."""\n    return 1\n', encoding="utf-8")
    hit = intent.collect_candidates(tmp_path, "transmit counter").candidates[0].hit
    assert (hit.symbol.range.start.character, hit.symbol.range.end.character) == (4, 6)


def test_first_line_bom_is_counted_in_source_offsets(tmp_path):
    raw = b"\xef\xbb\xbfdef transmit(): pass\n"
    (tmp_path / "bom.py").write_bytes(raw)
    hit = intent.collect_candidates(tmp_path, "transmit").candidates[0].hit
    assert hit.symbol.range.start.character == 5
    assert hit.symbol.range.end.character == 13
    assert hit.source_sha256 == hashlib.sha256(raw).hexdigest()
    assert (hit.excerpt_start_line, hit.excerpt) == (0, "def transmit(): pass")


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_parser_physical_line_matches_python(tmp_path, newline):
    body = '    """transmit\v\x85\u2028\u2029 counter"""'
    physical_lines = ["# coding: utf-8", "\fdef 𝕘():", body, "    return 1"]
    raw = (newline.join(physical_lines) + newline).encode()
    (tmp_path / "unicode.py").write_bytes(raw)
    hit = intent.collect_candidates(tmp_path, "transmit counter").candidates[0].hit
    assert (hit.symbol.range.start.line, hit.symbol.range.start.character) == (1, 5)
    assert (hit.symbol.range.end.line, hit.symbol.range.end.character) == (1, 7)
    assert hit.source_sha256 == hashlib.sha256(raw).hexdigest()
    assert (hit.excerpt_start_line, hit.excerpt) == (1, "\n".join(physical_lines[1:]))


def test_lone_cr_second_line_encoding_cookie(tmp_path):
    definition = ["def transmit():", '    """Transmit a café counter."""']
    raw = "\r".join(["", "# coding: cp1252", *definition, ""]).encode("cp1252")
    (tmp_path / "cookie.py").write_bytes(raw)
    hit = intent.collect_candidates(tmp_path, "transmit counter").candidates[0].hit
    assert (hit.symbol.range.start.line, hit.symbol.range.start.character, hit.symbol.range.end.character) == (2, 4, 12)
    assert hit.source_sha256 == hashlib.sha256(raw).hexdigest()
    assert (hit.excerpt_start_line, hit.excerpt) == (2, "\n".join(definition))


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
        "http://local\thost",
        "http://localhost@",
        "http://@localhost/",
        "http://localhost?",
        "http://localhost/#",
        "http://localhost:",
        "http://localhost:0",
        "http://localhost:65536",
        "http://[::1%fixture]",
    ],
)
def test_nonlocal_or_ambiguous_configuration_rejected(monkeypatch, endpoint):
    monkeypatch.setenv("PYTHON_REFACTOR_MCP_OLLAMA_URL", endpoint)
    with pytest.raises(ToolInputError):
        intent.local_endpoint()


def test_nonlocal_or_ambiguous_overlength_is_redacted(monkeypatch):
    monkeypatch.setattr(
        intent, "os", SimpleNamespace(environ={"PYTHON_REFACTOR_MCP_OLLAMA_URL": "http://localhost/" + "x" * 65536})
    )
    with pytest.raises(ToolInputError, match=r"^PYTHON_REFACTOR_MCP_OLLAMA_URL must be a valid loopback HTTP origin$"):
        intent.local_endpoint()


@pytest.mark.parametrize(
    "endpoint, sent",
    [
        ("http://127.0.0.2:11435", "http://127.0.0.2:11435/api/tags"),
        ("http://[::1]:11435/", "http://[::1]:11435/api/tags"),
        ("http://localhost:11435", "http://127.0.0.1:11435/api/tags"),
    ],
)
@pytest.mark.parametrize("prompt_count", [0, 8192 - 256 - 1])
async def test_local_transport_and_valid_model_envelope(monkeypatch, endpoint, sent, prompt_count):
    monkeypatch.setenv("PYTHON_REFACTOR_MCP_OLLAMA_URL", endpoint)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        response = reply(request, [])
        if request.url.path == "/api/chat":
            return httpx2.Response(200, json=json.loads(response.content) | {"prompt_eval_count": prompt_count})
        return response

    async with httpx2.AsyncClient(
        base_url=intent.local_endpoint(),
        transport=httpx2.MockTransport(handler),
        trust_env=False,
        follow_redirects=False,
    ) as client:
        assert await intent.rank_candidates("fixture", [], 1, client, intent.DEFAULT_MODEL) == []
    assert requests == [sent, sent.removesuffix("tags") + "chat"]


@pytest.mark.parametrize("override", [{"done": "true"}, {"prompt_eval_count": -1}])
async def test_model_protocol_rejects_wrong_completion_values_without_source(override):
    def handler(request):
        response = reply(request, [])
        if request.url.path == "/api/tags":
            return response
        return httpx2.Response(200, json=json.loads(response.content) | override)

    async with httpx2.AsyncClient(
        base_url="http://127.0.0.1",
        transport=httpx2.MockTransport(handler),
    ) as client:
        with pytest.raises(ValueError):
            await intent.rank_candidates("fixture", [], 1, client, intent.DEFAULT_MODEL)


async def test_unsupported_platform_short_circuits_registered_and_direct_calls(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unsupported host contacted registry, backends, native source or transport")

    monkeypatch.setattr(intent, "supports_intent_search", lambda: False)
    monkeypatch.setattr(tool_registry, "get_current_backends", forbidden)
    monkeypatch.setattr(tool_runtime, "get_multi_context", forbidden)
    monkeypatch.setattr(native, "_native", forbidden)
    monkeypatch.setattr(intent, "local_endpoint", forbidden)
    monkeypatch.setattr(intent.httpx2, "AsyncClient", forbidden)
    root = tmp_path / "nonexistent"
    mcp = MCPServer("unsupported host fixture", tools=tool_registry.build_tools("analysis"))
    with pytest.raises(ToolError, match=r"\[INTENT_SEARCH_UNSUPPORTED\]"):
        await mcp.call_tool("intent_search", {"root_path": str(root), "query": "anything"})
    with pytest.raises(ToolError, match=r"parameter: root_path"):
        await mcp.call_tool("intent_search", {"root_path": "relative", "query": "anything"})
    with pytest.raises(intent.IntentSearchUnsupportedError):
        intent.collect_candidates(root, "anything")
    with pytest.raises(intent.IntentSearchUnsupportedError):
        await intent.intent_search(root, "anything", 1)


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


@pytest.mark.parametrize("change", ["root_identity", "source_identity"])
async def test_equal_bytes_do_not_hide_identity_changes(source, monkeypatch, change):
    root = source.parent / "workspace"
    root.mkdir()
    source = source.rename(root / source.name)
    original_bytes = source.read_bytes()

    def handler(request):
        if request.url.path == "/api/chat":
            if change == "root_identity":
                root.rename(root.with_name("previous_workspace"))
                root.mkdir()
            else:
                source.rename(source.with_suffix(".saved"))
            source.write_bytes(original_bytes)
        return reply(request, ["0"])

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(root, "workspace request", 2)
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
        {"done": "true"},
        {"done": 1},
        {"prompt_eval_count": -1},
        {"prompt_eval_count": 8192 - 256},
    ],
)
async def test_incomplete_or_invalid_generation_is_explicit_fallback(source, monkeypatch, payload):
    def handler(request):
        response = reply(request, ["1", "0"])
        if request.url.path == "/api/tags":
            return response
        return httpx2.Response(200, json=json.loads(response.content) | payload)

    install_transport(monkeypatch, handler)
    result = await intent.intent_search(source.parent, "project request", 2)
    assert result.model_status == "invalid_response"
    lexical = intent.collect_candidates(source.parent, "project request").candidates
    assert len(lexical) == 2
    assert [item.symbol.name for item in result.items] == [candidate.hit.symbol.name for candidate in lexical]


@pytest.mark.parametrize("query,limit", [(" ", 5), ("x" * 501, 5), ("workspace", 0), ("workspace", 11)])
async def test_invalid_input_is_actionable(source, query, limit):
    with pytest.raises(ToolInputError):
        await intent.intent_search(source.parent, query, limit)
