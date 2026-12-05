"""Repository analysis orchestrator.

Orchestrates the full analysis pipeline:

1. Scan the repository for Python files (``indexer``).
2. Parse each file's AST, extracting imports, classes, functions, and
   cyclomatic complexity — in parallel via ``ThreadPoolExecutor``.
3. Resolve internal import targets and build the dependency graph
   (``import_resolver``).
4. Compute fan-in / fan-out and detect cycles (``metrics``).
5. Persist results to JSON artefacts.

Per-file results are cached by SHA-256 content hash (``analysis_cache``)
so incremental re-runs only re-parse changed files.

Note on executor choice
-----------------------
By default (``executor="auto"``) ``ThreadPoolExecutor`` is used because this
workload is I/O-bound for typical repository sizes: disk reads and file hashing
dominate ``ast.parse`` CPU time.  When ``executor="auto"`` and the repository
contains more than 2 000 files, ``ProcessPoolExecutor`` is selected instead to
exploit multiple CPU cores.  Use ``executor="thread"`` or ``executor="process"``
to force a specific backend regardless of corpus size.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from strucin.core.analysis_cache import (
    load_analysis_cache,
    make_cache_payload,
    restore_cached_analysis,
    write_analysis_cache,
)
from strucin.core.artifacts import build_artifact_metadata, resolve_artifact_path
from strucin.core.import_resolver import build_graph_edges
from strucin.core.indexer import FileMetadata, scan_repository
from strucin.core.metrics import build_adjacency, compute_fan_metrics, detect_cycles

# Re-export all models so existing callers continue to work without change:
#   from strucin.core.analyzer import AnalysisResult, FileAnalysis, ...
from strucin.core.models import AnalysisResult as AnalysisResult
from strucin.core.models import ClassInfo as ClassInfo
from strucin.core.models import DependencyEdge as DependencyEdge
from strucin.core.models import FileAnalysis as FileAnalysis
from strucin.core.models import FunctionInfo as FunctionInfo
from strucin.core.models import ImportInfo as ImportInfo
from strucin.core.privacy import anonymize_analysis
from strucin.core.repository_files import read_repository_bytes

_logger = logging.getLogger(__name__)

BRANCH_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.ExceptHandler,
    ast.IfExp,
    ast.Assert,
)

# ---------------------------------------------------------------------------
# AST extraction helpers
# ---------------------------------------------------------------------------


def _irrefutable_pattern(pattern: ast.pattern) -> bool:
    """Recognize wildcard/capture patterns, their aliases, and OR combinations."""
    if isinstance(pattern, ast.MatchAs):
        return pattern.pattern is None or _irrefutable_pattern(pattern.pattern)
    if isinstance(pattern, ast.MatchOr):
        return any(_irrefutable_pattern(item) for item in pattern.patterns)
    return False


def _decision_count(node: ast.AST) -> int:
    if isinstance(node, BRANCH_NODES):
        return 1
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    if isinstance(node, ast.comprehension):
        return 1 + len(node.ifs)
    if isinstance(node, ast.match_case):
        return int(not _irrefutable_pattern(node.pattern)) + int(node.guard is not None)
    return 0


def _node_complexity(node: ast.AST) -> int:
    """Return one plus decisions across this AST, including nested definitions.

    Count conditional statements/expressions, loops, handlers, assertions,
    boolean operators, comprehension generators/filters, and refutable match
    cases/guards. A module has one base point, rather than one per function.
    """
    return 1 + sum(_decision_count(child) for child in ast.walk(node))


def _is_type_checking_guard(test: ast.expr) -> bool:
    """Return True for ``TYPE_CHECKING`` and ``<module>.TYPE_CHECKING`` conditions."""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _type_checking_only_nodes(tree: ast.Module) -> set[int]:
    """Return ids of nodes that only run under static type checkers.

    Imports inside ``if TYPE_CHECKING:`` never execute at runtime, and typed code
    uses them precisely to break import cycles, so they are not dependency edges.
    The ``else`` branch does run and is left alone.
    """
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            for statement in node.body:
                guarded.update(id(child) for child in ast.walk(statement))
    return guarded


def _extract_imports(tree: ast.Module) -> list[ImportInfo]:
    imports: list[ImportInfo] = []
    type_checking_only = _type_checking_only_nodes(tree)
    for node in ast.walk(tree):
        if id(node) in type_checking_only:
            continue
        if isinstance(node, ast.Import):
            imports.append(
                ImportInfo(
                    kind="import",
                    module=None,
                    level=0,
                    names=[alias.name for alias in node.names],
                )
            )
        elif isinstance(node, ast.ImportFrom):
            imports.append(
                ImportInfo(
                    kind="from",
                    module=node.module,
                    level=node.level,
                    names=[alias.name for alias in node.names],
                )
            )
    return imports


def _extract_functions(tree: ast.Module) -> list[FunctionInfo]:
    functions: list[FunctionInfo] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(
                FunctionInfo(
                    name=node.name,
                    lineno=node.lineno,
                    docstring=ast.get_docstring(node),
                    cyclomatic_complexity=_node_complexity(node),
                )
            )
    return sorted(functions, key=lambda f: f.lineno)


def _extract_classes(tree: ast.Module) -> list[ClassInfo]:
    classes: list[ClassInfo] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.append(
                ClassInfo(
                    name=node.name,
                    lineno=node.lineno,
                    docstring=ast.get_docstring(node),
                )
            )
    return sorted(classes, key=lambda c: c.lineno)


# ---------------------------------------------------------------------------
# Per-file analysis
# ---------------------------------------------------------------------------


def _analyze_single_file(
    file_metadata: FileMetadata,
    source: bytes,
) -> tuple[FileAnalysis, list[ImportInfo], bool]:
    """Parse *source* and return ``(FileAnalysis, imports, parsed)``.

    *source* is the file's raw bytes: :func:`ast.parse` then honours a UTF-8 BOM
    and PEP 263 encoding declarations exactly as the interpreter would.
    ``parsed`` is False when the file could not be parsed; the caller must not
    cache that empty result, so it is retried on the next run (for example after
    upgrading to a Python version that understands newer syntax).
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError) as exc:
        _logger.warning(
            "Could not parse %s (%s); it has no imports or metrics in this analysis.",
            file_metadata.path,
            type(exc).__name__,
        )
        return (
            FileAnalysis(
                path=file_metadata.path,
                module_path=file_metadata.module_path,
                loc=file_metadata.loc,
                size_bytes=file_metadata.size_bytes,
                docstring=None,
                imports=[],
                classes=[],
                functions=[],
                cyclomatic_complexity=0,
                fan_in=0,
                fan_out=0,
            ),
            [],
            False,
        )
    imports = _extract_imports(tree)
    analysis = FileAnalysis(
        path=file_metadata.path,
        module_path=file_metadata.module_path,
        loc=file_metadata.loc,
        size_bytes=file_metadata.size_bytes,
        docstring=ast.get_docstring(tree),
        imports=imports,
        classes=_extract_classes(tree),
        functions=_extract_functions(tree),
        cyclomatic_complexity=_node_complexity(tree),
        fan_in=0,
        fan_out=0,
    )
    return analysis, imports, True


