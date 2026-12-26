# ADR 0023 Rope moves never overwrite, and rope runs no version-control program

Date 2026-12-25

Status Accepted

## Context

Rope moves files with a plain file-system move and does not check the destination. A rename or move could replace an existing module, or nest a package inside an existing folder, and report success. Preview showed the change without saying so.

Rope also picks a version-control front end from the project root's contents and runs that program to move and remove files. The server does not check the result, so a failed command was reported as success, and a tool that only refactors code changed the repository's index.

## Decision

- Rope moves, creates and removes files itself in every project the server opens. It runs no version-control program.
- Before anything is written, the whole change set is checked in order. A creation or move is refused with `ToolInputError` when the destination is a file, folder or link, when it lies inside the source, or when its import name is taken (module `x.py` beside package `x`, or the reverse). A path vacated earlier in the same change set is free, and a rename that changes only letter case is allowed.
- Preview, apply, redo, `refactor_transaction`, `multi_project_rename`, change stacks and `fix_module_names` use the same check.
- A module rename always targets the exact new name.

## Migration

- Moves, new files and removals are no longer staged. In a Git checkout they appear as a deleted path and an untracked path until you run `git add -A`. The same applies to Mercurial, Subversion and Darcs checkouts, with their own commands.
- Calls that replaced or nested into an existing path now fail. Choose a free name, or move or delete what is there first, then repeat the call.
- `module_to_package` with an existing folder of that name now fails with `ToolInputError` instead of a backend error, in preview too.
