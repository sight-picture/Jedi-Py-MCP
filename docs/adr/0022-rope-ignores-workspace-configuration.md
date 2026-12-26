# ADR 0022 Rope takes no settings or saved data from the workspace

Date 2026-12-25

Status Accepted

## Context

Rope treats a project root as trusted. It loaded settings from `.ropeproject/config.py` and `[tool.rope]` in `pyproject.toml`, and saved data, including undo history, from `.ropeproject/`. Loading that content can execute code, and the server opens workspaces it has no reason to trust. Saved history also recorded paths without their project root, so a multi-project rename replayed after a restart could not find the other roots.

## Decision

- Every rope project the server opens is a `WorkspaceProject`: the workspace, the `split_module` planning copy and each `multi_project_rename` root.
- It has no rope folder and does not read `[tool.rope]` from the project. Settings come from rope's defaults, the user-level `pytool.toml` and the server's own values.
- Undo and redo history is kept in memory only.

This decision covers rope's settings and saved data. It does not make opening an untrusted workspace safe in general.

## Migration

- Undo history lasts as long as the workspace stays loaded. A server restart, `restart_server`, or eviction of the workspace loses it. Eviction happens when more than `MAX_WORKSPACES` (default 3) workspaces are used, so history can be lost within one client session. Finish undo and redo before then.
- Project rope settings are ignored. Move any that are still wanted to the user-level `pytool.toml`.
- The server no longer creates or reads `.ropeproject/`. Existing folders can be deleted.