def _analyze_file_with_cache(
    file_metadata: FileMetadata,
    cached_entry: dict[str, object] | None,
    root: Path,
) -> tuple[FileAnalysis, list[ImportInfo], str, bool]:
    """Read the file once as raw bytes, hash it, then analyse those same bytes.

    Only this file's own cache entry is passed in, so process-pool workers are
    not sent the whole cache for every file. The last element says whether the
    result may be cached.
    """
    file_path = root / file_metadata.path
    raw = read_repository_bytes(root, file_path)
    sha256 = hashlib.sha256(raw).hexdigest()
    if (
        isinstance(cached_entry, dict)
        and cached_entry.get("sha256") == sha256
        and cached_entry.get("module_path") == file_metadata.module_path
    ):
        cached_payload = cached_entry.get("analysis")
        if isinstance(cached_payload, dict):
            restored = restore_cached_analysis(cached_payload)
            if (
                restored is not None
                and restored[0].path == file_metadata.path
                and restored[0].module_path == file_metadata.module_path
                and restored[0].loc == file_metadata.loc
                and restored[0].size_bytes == len(raw)
            ):
                return restored[0], restored[1], sha256, True
    analysis, imports, parsed = _analyze_single_file(file_metadata, raw)
    return analysis, imports, sha256, parsed


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


_AUTO_PROCESS_THRESHOLD = 2000


