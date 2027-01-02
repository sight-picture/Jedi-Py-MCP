# ADR 0004 Signature operation validation

Date 2026-11-17

Status Accepted; later addenda below supersede earlier exclusions explicitly.

## Context

Rope can emit invalid signatures, lose annotations or bindings, or rewrite same-named definitions. Validation must account for the complete requested operation sequence before producing edits.

## Decision and migration

### Ordered default validation

Simulate Rope's changers, in order, on copied definition information. Validate every `inline_default` against the signature left by preceding operations; otherwise a later inline can produce a required parameter after a defaulted one.

Invalid operations raise `ToolInputError` naming the parameter before edits are produced. Callers must inline earlier defaults first, or choose an order leaving no defaulted parameter before the target.

### Rename bindings (rope-signature-rename-bindings)

The former remove-plus-add implementation lost call arguments/defaults and left the body using the old name.

- Rename in place, preserving position, default and call arguments; an explicit `default` replaces the default.
- Rename body bindings through `src/python_refactor_mcp/util/param_rename.py`: AST `Name` spans propose edits; compiled original/result code objects are compared instruction by instruction, allowing only the requested parameter-variable renames.
- Refuse anything the proof cannot establish with `ToolInputError`; never partially rename.
- Refuse every `change_signature` operation on `async def`: Rope may produce no edit or drop the parameter.
- Restore parameter annotations in the tool-layer post-pass; Rope drops them while retaining return annotations.

**Migration:** reject out-of-range indexes, non-NFKC/invalid/duplicate names, explicit rename defaults before required parameters, rename cycles and unprovable bodies. Nonlocal bindings, rebinding through import/def/except/match, dynamic frame access, an already-used new name and keyword-only functions are examples; rename manually or in separate valid steps.

Known fail-closed over-refusals include parameter names matching module imports, comprehensions reusing the name, f-string `=`/t-string text, class-body annotations with postponed annotations, and private-name mangling.

The compiled proof establishes variable binding, not every name-based observer:

| Case | Limit |
|---|---|
| Dynamic access | Refuse names/attributes `locals`, `vars`, `eval`, `exec`, `dir`, `_getframe`, `currentframe`, `getargvalues`, `stack`, and `f_locals` |
| Undetected observers/callers | Aliases such as `ev = eval`; `functools.partial(f, b=2)`; `**{'b': ...}`; `f.__code__.co_varnames`; `inspect.signature`; `__annotations__` |
| Other definitions | Resolved same-name definitions are guarded below; unrelated-class methods Rope leaves alone remain accepted |
| Overrides | Rope does not rename subclass overrides; keyword calls through the base can break. Remaining work is tracked by `rope-signature-override-and-kwonly-gaps` |

### Add/reorder defaults (signature-add-reorder-default-order-validation)

Previously `add`/`reorder` could emit invalid default order; duplicate/short indexes could duplicate/drop parameters, and out-of-range indexes raised generic Rope errors. Rope also misreads defaults before `*args`, potentially emitting `*args=1`.

- Refuse every operation on an AST target with `*args`: `ToolInputError`, parameter `line`. No check on Rope's corrupted parameter model makes that header safe.
- Take positional parameters/defaults from the definition AST, not `DefinitionInfo`.
- Require the **final** simulated signature to put required parameters before defaults. Intermediate `add` then correcting `reorder` or `remove` remains valid because Rope emits only the final state.
- Name the last responsible `operations[i].default` or `operations[i].new_order` in the error.
- Require `reorder.new_order` to be a permutation of positional indexes; `self` counts.
- Keep per-step `_check_rename_default` and shared add-name validation.

**Migration:** rewrite `*args` signatures manually; give added parameters defaults or move them before defaults. Supply every positional index exactly once; keyword-only/positional-only targets follow the later refusal below.

### Diagnose existing Rope failures (rope-signature-generic-ropeerror)

Three already-failing inputs previously returned generic `ROPE_BACKEND` errors without writes. Diagnose positively **after** failure; pre-scans would reject unrelated files/calls that Rope can handle.

| Failure | Diagnosis and error |
|---|---|
| Non-function target | The `ChangeSignature` constructor's `RefactoringError` becomes `ToolInputError`: target must be a def function (lambda, variable, module or class without `__init__` is invalid) |
| `MismatchedTokenError` in constructor/get_changes | Tokenize workspace Python files for non-NFKC identifiers; report up to five `path:line` sites. No sites: propagate the original error |
| `AssertionError` from get_changes | Find `ast.Call` with a `**` keyword and the target callee name (class name for `__init__`); report sites. No sites: propagate the original error |

Name-based `**` attribution can blame unrelated same-named calls or a different assertion; `python -O` strips Rope's assert, so this diagnostic path is not reached. A non-NFKC identifier elsewhere can similarly misattribute a different token mismatch; diagnosis runs only after failure and no write.

