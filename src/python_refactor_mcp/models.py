"""Shared Pydantic models for MCP tool inputs and outputs."""

from __future__ import annotations

from typing import Annotated, Literal, NamedTuple, Self
from weakref import ReferenceType

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

# Tool-input value models reject unknown keys, so a misspelled nested key fails
# validation naming the key instead of being silently dropped. Build these models
# from backend payloads (LSP dicts) field by field, never by validating a raw dict.
_FORBID_EXTRA = ConfigDict(extra="forbid")


class Position(BaseModel):
    """0-based line and character offset."""

    model_config = _FORBID_EXTRA

    line: int = Field(ge=0)
    character: int = Field(ge=0)


class SymbolAnchor(Position):
    """File-backed 0-based position used to seed symbol graph analysis."""

    file_path: str


class Range(BaseModel):
    """Text range in a file using 0-based positions."""

    model_config = _FORBID_EXTRA

    start: Position
    end: Position


class Location(BaseModel):
    """A file location for symbols and references."""

    file_path: str
    range: Range
    context: str | None = None


class TextEdit(BaseModel):
    """A textual replacement for a file range."""

    model_config = _FORBID_EXTRA

    file_path: str
    range: Range
    new_text: str


class FileOperation(BaseModel):
    """A filesystem change a refactoring makes beside its text edits.

    Operations run in list order after the text edits, whose paths name files as
    they exist before any operation. ``new_path`` is set only for ``move``.
    """

    kind: Literal["create_file", "create_folder", "move", "remove"]
    path: str
    new_path: str | None = None


class SymbolInfo(BaseModel):
    """Metadata for a discovered symbol."""

    name: str
    kind: str
    file_path: str
    range: Range
    container: str | None = None


class BackendFailure(BaseModel):
    """Payload-safe signal that one optional backend operation failed."""

    backend: str
    operation: str
    error_type: str


class SymbolSearchResult(BaseModel):
    """Merged symbol results plus explicit partial-backend failures."""

    items: list[SymbolInfo]
    total_count: int
    truncated: bool = False
    backend_failures: list[BackendFailure] = Field(default_factory=list)


class SymbolOutlineItem(BaseModel):
    """Hierarchical symbol outline item for a document or workspace."""

    name: str
    kind: str
    file_path: str
    range: Range
    selection_range: Range
    detail: str | None = None
    container: str | None = None
    children: list[SymbolOutlineItem] = Field(default_factory=list)


class Diagnostic(BaseModel):
    """A diagnostic issue reported by analysis backends."""

    file_path: str
    range: Range
    severity: str
    message: str
    code: str | None = None
    tags: list[int] = Field(default_factory=list)


class ReferenceResult(BaseModel):
    """Reference search result for a symbol."""

    symbol: str
    definition: Location | None = None
    references: list[Location]
    total_count: int
    source: str
    truncated: bool = False
    backend_failures: list[BackendFailure] = Field(default_factory=list)


class TypeUserSite(BaseModel):
    """One reference site classified by how it uses a type.

    ``kind`` is one of ``annotation`` (type-hint position incl. subscripts like
    ``list[Foo]``), ``instantiation`` (the type appears as the head of a call,
    e.g. ``Foo(...)``), ``subclass`` (the type appears in a ``ClassDef.bases``
    list), or ``other`` (everything else — e.g. ``isinstance(x, Foo)``,
    ``Foo.classmethod``, attribute access).
    """

    location: Location
    kind: str
    context: str | None = None


class TypeUsersResult(BaseModel):
    """Aggregated type-user search result for a class or Protocol."""

    symbol: str
    sites: list[TypeUserSite]
    by_kind: dict[str, int]
    total_count: int
    source: str
    truncated: bool = False


class TypeInfo(BaseModel):
    """Type information returned for an expression or symbol."""

    expression: str
    type_string: str
    documentation: str | None = None
    source: str


class CompletionItem(BaseModel):
    """One code completion candidate at a source position."""

    label: str
    kind: str
    detail: str | None = None
    insert_text: str | None = None
    documentation: str | None = None


