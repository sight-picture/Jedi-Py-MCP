# ADR 0021 Converters transform only the resolved top-level definition

Date 2026-12-25

Status Accepted

## Context

`convert_to_dataclass`, `convert_to_pydantic`, `convert_to_typeddict` and `extract_superclass` validated a top-level definition, then found it again during the rewrite by name and a nesting counter. The counter ignored some node kinds, so same-named definitions in functions, classes or blocks were rewritten too. `extract_superclass` also accepted a class that existed only in a function or block, and skipped its base-name collision checks for it.

## Decision

- Each converter transforms the exact syntax node its preflight resolved, not every name match.
- A target is a direct statement of the module. `extract_superclass` resolves it with the same preflight as the other converters.

## Migration

`extract_superclass` rejects (`INVALID_INPUT`) a class that is not a direct module statement, including one under a module-level `if` or `try`. Move the class to module level first. Its missing-class and duplicate-class messages now match the other converters.
