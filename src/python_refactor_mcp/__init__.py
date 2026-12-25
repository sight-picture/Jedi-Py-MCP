"""python_refactor_mcp package."""

import os
import sys

__version__ = "0.5.0"


def _drop_working_directory_imports() -> None:
    """Remove the working directory from ``sys.path`` when the server is being launched.

    An MCP host starts the server with the workspace as working directory, so a workspace
    file named like a dependency would otherwise be imported and run. This runs before any
    import of a module that is not already loaded. Other importers keep their path.
    """
    # ``-m`` while runpy imports this package; the script's own path for the console script.
    launcher = sys.argv[0] if sys.argv else ""
    if launcher != "-m" and os.path.splitext(os.path.basename(launcher))[0].lower() != "python-refactor-mcp":
        return
    working_directory = os.path.normcase(os.getcwd())
    sys.path[:] = [entry for entry in sys.path if os.path.normcase(os.path.abspath(entry)) != working_directory]


_drop_working_directory_imports()
