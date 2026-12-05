"""Handle-relative, no-follow source access for Windows intent search."""

from __future__ import annotations

import ctypes as ct
import re
import struct
import time
from collections.abc import Generator, Iterator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as wt
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from python_refactor_mcp.models import ScanFailure
from python_refactor_mcp.util.file_filter import DEFAULT_EXCLUDE_DIRS, TEST_DIRECTORY_NAMES

_FILE_LIST_DIRECTORY = _FILE_READ_DATA = 0x0001
_FILE_TRAVERSE = 0x0020
_FILE_READ_ATTRIBUTES = 0x0080
_SYNCHRONIZE = 0x00100000
_DIRECTORY_ACCESS = _FILE_LIST_DIRECTORY | _FILE_TRAVERSE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
_DATA_ACCESS = _FILE_READ_DATA | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
_SHARE_RW = 0x03
_SHARE_DELETE = 0x04
_FILE_OPEN = 1
_OPEN_EXISTING = 3
_FILE_SYNCHRONOUS_IO_NONALERT = 0x20
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_DEVICE = 0x40
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_TYPE_DISK = 1
_FILE_STANDARD_INFO = 1
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_ID_INFO = 18
_FILE_ID_EXTD_DIRECTORY_INFO = 19
_FILE_ID_EXTD_DIRECTORY_RESTART_INFO = 20
_FILE_NAME_OPENED = 0x8
_VOLUME_NAME_GUID = 0x1
_ERROR_NO_MORE_FILES = 18
_INVALID_HANDLE = wt.HANDLE(-1).value
_PAGE_BYTES = 64 * 1024
_MAX_DEPTH = 256
# Header through FILE_ID_128. The counted UTF-16 name follows at offset 88.
_DIRECTORY_ENTRY = struct.Struct("<I52xII8x16s")
_GUID_ROOT = re.compile(
    r"\\\\\?\\Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\",
    re.IGNORECASE,
)
_DRIVE = re.compile(r"(?:\\\\\?\\)?([A-Z]:)\\", re.IGNORECASE)
_LOCAL_DEVICE = re.compile(r"\\Device\\HarddiskVolume[0-9]+", re.IGNORECASE)
_FORBIDDEN_NAME_CHARS = frozenset('\\/:*?"<>|\0')


class SourceBoundaryError(OSError):
    """A handle could not be verified as part of the local workspace."""


class FileTooLarge(OSError):
    """A source exceeds the intent search byte budget."""


class DirectoryRecordError(OSError):
    """Directory enumeration returned malformed or unverifiable records."""


class _UnicodeString(ct.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ct.c_void_p)]


class _ObjectAttributes(ct.Structure):
    _fields_ = [
        ("Length", wt.ULONG),
        ("RootDirectory", wt.HANDLE),
        ("ObjectName", ct.POINTER(_UnicodeString)),
        ("Attributes", wt.ULONG),
        ("SecurityDescriptor", ct.c_void_p),
        ("SecurityQualityOfService", ct.c_void_p),
    ]


class _IoStatusBlock(ct.Structure):
    _fields_ = [("StatusOrPointer", ct.c_void_p), ("Information", ct.c_size_t)]


class _FileIdInfo(ct.Structure):
    _fields_ = [("VolumeSerialNumber", ct.c_uint64), ("FileId", ct.c_ubyte * 16)]


class _FileAttributeTagInfo(ct.Structure):
    _fields_ = [("FileAttributes", wt.DWORD), ("ReparseTag", wt.DWORD)]


class _FileStandardInfo(ct.Structure):
    _fields_ = [
        ("AllocationSize", ct.c_int64),
        ("EndOfFile", ct.c_int64),
        ("NumberOfLinks", wt.DWORD),
        ("DeletePending", ct.c_ubyte),
        ("Directory", ct.c_ubyte),
    ]


