"""Module dependency graph and circular dependency detection using ast."""

from __future__ import annotations

import ast
from pathlib import Path

from python_refactor_mcp.config import ServerConfig
from python_refactor_mcp.errors import ToolInputError
from python_refactor_mcp.models import DependencyGraph, ModuleDependency, ScanFailure
from python_refactor_mcp.util.file_filter import python_files
from python_refactor_mcp.util.shared import apply_limit


def _is_type_checking_guard(node: ast.expr) -> bool:
    """Return whether *node* is the conventional static-only typing guard."""
    return (
        isinstance(node, ast.Name)
        and node.id == "TYPE_CHECKING"
        or isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "typing"
        and node.attr == "TYPE_CHECKING"
    )


class _ImportCollector(ast.NodeVisitor):
    """Collect imports and whether they execute while the module initializes.

    Imports nested in functions are real architectural dependencies, so they
    remain in ``DependencyGraph.dependencies``. They cannot create an import-
    time cycle, however, and neither can imports guarded by ``TYPE_CHECKING``;
    those edges are excluded from the runtime cycle graph.
    """

    def __init__(self) -> None:
        self.imports: list[tuple[ast.Import | ast.ImportFrom, bool]] = []
        self._deferred_scope_depth = 0
        self._type_checking_depth = 0

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        self.imports.append((node, self._is_runtime_import))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802
        self.imports.append((node, self._is_runtime_import))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._visit_deferred_scope(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self._visit_deferred_scope(node)

    def visit_If(self, node: ast.If) -> None:  # noqa: N802
        self.visit(node.test)
        if _is_type_checking_guard(node.test):
            self._type_checking_depth += 1
            for statement in node.body:
                self.visit(statement)
            self._type_checking_depth -= 1
            for statement in node.orelse:
                self.visit(statement)
            return
        for statement in (*node.body, *node.orelse):
            self.visit(statement)

    @property
    def _is_runtime_import(self) -> bool:
        return self._deferred_scope_depth == 0 and self._type_checking_depth == 0

    def _visit_deferred_scope(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._deferred_scope_depth += 1
        self.generic_visit(node)
        self._deferred_scope_depth -= 1


def _collect_imports(tree: ast.AST) -> list[tuple[ast.Import | ast.ImportFrom, bool]]:
    collector = _ImportCollector()
    collector.visit(tree)
    return collector.imports


def workspace_import_roots(workspace_root: Path) -> tuple[Path, ...]:
    """Return import roots in resolution order: ``src``/``lib`` layouts before the root.

    Shared by the dependency tools and ``check_layer_violations`` so every
    metrics tool names and resolves modules the same way.
    """
    roots = [workspace_root / name for name in ("src", "lib")]
    return tuple(root.resolve() for root in (*roots, workspace_root) if root.is_dir())


def source_module_parts(source: Path, import_roots: tuple[Path, ...]) -> tuple[str, ...] | None:
    """Return the dotted module parts of ``source`` relative to its import root.

    A package ``__init__.py`` is named after its package. ``None`` means the
    file lies outside every import root.
    """
    resolved = source.resolve()
    for root in import_roots:
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        parts = relative.with_suffix("").parts
        return parts[:-1] if parts and parts[-1] == "__init__" else parts
    return None


def source_package_parts(source: Path, module_parts: tuple[str, ...]) -> tuple[str, ...]:
    """Return the package a relative import in ``source`` is resolved against.

    A package ``__init__.py`` resolves against its own package; any other
    module resolves against its parent package.
    """
    return module_parts if source.name == "__init__.py" else module_parts[:-1]


def resolve_import_from(node: ast.ImportFrom, package: tuple[str, ...] | None) -> str | None:
    """Resolve an ``ImportFrom`` module (including relative levels) to a dotted name.

    ``package`` comes from :func:`source_package_parts`. ``None`` is returned
    when a relative import has no package context or climbs above the top level.
    """
    if node.level == 0:
        return node.module
    if package is None or node.level > len(package):
        return None
    base = package[: len(package) - (node.level - 1)]
    if node.module:
        base = (*base, *node.module.split("."))
    return ".".join(base)


def _resolve_module_to_file(module_name: str, import_roots: tuple[Path, ...]) -> str | None:
    """Resolve an absolute module name to a file within an import root.

    Source-layout roots precede the workspace root so ``src/pkg/mod.py`` is
    resolved as ``pkg.mod``, not ``src.pkg.mod``.
    """
    if not module_name:
        return None

    parts = module_name.split(".")
    for root in import_roots:
        import_path = root.joinpath(*parts)
        package_path = import_path / "__init__.py"
        if package_path.exists():
            return str(package_path.resolve())
        module_path = import_path.with_suffix(".py")
        if module_path.exists():
            return str(module_path.resolve())
    return None


def _source_first_import_roots(source: Path, import_roots: tuple[Path, ...]) -> tuple[Path, ...]:
    """Prioritize the source's own root when resolving a relative import."""
    resolved_source = source.resolve()
    for root in import_roots:
        try:
            resolved_source.relative_to(root)
        except ValueError:
            continue
        return (root, *(candidate for candidate in import_roots if candidate != root))
    return import_roots


def _from_import_name(node: ast.ImportFrom, alias_name: str) -> str:
    """Preserve the source-level dotted spelling of an imported name."""
    prefix = f"{'.' * node.level}{node.module or ''}"
    separator = "." if node.module else ""
    return f"{prefix}{separator}{alias_name}"


def _resolve_from_target(
    absolute_module: str | None,
    alias_name: str,
    import_roots: tuple[Path, ...],
) -> str | None:
    """Resolve a from-import, preferring an imported child module when present."""
    if absolute_module is None:
        return None

    if alias_name != "*":
        child_module = f"{absolute_module}.{alias_name}" if absolute_module else alias_name
        child_target = _resolve_module_to_file(child_module, import_roots)
        if child_target is not None:
            return child_target
    return _resolve_module_to_file(absolute_module, import_roots)


def _find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Return deterministic strongly connected components that contain cycles."""
    next_index = 0
    indexes: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []

    def strong_connect(node: str) -> None:
        nonlocal next_index
        indexes[node] = next_index
        lowlinks[node] = next_index
        next_index += 1
        stack.append(node)
        on_stack.add(node)

        for neighbor in sorted(graph.get(node, set())):
            if neighbor not in indexes:
                strong_connect(neighbor)
                lowlinks[node] = min(lowlinks[node], lowlinks[neighbor])
            elif neighbor in on_stack:
                lowlinks[node] = min(lowlinks[node], indexes[neighbor])

        if lowlinks[node] != indexes[node]:
            return

        component: list[str] = []
        while True:
            member = stack.pop()
            on_stack.remove(member)
            component.append(member)
            if member == node:
                break

        if len(component) > 1 or node in graph.get(node, set()):
            components.append(sorted(component))

    nodes = set(graph)
    for targets in graph.values():
        nodes.update(targets)
    for node in sorted(nodes):
        if node not in indexes:
            strong_connect(node)

    return sorted(components, key=tuple)


async def get_module_dependencies(
    config: ServerConfig,
    file_path: str | None = None,
    file_paths: list[str] | None = None,
    limit: int | None = None,
) -> DependencyGraph:
    """Parse import statements and build a dependency graph with cycle detection.

    *limit* caps only the returned ``dependencies`` edge list; modules and cycles are
    computed from the full graph. Internal consumers (layer/cycle analysis) must keep
    the default ``None`` so they see every edge.
    """
    if limit is not None and limit < 1:
        raise ToolInputError("limit must be greater than or equal to 1")
    workspace_root = config.workspace_root
    paths: list[Path]
    scan_failures: list[ScanFailure] = []
    if file_paths:
        paths = [Path(fp) for fp in file_paths]
    elif file_path:
        paths = [Path(file_path)]
    else:
        scan = python_files(workspace_root)
        paths = scan.files
        scan_failures.extend(scan.failures)

    all_deps: list[ModuleDependency] = []
    modules: set[str] = set()
    graph: dict[str, set[str]] = {}
    files_scanned = 0
    import_roots = workspace_import_roots(workspace_root)

    for fp in sorted(paths):
        source = str(fp.resolve())
        try:
            content = fp.read_text(encoding="utf-8")
            tree = ast.parse(content, filename=str(fp))
        except (SyntaxError, OSError) as exc:
            scan_failures.append(
                ScanFailure(
                    file_path=source,
                    phase="read_or_parse",
                    error_type=type(exc).__name__,
                )
            )
            continue

        files_scanned += 1
        modules.add(source)
        if source not in graph:
            graph[source] = set()
        module_parts = source_module_parts(fp, import_roots)
        package = source_package_parts(fp, module_parts) if module_parts is not None else None

        for node, is_runtime_import in _collect_imports(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = _resolve_module_to_file(alias.name, import_roots)
                    all_deps.append(ModuleDependency(
                        source=source,
                        target=target or alias.name,
                        import_name=alias.name,
                        line=node.lineno - 1,
                    ))
                    if target:
                        modules.add(target)
                        if is_runtime_import:
                            graph[source].add(target)
            else:
                absolute_module = resolve_import_from(node, package)
                resolution_roots = (
                    _source_first_import_roots(fp, import_roots) if node.level else import_roots
                )
                for alias in node.names:
                    import_name = _from_import_name(node, alias.name)
                    target = _resolve_from_target(absolute_module, alias.name, resolution_roots)
                    all_deps.append(ModuleDependency(
                        source=source,
                        target=target or absolute_module or import_name,
                        import_name=import_name,
                        line=node.lineno - 1,
                    ))
                    if target:
                        modules.add(target)
                        if is_runtime_import:
                            graph[source].add(target)

    cycles = _find_cycles(graph)
    dependencies, truncated = apply_limit(all_deps, limit)
    return DependencyGraph(
        dependencies=dependencies,
        modules=sorted(modules),
        circular_dependencies=cycles,
        files_scanned=files_scanned,
        total_dependencies=len(all_deps),
        truncated=truncated,
        scan_failures=scan_failures,
    )