class ParameterInfo(BaseModel):
    """One function signature parameter."""

    label: str
    documentation: str | None = None


class SignatureInfo(BaseModel):
    """Signature help for a call site."""

    label: str
    parameters: list[ParameterInfo]
    active_parameter: int | None = None
    active_signature: int | None = None
    documentation: str | None = None


class DocumentHighlight(BaseModel):
    """In-document symbol usage with access kind metadata."""

    range: Range
    kind: str


class PrepareRenameResult(BaseModel):
    """Rename preflight payload describing editable range and placeholder."""

    range: Range
    placeholder: str


class InlayHint(BaseModel):
    """One inlay hint item returned from language server analysis."""

    position: Position
    label: str
    kind: str | None = None
    padding_left: bool = False
    padding_right: bool = False


class SemanticToken(BaseModel):
    """One decoded semantic token entry for a document."""

    range: Range
    token_type: str
    modifiers: list[str] = Field(default_factory=list)


class FoldingRange(BaseModel):
    """Foldable region metadata for a source file."""

    start_line: int
    end_line: int
    kind: str | None = None


class HierarchySnapshot(NamedTuple):
    """Session and document identities when Pyright received a hierarchy prepare."""

    session: ReferenceType[object]
    documents: frozenset[tuple[str, int, bool]]


class _HierarchyItem(BaseModel):
    _snapshot: HierarchySnapshot | None = PrivateAttr(default=None)

    name: str
    kind: str
    file_path: str
    range: Range
    detail: str | None = None

    @property
    def hierarchy_snapshot(self) -> HierarchySnapshot | None:
        return self._snapshot

    def with_snapshot(self, snapshot: HierarchySnapshot | None) -> Self:
        self._snapshot = snapshot
        return self


class CallHierarchyItem(_HierarchyItem):
    """One node in a call hierarchy graph."""


class CallHierarchyResult(BaseModel):
    """Call hierarchy data for callers and callees."""

    item: CallHierarchyItem
    callers: list[CallHierarchyItem]
    callees: list[CallHierarchyItem]
    truncated: bool = False


class TypeHierarchyItem(_HierarchyItem):
    """One node in a type hierarchy graph."""


class TypeHierarchyResult(BaseModel):
    """Type hierarchy data for supertypes/subtypes traversal."""

    item: TypeHierarchyItem
    supertypes: list[TypeHierarchyItem]
    subtypes: list[TypeHierarchyItem]
    truncated: bool = False


class SelectionRangeResult(BaseModel):
    """Nested selection ranges from inner-most to outer-most scope."""

    position: Position
    ranges: list[Range]


class DocumentationEntry(BaseModel):
    """Documentation entry returned from Jedi help lookup."""

    name: str
    module_path: str | None = None
    kind: str | None = None
    full_doc: str | None = None
    signatures: list[str] = Field(default_factory=list)


class DocumentationResult(BaseModel):
    """Documentation lookup result for one source position."""

    file_path: str
    line: int
    character: int
    entries: list[DocumentationEntry]


class RefactorResult(BaseModel):
    """Refactoring edit payload and optional diagnostics.

    ``files_affected`` lists the files as they exist after the refactoring, so a
    moved module appears at its destination path. On an applied result,
    ``diagnostics_after`` is ``None`` when post-apply diagnostics were
    unavailable, which is distinct from ``[]`` (no diagnostics).
    """

    edits: list[TextEdit]
    files_affected: list[str]
    description: str
    file_operations: list[FileOperation] = Field(default_factory=list)
    applied: bool = False
    diagnostics_after: list[Diagnostic] | None = None
    diffs: list[DiffPreview] | None = None


class CodeActionResult(RefactorResult):
    """``apply_code_action`` payload: a refactor result plus the offered action titles.

    ``available_actions`` lists the titles of the code actions Pyright offers at the
    requested position. When ``action_title`` is omitted the tool returns only this
    list (empty ``edits``, ``applied=False``) and never previews or applies an action.
    """

    available_actions: list[str] = Field(default_factory=list)