class _Native:
    def __init__(self) -> None:
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        ntdll = ct.WinDLL("ntdll")
        ptr = ct.c_void_p
        self.create_file = self._bind(
            kernel.CreateFileW, wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, ptr, wt.DWORD, wt.DWORD, wt.HANDLE
        )
        self.nt_create_file = self._bind(
            ntdll.NtCreateFile,
            wt.LONG,
            ct.POINTER(wt.HANDLE),
            wt.DWORD,
            ct.POINTER(_ObjectAttributes),
            ct.POINTER(_IoStatusBlock),
            ptr,
            wt.ULONG,
            wt.ULONG,
            wt.ULONG,
            wt.ULONG,
            ptr,
            wt.ULONG,
        )
        self.to_win_error = self._bind(ntdll.RtlNtStatusToDosError, wt.ULONG, wt.LONG)
        self.close = self._bind(kernel.CloseHandle, wt.BOOL, wt.HANDLE)
        self.drive_type = self._bind(kernel.GetDriveTypeW, wt.UINT, wt.LPCWSTR)
        self.query_dos_device = self._bind(kernel.QueryDosDeviceW, wt.DWORD, wt.LPCWSTR, wt.LPWSTR, wt.DWORD)
        self.final_name = self._bind(
            kernel.GetFinalPathNameByHandleW, wt.DWORD, wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD
        )
        self.file_type = self._bind(kernel.GetFileType, wt.DWORD, wt.HANDLE)
        self.file_info = self._bind(kernel.GetFileInformationByHandleEx, wt.BOOL, wt.HANDLE, ct.c_int, ptr, wt.DWORD)
        self.volume_info = self._bind(
            kernel.GetVolumeInformationByHandleW,
            wt.BOOL,
            wt.HANDLE,
            wt.LPWSTR,
            wt.DWORD,
            ptr,
            ptr,
            ptr,
            wt.LPWSTR,
            wt.DWORD,
        )
        self.read = self._bind(kernel.ReadFile, wt.BOOL, wt.HANDLE, ptr, wt.DWORD, ct.POINTER(wt.DWORD), ptr)

    @staticmethod
    def _bind(func: Any, result: Any, *params: Any) -> Any:
        func.restype = result
        func.argtypes = params
        return func


@cache
def _native() -> _Native:
    return _Native()


class _Handle:
    """Unique native ownership, including the pin retained by a scan result."""

    def __init__(self, api: _Native, value: int) -> None:
        self.api = api
        self.value = value

    def __enter__(self) -> _Handle:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        value, self.value = self.value, 0
        if value:
            self.api.close(value)

    def __del__(self) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    volume_guid: str
    volume_serial: int
    file_id: bytes


@dataclass(frozen=True, slots=True)
class RootPin:
    identity: SourceIdentity
    _handle: _Handle


@dataclass(frozen=True, slots=True)
class Source:
    components: tuple[str, ...]
    identity: SourceIdentity
    raw: bytes


@dataclass(frozen=True, slots=True)
class _DirectoryEntry:
    name: str
    attributes: int
    file_id: bytes


def _check_component(name: str) -> None:
    if (
        not name
        or name in {".", ".."}
        or len(name.encode("utf-16-le", "surrogatepass")) > 510
        or _FORBIDDEN_NAME_CHARS.intersection(name)
        or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in name)
    ):
        raise SourceBoundaryError("Invalid source name component")


def _open_win32(api: _Native, path: str) -> _Handle:
    handle = api.create_file(
        path,
        _DIRECTORY_ACCESS,
        _SHARE_RW,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _OPEN_REPARSE_POINT,
        None,
    )
    if handle in (None, _INVALID_HANDLE):
        raise ct.WinError(ct.get_last_error())
    return _Handle(api, handle)


def _open_native(api: _Native, name: str, parent: _Handle | None, access: int, share: int = _SHARE_RW) -> _Handle:
    if parent is not None:
        _check_component(name)
    encoded = name.encode("utf-16-le", "surrogatepass")
    buffer = ct.create_string_buffer(encoded, len(encoded) + 2)
    path = _UnicodeString(len(encoded), len(buffer), ct.addressof(buffer))
    # The canonical root and enumerated children use exact observed component spellings.
    attrs = _ObjectAttributes(ct.sizeof(_ObjectAttributes), parent.value if parent else None, ct.pointer(path), 0)
    handle = wt.HANDLE()
    status = api.nt_create_file(
        ct.byref(handle),
        access,
        ct.byref(attrs),
        ct.byref(_IoStatusBlock()),
        None,
        0,
        share,
        _FILE_OPEN,
        _FILE_SYNCHRONOUS_IO_NONALERT | _OPEN_REPARSE_POINT,
        None,
        0,
    )
    if status < 0:
        raise ct.WinError(api.to_win_error(status))
    if handle.value is None:
        raise SourceBoundaryError("Native open returned no handle")
    return _Handle(api, handle.value)