**Migration:** these inputs were already invalid; match `INVALID_INPUT` rather than retrying `ROPE_BACKEND`. Target a def function, expand call-site `**` arguments, or use NFKC names. The later shared-dispatch addendum extends non-NFKC diagnosis to other Rope tools.

### Same-name definitions (rope-same-name-defs-header-rewrite)

Rope may rewrite every resolved definition's header (redefinitions, conditional defs, overload stubs, property setters) while renaming only the target body. Other operations could alter their parameters/defaults, drop annotations or leave removed bindings in bodies.

- For **every** operation, after Rope computes changes and before apply, compare `ast.dump` of parameters for each other same-named definition in the definition module.
- A difference raises `ToolInputError`, parameter `line`, naming that definition. The guard lives in `RopeBackend.change_signature`, moved out of the rename body pass.
- Diagnose actual output; do not pre-reject by name. Identically re-emitted headers and unrelated-class methods left untouched remain valid.
- Annotation loss counts as a difference even when names/order match.
- Unparseable output for the definition module is refused with the same error class.
- Other-module same-name definitions and subclass overrides remain outside this guard.

**Migration:** when Rope would rewrite another same-named definition, `add`, `remove`, `reorder`, `normalize` and `inline_default` now refuse too. Rename/remove duplicates first or change signatures manually.

### Keyword-only / positional-only targets (rope-signature-override-and-kwonly-gaps, part 1)

Rope cannot represent `*` or `/` separators: it can lose keyword-only parameters, emit invalid text or silently make positional-only parameters keyword-callable.

- Refuse every `change_signature` operation on keyword-only or positional-only targets: `ToolInputError`, parameter `line`, based on the AST before `DefinitionInfo.read` and simulation.
- Check after `*args`, preserving its error message.
- `argument_normalizer` and `argument_default_inliner` inherit the refusal; `_positional_parameters` no longer reads positional-only parameters.
- This supersedes earlier separator exclusions; subclass hierarchy work remains open.

**Migration:** change these signatures manually, or temporarily convert parameters to ordinary positional ones, apply the tool and restore separators. Introduce/inline parameter behavior follows the later addenda.

### Shared NFKC validation (identifier-validators-unify)

Local identifier checks for `split_module` symbols, `extract_class` names, `convert_to_typeddict`'s `typed_dict_name` and return-dictionary keys bypassed shared validation. Each now calls `validate_identifier`; non-string return keys retain their prior error.

The shared tool-boundary validator also rejects non-NFKC values for `base_class_name`, `class_name`, `collaborator_attribute`, `destination_attr`, `new_name`, `new_class_name`, `function_name`, `method_name`, `variable_name`, `parameter_name`, `factory_name`, `classname`, `protocol_name`, `symbol_name`, list entries in `class_names`/`members` (including transaction steps), and each `package_name` segment for `create_type_stubs`.

All Rope tools use one dispatch path diagnosing non-NFKC sites after parse failure, including failed transaction steps and every multi-project-rename project. This supersedes the earlier exclusion of other Rope tools.

**Migration:** use `unicodedata.normalize("NFKC", name)`. Invalid names at the formerly local sites now raise shared `ToolInputError`/`INVALID_INPUT` with the parameter name rather than tool-specific backend errors; the Rope-wide diagnosis changes errors only for already-failing inputs.

### Preserve introduce/inline headers (introduce-inline-parameter-signature-loss)

Rope's header model omitted annotations, separators and type parameters. Introduce/inline parameter, including indirect inline-variable/method/transaction paths, could lose headers or emit invalid text; passing `name=default` as Rope's parameter name also made explicit defaults invalid.

- `introduce_parameter` inserts `name=value` last but before `**kwargs`, preserving all other header text. After `*args`/`*`, the new parameter is keyword-only, so positional binding stays intact.
- Require an identifier `parameter_name` and single-expression `default_value`; otherwise `ToolInputError`.
- Rope still selects body occurrences; replacement begins after the header colon.
- Parameter inlining restores every original def header over Rope's output. Calls inside headers remain unchanged; the retained default preserves their behavior.
- Refuse a target position Rope resolves to another same-named definition.
- Refuse any result that does not compile, for introduce and every inline entry point.

**Migration:** invalid names/defaults, uncompilable results and confused same-name inlines now refuse. Explicit defaults are honored; inline no longer rewrites definition headers.

**Limit:** newly parseable targets retain Rope's body analysis. It does not prove the replaced expression/default has the same meaning at definition time; a default naming a parameter can still cause import-time `NameError`.

### Parameter-inline refusal (introduce-inline-parameter-kwonly)

Inlining a parameter with `*args`, keyword-only or positional-only parameters could produce invalid headers, lose `/` or return a generic Rope error.

`inline_parameter` and inline-variable/method/transaction paths reaching a parameter refuse these targets with `ToolInputError` naming the calling tool. `introduce_parameter` supports them under the preceding header-preservation decision; this supersedes the earlier introduce/inline exclusion.

**Migration:** add the argument at call sites manually for parameter inlining involving `*args`, `*` or `/`.
