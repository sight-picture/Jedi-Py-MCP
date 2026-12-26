# ADR 0020 Change stack as a span of rope history

Date 2026-12-25

Status Accepted

## Context

The change stack was rope's `ChangeStack`, which counts its pushes and pops that many history entries. Commit popped them and applied a merged copy, rollback popped them and then wrote back saved file contents, and `undo_refactoring` knew nothing of the stack. Writes made after a stacked change were silently reverted by commit or overwritten by rollback; undo followed by rollback reverted earlier committed work; a `refactor_transaction` inside a stack was lost on commit; and past rope's 32-entry history limit, commit and rollback failed part way.

## Decision

- A stack is the rope history entries above the length recorded at `begin_change_stack`. The history limit is lifted while it is open (and while a `refactor_transaction` runs).
- `commit_change_stack` writes no file. It folds those entries into one.
- `rollback_change_stack` undoes those entries and clears the redo history. `refactor_transaction` aborts the same way.
- `undo_refactoring` cannot undo past the start of an open stack.
- Before writing, undo and rollback verify that undoing destroys nothing: every file still holds what the entries left there, between two entries too; every moved or created path still exists; every moved-from path is free and its folder still exists; every folder the entries created holds only what they put in it (rope-ignored files and `__pycache__` excepted). Otherwise the call is refused and nothing is written.

## Migration

Newly rejected with `ToolInputError` (`[INVALID_INPUT]`), nothing written:

- `undo_refactoring` past the start of an open change stack. Commit or roll back the stack first.
- `undo_refactoring` or `rollback_change_stack` when a recorded file changed outside the recorded operations. This includes a `format_code` or lint-fix apply on the same file (they write directly and are not recorded), `change_signature`, `split_module`, an editor save, and an ordinary apply made outside a stack. Restore the file, or for a stack call `commit_change_stack` to keep the current files.
- The same two calls when a folder they would remove holds a file or folder the history did not put there, a path a file was moved from is occupied again, a moved or created path is missing, or the folder a file would move back into is gone. Move the newcomer away, or restore the missing path, first.

Also changed: `rollback_change_stack` clears the redo history.

## Limits

- Changes rope does not record (they touch only rope-ignored files) are not rolled back.
- A tool that writes directly to a file the stack never touched is not reverted by rollback.
- `redo_refactoring` makes the matching checks under ADR 0024.
- A server restart or workspace retirement drops an open stack and leaves its changes on disk.
