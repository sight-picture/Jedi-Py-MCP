"""The rope project every backend operation uses, and what rope may do to the tree.

Settings and saved data: ADR 0022. Moves and renames: ADR 0023.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from rope.base import fscommands, taskhandle  # type: ignore[import-untyped]
from rope.base.change import (  # type: ignore[import-untyped]
    ChangeContents,
    ChangeSet,
    CreateResource,
    MoveResource,
)
from rope.base.prefs import get_config  # type: ignore[import-untyped]
from rope.base.project import Project  # type: ignore[import-untyped]
from rope.contrib.fixmodnames import FixModuleNames  # type: ignore[import-untyped]
from rope.refactor.rename import Rename  # type: ignore[import-untyped]

from python_refactor_mcp.errors import ToolInputError
from python_refactor_mcp.util.diff import write_bytes_atomic

# rope documents ``None`` as "use no rope folder" but annotates the parameters as non-optional.
_NO_ROPE_FOLDER = cast(Any, None)


def basic_changes(changes: Any) -> list[Any]:
    """Flatten nested rope ``ChangeSet``s into leaf changes, as rope's ``ChangeStack.merged`` does."""
    if isinstance(changes, ChangeSet):
        return [leaf for child in changes.changes for leaf in basic_changes(child)]
    return [changes]


def is_within(path: str, root: str) -> bool:
    """Whether *path* is *root* itself or lies beneath it."""
    return path == root or path.startswith(root + os.sep)


def relocated(path: str, source: str, target: str) -> str:
    """Return where *path* lands when the resource at *source* moves to *target*."""
    if not is_within(path, source):
        return path
    return target + path[len(source):]


def decoded(data: bytes) -> str:
    """Return file *data* as rope reads it: decoded, with universal newlines."""
    return str(fscommands.file_data_to_unicode(data)[0])


def _before(path: str, done: Sequence[Any]) -> tuple[str, bool | None]:
    """Trace *path*, as it stands after the *done* creations and moves, back to the tree on disk.

    Returns the path to look at on disk and ``None``, or, when *done* alone decides it,
    whether something is at *path*.
    """
    for leaf in reversed(done):
        key = os.path.normcase(path)
        source = os.path.normpath(leaf.resource.real_path)
        if isinstance(leaf, MoveResource):
            target = os.path.normpath(leaf.new_resource.real_path)
            if is_within(key, os.path.normcase(target)):
                path = source + path[len(target):]
            elif is_within(key, os.path.normcase(source)):
                return path, False
        elif is_within(key, os.path.normcase(source)):
            return path, key == os.path.normcase(source)
    return path, None


def _occupied(path: str, done: Sequence[Any]) -> bool:
    """Whether a file, folder or link (dangling too) is at *path* once *done* has run."""
    on_disk, decided = _before(path, done)
    return os.path.lexists(on_disk) if decided is None else decided


def _renames_case_only(source: str, target: str, done: Sequence[Any]) -> bool:
    """Whether *target* is the entry at *source* under another letter case.

    Both tests are needed: ``samefile`` alone accepts a hard or symbolic link to the
    source, and equal case-folded names are two entries on a case-sensitive filesystem.
    """
    if source.casefold() != target.casefold():
        return False
    first, _ = _before(source, done)
    second, _ = _before(target, done)
    return os.path.exists(first) and os.path.exists(second) and os.path.samefile(first, second)


def _taken(resource: Any) -> ToolInputError:
    return ToolInputError(
        f"rope will not move or create over an existing file, folder or module: the destination is already "
        f"taken: {resource.path}; nothing was changed. Choose a free name, or move what is there first."
    )


def require_free_destinations(*changes: Any) -> None:
    """Refuse, before anything is written, a creation or move onto something that exists.

    *changes* are checked as one sequence, so a path vacated by an earlier move is free.
    A destination is also taken when its import name is: module ``x.py`` beside package
    ``x``. Disk is read directly, so rope-ignored resources are covered.
    """
    done: list[Any] = []
    for leaf in (leaf for change in changes for leaf in basic_changes(change)):
        if isinstance(leaf, CreateResource):
            if _occupied(os.path.normpath(leaf.resource.real_path), done):
                raise _taken(leaf.resource)
        elif isinstance(leaf, MoveResource):
            source = os.path.normpath(leaf.resource.real_path)
            target = os.path.normpath(leaf.new_resource.real_path)
            stem, extension = os.path.splitext(target)
            holder = None
            if leaf.resource.is_folder():
                holder = target + ".py"
            elif extension == ".py":
                holder = os.path.join(stem, "__init__.py")
            # A case-only rename occupies its own destination, but never the holder of its
            # new import name, which is always another entry.
            if (
                target.startswith(source + os.sep)  # into itself
                or (not _renames_case_only(source, target, done) and _occupied(target, done))
                or (holder is not None and _occupied(holder, done))
            ):
                raise _taken(leaf.new_resource)
        else:
            continue
        done.append(leaf)