class TransactionStepArgs(BaseModel):
    """Arguments shared by every ``refactor_transaction`` step: the target file."""

    model_config = _FORBID_EXTRA

    file_path: str = Field(description="Absolute path to the Python file the step edits.")


class PositionStepArgs(TransactionStepArgs):
    """Arguments of a step anchored at one 0-based position."""

    line: int = Field(ge=0, description="0-based line number.")
    character: int = Field(ge=0, description="0-based character offset within the line.")


class RenameStepArgs(PositionStepArgs):
    """Arguments of a ``rename_symbol`` transaction step."""

    new_name: str = Field(description="New name for the symbol.")


class SpanStepArgs(TransactionStepArgs):
    """Arguments of a step over a 0-based source span."""

    start_line: int = Field(ge=0, description="0-based start line of the span.")
    start_character: int = Field(ge=0, description="0-based start character of the span.")
    end_line: int = Field(ge=0, description="0-based end line of the span.")
    end_character: int = Field(ge=0, description="0-based end character of the span.")


class ExtractMethodStepArgs(SpanStepArgs):
    """Arguments of an ``extract_method`` transaction step."""

    method_name: str = Field(description="Name for the newly extracted method.")
    similar: bool = Field(default=False, description="Also replace similar code fragments.")


class ExtractVariableStepArgs(SpanStepArgs):
    """Arguments of an ``extract_variable`` transaction step."""

    variable_name: str = Field(description="Name for the extracted variable.")


class RenameStep(BaseModel):
    """A ``rename_symbol`` step of ``refactor_transaction``."""

    model_config = _FORBID_EXTRA

    tool: Literal["rename_symbol"]
    args: RenameStepArgs


class ExtractMethodStep(BaseModel):
    """An ``extract_method`` step of ``refactor_transaction``."""

    model_config = _FORBID_EXTRA

    tool: Literal["extract_method"]
    args: ExtractMethodStepArgs


class ExtractVariableStep(BaseModel):
    """An ``extract_variable`` step of ``refactor_transaction``."""

    model_config = _FORBID_EXTRA

    tool: Literal["extract_variable"]
    args: ExtractVariableStepArgs


class InlineStep(BaseModel):
    """An ``inline_variable`` or ``inline_method`` step of ``refactor_transaction``."""

    model_config = _FORBID_EXTRA

    tool: Literal["inline_variable", "inline_method"]
    args: PositionStepArgs


# One ``refactor_transaction`` step, selected by its ``tool`` name. The tag set
# must equal ``rope_backend.TRANSACTION_TOOLS`` (asserted by a unit test; models
# stay free of backend imports).
TransactionStep = Annotated[
    RenameStep | ExtractMethodStep | ExtractVariableStep | InlineStep,
    Field(discriminator="tool"),
]


class TransactionStepResult(BaseModel):
    """Outcome of one step in a ``refactor_transaction`` sequence.

    ``status`` is one of: ``applied`` (the step's edits were committed under the
    change stack), ``rolled_back`` (the step succeeded but the whole transaction
    was later reverted by a downstream failure), ``failed`` (this step raised —
    it is the abort point), or ``skipped`` (a step after the abort point that
    never ran). ``error`` carries the failure cause only on the failing step.
    """

    index: int
    tool: str
    status: str
    files_affected: list[str] = Field(default_factory=list)
    edit_count: int = 0
    error: str | None = None


class TransactionResult(BaseModel):
    """Structured result of an atomic multi-tool ``refactor_transaction``.

    ``applied`` is True only when every step committed under one change stack.
    ``rolled_back`` is True when an overlap or a mid-sequence failure forced the
    whole stack to be reverted (in which case ``applied`` is False and disk is
    left byte-identical to the pre-transaction state). ``diffs`` summarises the
    merged change set on commit.
    """

    applied: bool
    rolled_back: bool
    steps: list[TransactionStepResult]
    files_affected: list[str] = Field(default_factory=list)
    description: str = ""
    diffs: list[DiffPreview] = Field(default_factory=list)