def _info(handle: _Handle, kind: int, result: ct.Structure) -> None:
    if not handle.api.file_info(handle.value, kind, ct.byref(result), ct.sizeof(result)):
        raise ct.WinError(ct.get_last_error())


def _guid_path(handle: _Handle) -> str:
    buffer = ct.create_unicode_buffer(32768)
    size = handle.api.final_name(handle.value, buffer, len(buffer), _FILE_NAME_OPENED | _VOLUME_NAME_GUID)
    if size == 0:
        raise ct.WinError(ct.get_last_error())
    if size >= len(buffer):
        raise SourceBoundaryError("Volume GUID path exceeds the native limit")
    return buffer.value


def _identity(handle: _Handle, *, directory: bool, expected_volume: SourceIdentity | None = None) -> SourceIdentity:
    if handle.api.file_type(handle.value) != _FILE_TYPE_DISK:
        raise SourceBoundaryError("Source handle is not a disk object")
    tag = _FileAttributeTagInfo()
    _info(handle, _FILE_ATTRIBUTE_TAG_INFO, tag)
    if (
        tag.FileAttributes & (_FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DEVICE)
        or tag.ReparseTag
        or bool(tag.FileAttributes & _FILE_ATTRIBUTE_DIRECTORY) != directory
    ):
        raise SourceBoundaryError("Source handle has unsupported attributes or type")

    path = _guid_path(handle)
    guid = _GUID_ROOT.match(path)
    if guid is None or (expected_volume is None and guid.end() != len(path)):
        raise SourceBoundaryError("Expected a local GUID filesystem path")
    identifier = _FileIdInfo()
    _info(handle, _FILE_ID_INFO, identifier)
    identity = SourceIdentity(guid[0].lower(), identifier.VolumeSerialNumber, bytes(identifier.FileId))
    if not any(identity.file_id) or (
        expected_volume is not None
        and (
            identity.volume_guid != expected_volume.volume_guid
            or identity.volume_serial != expected_volume.volume_serial
        )
    ):
        raise SourceBoundaryError("Source has no matching volume and file identity")
    return identity


def _check_local_drive(api: _Native, drive: str) -> None:
    buffer = ct.create_unicode_buffer(32768)
    if not api.query_dos_device(drive, buffer, len(buffer)):
        raise ct.WinError(ct.get_last_error())
    # QueryDosDevice's first string is the active mapping, followed by previous mappings.
    if not _LOCAL_DEVICE.fullmatch(buffer.value) or api.drive_type(drive + "\\") != 3:
        raise SourceBoundaryError("Expected an ordinary fixed local drive mapping")


def _filesystem(handle: _Handle) -> str:
    name = ct.create_unicode_buffer(32)
    if not handle.api.volume_info(handle.value, None, 0, None, None, None, name, len(name)):
        raise ct.WinError(ct.get_last_error())
    return name.value


def _root_identity(handle: _Handle) -> SourceIdentity:
    identity = _identity(handle, directory=True)
    if _filesystem(handle) not in {"NTFS", "ReFS"}:
        raise SourceBoundaryError("Expected local NTFS or ReFS")
    return identity


@dataclass(frozen=True, slots=True)
class Workspace:
    root: Path
    directory: _Handle
    identity: SourceIdentity
    pin: RootPin | None