def analyze_repository(
    repo_path: Path,
    excluded_dirs: set[str] | None = None,
    max_workers: int | None = None,
    executor: str = "auto",
    *,
    use_cache: bool = True,
    source_roots: Sequence[str] | None = None,
) -> AnalysisResult:
    """Analyze in memory; disable cache reads and writes for privacy-sensitive calls."""
    cache_path = resolve_artifact_path(repo_path, ".strucin_cache/analysis_cache.json")
    index = scan_repository(
        repo_path, excluded_dirs=excluded_dirs, max_workers=max_workers, source_roots=source_roots
    )
    root = Path(index.repo_root)
    cache_entries = load_analysis_cache(cache_path) if use_cache else {}
    file_map: dict[str, FileMetadata] = {f.module_path: f for f in index.files}

    use_process = executor == "process" or (
        executor == "auto" and len(index.files) > _AUTO_PROCESS_THRESHOLD
    )

    entries = [cache_entries.get(fm.path) for fm in index.files]
    analyze_fn = partial(_analyze_file_with_cache, root=root)
    if max_workers == 1:
        analyzed = list(map(analyze_fn, index.files, entries))
    elif use_process:
        workers = max_workers or os.cpu_count() or 1
        chunksize = max(1, len(index.files) // (workers * 4))
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            analyzed = list(pool.map(analyze_fn, index.files, entries, chunksize=chunksize))
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            analyzed = list(pool.map(analyze_fn, index.files, entries))

    imports_by_module: dict[str, list[ImportInfo]] = {}
    updated_cache: dict[str, dict[str, object]] = {}
    for file_analysis, imports, sha256, cacheable in analyzed:
        imports_by_module[file_analysis.module_path] = imports
        if not cacheable:
            continue
        updated_cache[file_analysis.path] = {
            "sha256": sha256,
            "module_path": file_analysis.module_path,
            "analysis": make_cache_payload(file_analysis, imports),
        }

    nodes = sorted(file_map)
    edges = build_graph_edges(file_map, imports_by_module)
    adjacency = build_adjacency(edges)
    fan_in, fan_out = compute_fan_metrics(nodes, edges, adjacency)

    file_analyses = sorted([t[0] for t in analyzed], key=lambda f: f.path)
    updated_files: list[FileAnalysis] = [
        FileAnalysis(
            path=fa.path,
            module_path=fa.module_path,
            loc=fa.loc,
            size_bytes=fa.size_bytes,
            docstring=fa.docstring,
            imports=fa.imports,
            classes=fa.classes,
            functions=fa.functions,
            cyclomatic_complexity=fa.cyclomatic_complexity,
            fan_in=fan_in[fa.module_path],
            fan_out=fan_out[fa.module_path],
        )
        for fa in file_analyses
    ]

    cycles = detect_cycles(nodes, adjacency)
    generated_at = datetime.now(UTC).isoformat()
    if use_cache:
        try:
            write_analysis_cache(cache_path, updated_cache, generated_at=generated_at)
        except OSError as exc:
            _logger.warning(
                "Analysis cache write failed (%s); continuing without cache.", type(exc).__name__
            )
    return AnalysisResult(
        repo_root=index.repo_root,
        generated_at=generated_at,
        file_count=index.file_count,
        module_count=len(nodes),
        files=updated_files,
        dependency_graph_nodes=nodes,
        dependency_graph_edges=edges,
        cycles=cycles,
    )


def write_analysis(
    analysis: AnalysisResult,
    analysis_path: Path,
    dependency_graph_path: Path,
    *,
    safe_mode: bool = False,
) -> None:
    if safe_mode:
        analysis = anonymize_analysis(analysis)
    analysis_payload = {
        "artifact_metadata": build_artifact_metadata(
            "analysis", generated_at=analysis.generated_at
        ),
        "repo_root": analysis.repo_root,
        "generated_at": analysis.generated_at,
        "file_count": analysis.file_count,
        "module_count": analysis.module_count,
        "files": [asdict(fa) for fa in analysis.files],
        "dependency_graph": {
            "nodes": analysis.dependency_graph_nodes,
            "edges": [asdict(e) for e in analysis.dependency_graph_edges],
        },
        "cycles": analysis.cycles,
    }
    with analysis_path.open("w", encoding="utf-8") as fh:
        json.dump(analysis_payload, fh, indent=2)
        fh.write("\n")

    dependency_payload = {
        "artifact_metadata": build_artifact_metadata(
            "dependency_graph", generated_at=analysis.generated_at
        ),
        "nodes": analysis.dependency_graph_nodes,
        "edges": [asdict(e) for e in analysis.dependency_graph_edges],
    }
    with dependency_graph_path.open("w", encoding="utf-8") as fh:
        json.dump(dependency_payload, fh, indent=2)
        fh.write("\n")