class SignatureOperation(BaseModel):
    """One operation applied by change_signature refactoring."""

    model_config = _FORBID_EXTRA

    op: Literal["add", "remove", "reorder", "inline_default", "normalize", "rename"]
    index: int | None = Field(default=None, ge=0)
    name: str | None = None
    new_name: str | None = None
    default: str | None = None
    new_order: list[Annotated[int, Field(ge=0)]] | None = None


class ConstructorSite(BaseModel):
    """A class constructor invocation site."""

    class_name: str
    file_path: str
    range: Range
    arguments: list[str]


class StructuralMatch(BaseModel):
    """A structural pattern match found in code."""

    file_path: str
    range: Range
    matched_text: str


class ScanFailure(BaseModel):
    """Stable, payload-safe signal that one scan unit could not be inspected."""

    file_path: str
    phase: str
    error_type: str
    subject: str | None = None


class ScanResult[T](BaseModel):
    """Items produced by a partial-capable file scan plus safe failure metadata."""

    items: list[T]
    files_scanned: int
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class ConstructorSearchResult(ScanResult[ConstructorSite]):
    """Constructor call sites plus pagination and partial-scan metadata."""

    total_count: int
    truncated: bool = False


class StructuralSearchResult(BaseModel):
    """Result of a structural search including scan metadata."""

    matches: list[StructuralMatch]
    files_scanned: int
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class DeadCodeItem(BaseModel):
    """Detected dead or unreachable code candidate."""

    name: str
    kind: str
    file_path: str
    range: Range
    reason: str
    confidence: str = "medium"


class ImportSuggestion(BaseModel):
    """Suggested import for an unresolved symbol."""

    symbol: str
    module: str
    import_statement: str


class DiagnosticSummary(BaseModel):
    """Aggregated diagnostic counts for a file."""

    file_path: str
    error_count: int
    warning_count: int
    information_count: int
    hint_count: int
    total_count: int


class Paginated[T](BaseModel):
    """Generic paginated wrapper.

    Sliced by ``offset`` with ``truncated`` set when the caller-requested limit
    cut the response short. ``total_count`` is the pre-slice size.
    """

    items: list[T]
    total_count: int
    offset: int = 0
    truncated: bool = False


class PaginatedDiagnosticSummary(Paginated[DiagnosticSummary]):
    """Per-file diagnostic summary page plus files whose diagnostics could not be read."""

    scan_failures: list[ScanFailure] = Field(default_factory=list)


class PaginatedDeadCode(Paginated[DeadCodeItem]):
    """Dead-code page plus explicit failures from diagnostics/reference scans."""

    scan_failures: list[ScanFailure] = Field(default_factory=list)


class SymbolOutlineResult(Paginated[SymbolOutlineItem]):
    """Outline page of root symbols, bounded by a root ``limit`` and a ``max_nodes`` budget.

    ``total_count`` counts root items before ``offset``; ``total_nodes`` counts every
    root plus descendant over the same set. ``returned_nodes`` counts nodes actually
    returned. ``truncated`` is set when either the root limit or the node budget
    dropped items (a root crossing the budget keeps a depth-first prefix of children).
    """

    total_nodes: int = 0
    returned_nodes: int = 0


class DiffPreview(BaseModel):
    """Unified diff preview for one file."""

    file_path: str
    unified_diff: str


class InferredType(BaseModel):
    """Deep type inference result following imports and assignments."""

    name: str
    full_name: str | None = None
    type_string: str
    module_path: str | None = None
    line: int | None = None
    character: int | None = None
    description: str | None = None


class TypeHintResult(BaseModel):
    """Type hint annotation string for a symbol."""

    name: str
    type_hint: str | None = None
    full_name: str | None = None


class TypeStubSignatureDrift(BaseModel):
    """One callable whose public signature differs between source and stub."""

    symbol: str
    implementation_signature: str
    stub_signature: str