@contextmanager
def bind_workspace(root: Path, *, deadline: float, pin: bool = False) -> Generator[Workspace]:
    """Prove the local volume root, then open each canonical component relative to it."""
    drive = _DRIVE.fullmatch(root.anchor)
    if drive is None or len(root.parts) - 1 > _MAX_DEPTH:
        raise SourceBoundaryError("Expected a bounded canonical local drive path")
    api = _native()
    _check_deadline(deadline)
    _check_local_drive(api, drive[1].upper())
    with ExitStack() as owned:
        drive_root = owned.enter_context(_open_win32(api, root.anchor))
        volume = _root_identity(drive_root)
        guid_root = owned.enter_context(_open_win32(api, volume.volume_guid))
        absolute_native = "\\??\\" + volume.volume_guid[4:]
        directory = owned.enter_context(_open_native(api, absolute_native, None, _DIRECTORY_ACCESS))
        if _root_identity(guid_root) != volume or _root_identity(directory) != volume:
            raise SourceBoundaryError("Local volume-root handles disagree")

        parent = None
        name = absolute_native
        identity = volume
        for name in root.parts[1:]:
            _check_deadline(deadline)
            parent = directory
            directory = owned.enter_context(_open_native(api, name, parent, _DIRECTORY_ACCESS))
            identity = _identity(directory, directory=True, expected_volume=volume)

        root_pin = None
        if pin:
            _check_deadline(deadline)
            handle = _open_native(api, name, parent, _DIRECTORY_ACCESS, _SHARE_RW | _SHARE_DELETE)
            try:
                pin_identity = (
                    _root_identity(handle)
                    if parent is None
                    else _identity(handle, directory=True, expected_volume=volume)
                )
                if pin_identity != identity:
                    raise SourceBoundaryError("Workspace root pin identity disagrees")
                root_pin = RootPin(identity, handle)
            except BaseException:
                handle.close()
                raise
        yield Workspace(root, directory, identity, root_pin)


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise TimeoutError("Intent source scan deadline expired")


def _page_entries(page: ct.Array[ct.c_char]) -> Iterator[_DirectoryEntry]:
    offset = 0
    header = _DIRECTORY_ENTRY.size
    while len(page) - offset >= header:
        next_offset, attributes, name_bytes, file_id = _DIRECTORY_ENTRY.unpack_from(page, offset)
        if (
            not 0 < name_bytes <= 510
            or name_bytes % 2
            or offset + header + name_bytes > len(page)
            or (
                next_offset
                and (next_offset % 8 or not header + name_bytes <= next_offset <= len(page) - offset - header)
            )
        ):
            raise DirectoryRecordError("Malformed extended directory record")
        raw_name = ct.string_at(ct.addressof(page) + offset + header, name_bytes)
        name = raw_name.decode("utf-16-le", "surrogatepass")
        yield _DirectoryEntry(name, attributes, file_id)
        if not next_offset:
            return
        offset += next_offset
    raise DirectoryRecordError("Missing extended directory record")


def _entries(directory: _Handle, deadline: float) -> Iterator[_DirectoryEntry]:
    page = ct.create_string_buffer(_PAGE_BYTES)
    kind = _FILE_ID_EXTD_DIRECTORY_RESTART_INFO
    while True:
        _check_deadline(deadline)
        ct.memset(ct.addressof(page), 0, len(page))
        if not directory.api.file_info(directory.value, kind, page, len(page)):
            error = ct.get_last_error()
            if error == _ERROR_NO_MORE_FILES:
                return
            raise ct.WinError(error)
        yield from _page_entries(page)
        kind = _FILE_ID_EXTD_DIRECTORY_INFO


def _match_entry(identity: SourceIdentity, entry: _DirectoryEntry) -> None:
    if identity.file_id != entry.file_id:
        raise SourceBoundaryError("Directory entry and handle identity disagree")


def _single_link_size(handle: _Handle) -> int:
    standard = _FileStandardInfo()
    _info(handle, _FILE_STANDARD_INFO, standard)
    if standard.Directory or standard.DeletePending or standard.NumberOfLinks != 1 or standard.EndOfFile < 0:
        raise SourceBoundaryError("Expected a live single-link source file")
    return int(standard.EndOfFile)


def _read_file(handle: _Handle, max_bytes: int) -> bytes:
    buffer = ct.create_string_buffer(max_bytes)
    count = wt.DWORD()
    if not handle.api.read(handle.value, buffer, len(buffer), ct.byref(count), None):
        raise ct.WinError(ct.get_last_error())
    if count.value > max_bytes:
        raise SourceBoundaryError("Native read returned an invalid byte count")
    return ct.string_at(buffer, count.value)


