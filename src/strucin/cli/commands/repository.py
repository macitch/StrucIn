"""``strucin scan``, ``analyze`` and ``report``: write repository artifacts."""

from __future__ import annotations

import argparse
from pathlib import Path

from strucin.cli.context import CommandContext, open_repository
from strucin.cli.ui import format_table
from strucin.core.analyzer import analyze_repository, write_analysis
from strucin.core.indexer import scan_repository, write_repo_index
from strucin.core.models import AnalysisResult
from strucin.core.reporter import write_markdown_report


def run_scan(args: argparse.Namespace) -> int:
    ctx = open_repository(
        "scan",
        args.path,
        safe_mode_override=args.safe_mode,
        source_roots_override=args.source_roots,
        json_output=args.json_output,
    )
    if ctx is None:
        return 1
    config = ctx.config

    ctx.progress(1, 2, "Scanning repository files")
    with ctx.stage("scan_repository"):
        repo_index = scan_repository(
            ctx.repo_root,
            excluded_dirs=config.excluded_dirs,
            max_workers=config.performance.max_workers,
            source_roots=config.source_roots,
        )
    ctx.progress(2, 2, "Writing repository index")
    output_path = ctx.output_path(config.output.repo_index)
    with ctx.stage("write_repo_index"):
        write_repo_index(repo_index, output_path, safe_mode=ctx.safe_mode)

    if ctx.json_output:
        ctx.print_json(
            {
                "repo_root": ctx.display(ctx.repo_root),
                "file_count": repo_index.file_count,
                "output": ctx.display(output_path),
            }
        )
    else:
        print(f"Scanned {repo_index.file_count} Python files.")
        table = format_table(
            headers=["Metric", "Value"],
            rows=[
                ["Repo Root", ctx.display(ctx.repo_root)],
                ["Output", ctx.display(output_path)],
                ["Excluded Dirs", ctx.display(", ".join(sorted(config.excluded_dirs)))],
                ["Workers", str(config.performance.max_workers)],
            ],
        )
        print(table)
    ctx.summary()
    return 0


def _analyze_repository(repo_root: Path, ctx: CommandContext) -> AnalysisResult:
    config = ctx.config
    return analyze_repository(
        repo_root,
        excluded_dirs=config.excluded_dirs,
        max_workers=config.performance.max_workers,
        source_roots=config.source_roots,
        executor=config.performance.executor,
        use_cache=not ctx.safe_mode,
    )


def run_analyze(args: argparse.Namespace) -> int:
    ctx = open_repository(
        "analyze",
        args.path,
        safe_mode_override=args.safe_mode,
        source_roots_override=args.source_roots,
        json_output=args.json_output,
    )
    if ctx is None:
        return 1
    config = ctx.config

    ctx.progress(1, 2, "Running AST analysis")
    with ctx.stage("analyze_repository"):
        analysis = _analyze_repository(ctx.repo_root, ctx)
    analysis_path = ctx.output_path(config.output.analysis)
    dependency_graph_path = ctx.output_path(config.output.dependency_graph)
    ctx.progress(2, 2, "Writing analysis artifacts")
    with ctx.stage("write_analysis"):
        write_analysis(analysis, analysis_path, dependency_graph_path, safe_mode=ctx.safe_mode)

    if ctx.json_output:
        ctx.print_json(
            {
                "file_count": analysis.file_count,
                "module_count": analysis.module_count,
                "dependency_edges": len(analysis.dependency_graph_edges),
                "cycles": len(analysis.cycles),
                "analysis_path": ctx.display(analysis_path),
                "dependency_graph_path": ctx.display(dependency_graph_path),
            }
        )
    else:
        print(f"Analyzed {analysis.file_count} Python files.")
        table = format_table(
            headers=["Metric", "Value"],
            rows=[
                ["Modules", str(analysis.module_count)],
                ["Dependency Edges", str(len(analysis.dependency_graph_edges))],
                ["Cycles", str(len(analysis.cycles))],
                ["Workers", str(config.performance.max_workers)],
            ],
        )
        print(table)
        print(f"Analysis file: {ctx.display(analysis_path)}")
        print(f"Dependency graph: {ctx.display(dependency_graph_path)}")
    ctx.summary()
    return 0


def run_report(args: argparse.Namespace) -> int:
    ctx = open_repository(
        "report",
        args.path,
        safe_mode_override=args.safe_mode,
        source_roots_override=args.source_roots,
    )
    if ctx is None:
        return 1

    ctx.progress(1, 2, "Computing repository analysis")
    with ctx.stage("analyze_repository"):
        analysis = _analyze_repository(ctx.repo_root, ctx)
    ctx.progress(2, 2, "Rendering markdown report")
    output_path = ctx.output_path(ctx.config.output.report)
    with ctx.stage("write_report"):
        write_markdown_report(
            analysis, output_path, safe_mode=ctx.safe_mode, report_config=ctx.config.report
        )
    print(f"Generated report for {analysis.file_count} Python files.")
    print(f"Wrote report to {ctx.display(output_path)}")
    ctx.summary({"safe_mode": ctx.safe_mode})
    return 0