class TypeStubFreshnessResult(BaseModel):
    """Structural drift between one Python module and its adjacent type stub."""

    source_file: str
    stub_file: str
    fresh: bool
    missing_in_stub: list[str] = Field(default_factory=list)
    missing_in_source: list[str] = Field(default_factory=list)
    signature_mismatches: list[TypeStubSignatureDrift] = Field(default_factory=list)
    skipped_overloads: list[str] = Field(default_factory=list)
    skipped_protocols: list[str] = Field(default_factory=list)


class TypeStubCreationResult(BaseModel):
    """Stub files written by ``create_type_stubs``."""

    package_name: str
    output_dir: str
    files: list[str] = Field(default_factory=list)


class SyntaxErrorItem(BaseModel):
    """A syntax error detected by Jedi's parser."""

    file_path: str
    message: str
    line: int
    character: int
    until_line: int | None = None
    until_character: int | None = None


class ScopeContext(BaseModel):
    """Enclosing scope at a source position."""

    name: str
    kind: str
    file_path: str
    line: int
    character: int
    full_name: str | None = None


class NameEntry(BaseModel):
    """A defined name in a file (broader than symbol outline)."""

    name: str
    kind: str
    file_path: str | None = None
    line: int
    character: int
    full_name: str | None = None
    description: str | None = None


class FunctionMetrics(BaseModel):
    """Complexity metrics for a single function."""

    name: str
    file_path: str
    line: int
    cyclomatic_complexity: int
    cognitive_complexity: int
    nesting_depth: int
    loc: int
    parameter_count: int


class CodeMetricsResult(BaseModel):
    """Code metrics for one or more files.

    ``functions`` is sorted by cyclomatic complexity (descending) and capped by the
    caller's ``limit``; ``total_functions``/``avg_cyclomatic``/``max_cyclomatic`` are
    computed over every scanned function. ``truncated`` is set when the cap applied.
    """

    functions: list[FunctionMetrics]
    total_functions: int
    avg_cyclomatic: float
    max_cyclomatic: int
    files_scanned: int
    truncated: bool = False
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class ModuleDependency(BaseModel):
    """An import dependency between two modules."""

    source: str
    target: str
    import_name: str
    line: int


class DependencyGraph(BaseModel):
    """Module dependency graph with optional circular dependency detection.

    Only ``dependencies`` is capped by the caller's ``limit``; ``modules`` and
    ``circular_dependencies`` always reflect the full graph. ``total_dependencies``
    is the pre-cap edge count and ``truncated`` is set when the cap applied.
    """

    dependencies: list[ModuleDependency]
    modules: list[str]
    circular_dependencies: list[list[str]]
    files_scanned: int
    total_dependencies: int = 0
    truncated: bool = False
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class UnusedImport(BaseModel):
    """An unused import found in a file."""

    file_path: str
    module: str
    name: str | None = None
    line: int
    message: str


class UnusedImportScanResult(ScanResult[UnusedImport]):
    """Unused imports plus partial-scan metadata."""


class DuplicateGroup(BaseModel):
    """A group of duplicated code fragments."""

    hash: str
    function_name: str
    occurrences: list[dict[str, object]]
    count: int


class DuplicateCodeResult(ScanResult[DuplicateGroup]):
    """Duplicate groups plus partial-scan metadata."""


class TypeCoverageReport(BaseModel):
    """Type annotation coverage report for a file or project."""

    file_path: str | None = None
    total_functions: int
    annotated_return: int
    annotated_params: int
    total_params: int
    return_coverage_pct: float | None = Field(
        description="Percent of scanned functions with a return annotation; null when no file was scanned."
    )
    param_coverage_pct: float | None = Field(
        description="Percent of scanned parameters with an annotation; null when no file was scanned."
    )
    unannotated: list[dict[str, object]]
    files_scanned: int
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class CouplingMetrics(BaseModel):
    """Afferent/efferent coupling and instability for a module."""

    module: str
    afferent_coupling: int
    efferent_coupling: int
    instability: float


