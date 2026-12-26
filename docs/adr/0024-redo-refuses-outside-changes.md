# ADR 0024 Redo refuses to replay over outside changes

Date 2026-12-25

Status Accepted

## Context

`redo_refactoring` wrote each redone change without comparing the tree with the state the undo left. An edit made after an undo was overwritten and could not be recovered, a deleted file could be recreated, and a missing folder could stop a multi-entry redo part way. ADR 0020 added these checks to undo and rollback only.

## Decision

Redoing entries is safe exactly when undoing their inverse is, so `redo_refactoring` runs the ADR 0020 check on the inverse changes of all `count` entries before it writes anything. It refuses where replaying would destroy or half-apply an outside change.

It does not refuse every outside change. A file that redo only moves, edited after the undo, is moved with the edit intact, as with undo.

## Migration

Newly rejected with `ToolInputError` (`[INVALID_INPUT]`), nothing written:

- A file redo would rewrite no longer holds what the undo left, or no longer exists.
- A path redo would move is missing.
- A path redo would create or move onto is taken, or its folder is gone.

Restore the named paths to the state the undo left and call `redo_refactoring` again, or keep the current files and do not redo.
