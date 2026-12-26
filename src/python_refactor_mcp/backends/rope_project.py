"""The rope project every backend operation uses (ADR 0022)."""

from __future__ import annotations

from typing import Any, cast

from rope.base.prefs import get_config  # type: ignore[import-untyped]
from rope.base.project import Project  # type: ignore[import-untyped]

# rope documents ``None`` as "use no rope folder" but annotates the parameters as non-optional.
_NO_ROPE_FOLDER = cast(Any, None)


class WorkspaceProject(Project):  # type: ignore[misc]
    """A rope project that takes no settings or saved data from its root.

    Without a rope folder, rope reads and writes no ``.ropeproject`` content, so undo
    history lives only as long as this object. Settings come from rope's defaults, the
    user-level ``pytool.toml`` and *prefs*.
    """

    def __init__(self, root: str, **prefs: Any) -> None:
        """Open a rope project on *root*; *prefs* override user-level settings."""
        super().__init__(root, ropefolder=_NO_ROPE_FOLDER, **prefs)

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