class CouplingMetricsResult(ScanResult[CouplingMetrics]):
    """Coupling metrics plus dependency-scan failure metadata."""


class LayerViolation(BaseModel):
    """An import that violates declared layer ordering."""

    source_module: str
    target_module: str
    source_layer: int
    target_layer: int
    import_line: int


class LayerViolationResult(ScanResult[LayerViolation]):
    """Layer violations plus partial-scan metadata."""

    unmatched_layer_patterns: list[str] = Field(
        default_factory=list,
        description="Declared layer patterns that matched no scanned source module, in declaration order.",
    )


class StaticError(BaseModel):
    """A static analysis error from rope's finderrors."""

    file_path: str
    line: int
    message: str



class InterfaceComparison(BaseModel):
    """Result of comparing class interfaces for protocol conformance."""

    classes: list[str]
    common_methods: list[str]
    unique_methods: dict[str, list[str]]
    signature_mismatches: list[dict[str, object]]


class ProtocolSource(BaseModel):
    """Generated Protocol class source code."""

    protocol_name: str
    source_code: str
    methods: list[str]


class PublicAPIItem(BaseModel):
    """A public symbol in a module's API."""

    name: str
    kind: str
    line: int
    file_path: str


class EnvironmentInfo(BaseModel):
    """Python environment metadata."""

    path: str
    python_version: str
    is_virtualenv: bool


class HistoryEntry(BaseModel):
    """Single entry from refactoring history."""

    description: str
    date: str
    files_affected: list[str]


class TestCoverageEntry(BaseModel):
    """Symbol-to-test mapping entry."""

    symbol_name: str
    file_path: str
    line: int
    test_references: list[str]
    covered: bool


class TestCoverageMap(BaseModel):
    """Test coverage mapping for source symbols."""

    entries: list[TestCoverageEntry]
    total_symbols: int
    covered_count: int
    coverage_pct: float
    files_scanned: int
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class SecurityFinding(BaseModel):
    """Single finding from security scan."""

    rule_id: str
    severity: str
    file_path: str
    line: int
    message: str
    snippet: str | None = None


class SecurityScanResult(BaseModel):
    """Aggregated security scan results."""

    findings: list[SecurityFinding]
    files_scanned: int
    total_findings: int
    scan_failures: list[ScanFailure] = Field(default_factory=list)


class BackendLiveness(BaseModel):
    """Liveness snapshot for one workspace's Pyright/Jedi/rope backend triad.

    Booleans are read from cached backend state (no analysis round-trip):
    ``pyright_running`` is a subprocess ``returncode is None`` check, and the
    Jedi/rope flags reflect whether each project object is open.
    """

    workspace_root: str
    initialized: bool
    pyright_running: bool
    jedi_ready: bool
    rope_ready: bool
    python_executable: str
    pyright_executable: str


class ServerStatus(BaseModel):
    """Read-only server health and backend-provenance snapshot.

    ``degraded`` is True when there is no usable Pyright backend (none loaded,
    or every loaded workspace's Pyright subprocess is down) — the condition
    under which analysis tools silently fall back to Jedi.
    """

    version: str
    cli_workspace_root: str | None
    known_roots: list[str]
    active_workspaces: list[BackendLiveness]
    degraded: bool


class TestImpactEntry(BaseModel):
    """Test impact for one changed symbol anchor."""

    symbol: str
    affected_test_files: list[str]
    pytest_node_ids: list[str]
    truncated: bool = False


class TestImpactResult(BaseModel):
    """Affected pytest tests for a set of changed symbol anchors.

    ``pytest_node_ids`` are best-effort ``<file_path>::<symbol>`` forms derived
    from call-hierarchy callers; parametrized cases (``test_x[param]``) and
    nested-class tests are not resolved to pytest's exact collected IDs.
    """

    entries: list[TestImpactEntry]
    total_affected_tests: int
    truncated: bool = False