class RecordedBytes:
    """The bytes files held before change sets ran, to put line endings back after undoing them.

    rope normalizes mixed newlines when it rewrites a file.
    """

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self._originals: dict[str, bytes] = {}
        self._moves: list[Any] = []

    def do(self, project: Any, changes: Any) -> None:
        """Run *changes* on *project*, first recording the files whose contents they rewrite."""
        pending: list[Any] = []
        for leaf in basic_changes(changes):
            if isinstance(leaf, MoveResource):
                pending.append(leaf)
            elif isinstance(leaf, ChangeContents):
                # Moves earlier in this set have not run yet; those of earlier sets have.
                now, _ = _before(os.path.normpath(leaf.resource.real_path), pending)
                origin, _ = _before(now, self._moves)
                if origin not in self._originals and os.path.isfile(now):
                    self._originals[origin] = Path(now).read_bytes()
        project.do(changes)
        self._moves.extend(pending)

    def restore(self) -> None:
        """Put back the recorded bytes of each file that differs from them in newlines alone."""
        for path, original in self._originals.items():
            file = Path(path)
            if not file.is_file():
                continue
            current = file.read_bytes()
            if current != original and decoded(current) == decoded(original):
                write_bytes_atomic(path, original)


def rewind(project: Any, mark: int, originals: RecordedBytes) -> None:
    """Undo and forget every history entry above *mark*, then restore recorded bytes."""
    history = project.history
    while len(history.undo_list) > mark:
        history.undo(drop=True)
    originals.restore()


class WorkspaceRename(Rename):  # type: ignore[misc]
    """A rope rename whose module move names its exact destination.

    rope's own reads an existing folder of the new name as "move inside it", which nests
    a package and hides the collision from :func:`require_free_destinations`.
    """

    def _rename_module(self, resource: Any, new_name: str, changes: Any) -> None:
        if not resource.is_folder():
            new_name += ".py"
        parent = resource.parent.path
        destination = f"{parent}/{new_name}" if parent else new_name
        changes.add_change(MoveResource(resource, destination, exact=True))


class WorkspaceFixModuleNames(FixModuleNames):  # type: ignore[misc]
    """rope's module-name fixer, built on :class:`WorkspaceRename`.

    rope's loop constructs its own ``Rename`` and, when a rename fails, undoes one history
    entry more than it made, reverting an earlier refactoring.
    """

    def get_changes(self, fixer: Any = str.lower, task_handle: Any = taskhandle.DEFAULT_TASK_HANDLE) -> Any:
        """Rename one module at a time on disk, revert every rename and return them as one set."""
        project = self.project
        mark = len(project.history.undo_list)
        limit = int(project.prefs.get("max_history_items"))
        # rope trims history, which would leave renames that can no longer be reverted.
        project.prefs.set("max_history_items", sys.maxsize)
        originals = RecordedBytes()
        merged = ChangeSet("Fixing module names")
        try:
            while (resource := next(iter(self._tobe_fixed(fixer)), None)) is not None:
                renamer = WorkspaceRename(project, resource)
                changes = renamer.get_changes(fixer(self._name(resource)), task_handle=task_handle)
                originals.do(project, changes)
                for leaf in basic_changes(changes):
                    merged.add_change(leaf)
        finally:
            try:
                rewind(project, mark, originals)
            finally:
                project.prefs.set("max_history_items", limit)
        return merged


class WorkspaceProject(Project):  # type: ignore[misc]
    """A rope project that takes no settings or saved data from its root.

    It runs no version-control program, and :meth:`do` refuses a change set that would
    overwrite something.

    Without a rope folder, rope reads and writes no ``.ropeproject`` content, so undo
    history lives only as long as this object. Settings come from rope's defaults, the
    user-level ``pytool.toml`` and *prefs*.
    """

    def __init__(self, root: str, **prefs: Any) -> None:
        """Open a rope project on *root*; *prefs* override user-level settings."""
        # Without explicit commands rope picks a version-control front end from the root's listing.
        super().__init__(root, fscommands=fscommands.FileSystemCommands(), ropefolder=_NO_ROPE_FOLDER, **prefs)

    def do(self, changes: Any, task_handle: Any = taskhandle.DEFAULT_TASK_HANDLE) -> None:
        """Apply *changes* after checking that every destination is free."""
        require_free_destinations(changes)
        super().do(changes, task_handle=task_handle)

    def _init_prefs(self, prefs: dict[str, Any]) -> None:
        """Replace rope's loader, which also reads ``[tool.rope]`` from the root's ``pyproject.toml``."""
        config = get_config(self.root, _NO_ROPE_FOLDER)
        # Keep only the user-level source; the other two read files under the root.
        config.sources = [source for source in config.sources if source.name == "pytool.toml"]
        self.prefs = config.parse()
        self.prefs.add_callback("ignored_resources", self.ignored.set_patterns)
        self.ignored.set_patterns(self.prefs.ignored_resources)
        for key, value in prefs.items():
            self.prefs.set(key, value)
        self._init_other_parts()