def _read_child(
    parent: _Handle,
    components: tuple[str, ...],
    volume: SourceIdentity,
    max_bytes: int,
    deadline: float,
    entry: _DirectoryEntry | None = None,
) -> Source:
    with _open_native(parent.api, components[-1], parent, _DATA_ACCESS) as handle:
        identity = _identity(handle, directory=False, expected_volume=volume)
        if entry is not None:
            _match_entry(identity, entry)
        if _single_link_size(handle) > max_bytes:
            raise FileTooLarge("Source exceeds the byte budget")
        _check_deadline(deadline)
        raw = _read_file(handle, max_bytes + 1)
        if _single_link_size(handle) > max_bytes or len(raw) > max_bytes:
            raise FileTooLarge("Source exceeds the byte budget")
        if _identity(handle, directory=False, expected_volume=volume) != identity:
            raise SourceBoundaryError("Source identity changed during read")
        return Source(components, identity, raw)


def read_source(workspace: Workspace, components: tuple[str, ...], max_bytes: int, deadline: float) -> Source:
    """Reopen exactly the source spelling under the independently bound workspace."""
    if not components or len(components) > _MAX_DEPTH:
        raise SourceBoundaryError("Expected a bounded relative source path")
    parent = workspace.directory
    with ExitStack() as owned:
        for name in components[:-1]:
            _check_deadline(deadline)
            parent = owned.enter_context(_open_native(parent.api, name, parent, _DIRECTORY_ACCESS))
            _identity(parent, directory=True, expected_volume=workspace.identity)
        _check_deadline(deadline)
        return _read_child(parent, components, workspace.identity, max_bytes, deadline)


@dataclass(slots=True)
class _Frame:
    directory: _Handle
    components: tuple[str, ...]
    entries: Iterator[_DirectoryEntry]


def walk_sources(
    workspace: Workspace, max_bytes: int, deadline: float, failures: list[ScanFailure]
) -> Iterator[Source]:
    """Read healthy siblings while recording localized enumeration and entry errors."""
    seen = {workspace.identity}
    frames = [_Frame(workspace.directory, (), _entries(workspace.directory, deadline))]

    def record(parts: tuple[str, ...], phase: str, error: OSError) -> None:
        failures.append(
            ScanFailure(
                file_path=str(workspace.root.joinpath(*parts)),
                phase=phase,
                error_type=type(error).__name__,
            )
        )

    def pop() -> None:
        frame = frames.pop()
        if frame.components:
            frame.directory.close()

    try:
        while frames:
            _check_deadline(deadline)
            frame = frames[-1]
            try:
                entry = next(frame.entries)
            except StopIteration:
                pop()
                continue
            except TimeoutError:
                raise
            except OSError as error:
                record(frame.components, "enumerate", error)
                pop()
                continue

            name = entry.name
            if name in (".", ".."):
                continue
            is_dir = bool(entry.attributes & _FILE_ATTRIBUTE_DIRECTORY)
            if is_dir and (name in DEFAULT_EXCLUDE_DIRS or name.lower() in TEST_DIRECTORY_NAMES):
                continue
            if not is_dir and (not name.endswith(".py") or name == "conftest.py"):
                continue

            parts = (*frame.components, name)
            try:
                # Validate before interpreting the record as relative path components.
                _check_component(name)
            except SourceBoundaryError as error:
                record(frame.components, "enumerate", error)
                continue

            try:
                if entry.attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                    raise SourceBoundaryError("Source directory entry is a reparse point")
                if is_dir:
                    if len(parts) >= _MAX_DEPTH:
                        raise SourceBoundaryError("Source directory exceeds traversal depth")
                    parent = frame.directory
                    child = _open_native(parent.api, name, parent, _DIRECTORY_ACCESS)
                    try:
                        identity = _identity(child, directory=True, expected_volume=workspace.identity)
                        _match_entry(identity, entry)
                        if identity in seen:
                            raise SourceBoundaryError("Directory identity was seen already")
                        seen.add(identity)
                        frames.append(_Frame(child, parts, _entries(child, deadline)))
                    except BaseException:
                        child.close()
                        raise
                else:
                    yield _read_child(frame.directory, parts, workspace.identity, max_bytes, deadline, entry)
            except TimeoutError:
                raise
            except OSError as error:
                record(parts, "enumerate" if is_dir else "read", error)
    finally:
        while frames:
            pop()
