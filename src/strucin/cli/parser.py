"""Command-line argument parser; each subcommand is bound to its handler."""

from __future__ import annotations

import argparse
from pathlib import Path

from strucin._version import __version__
from strucin.cli.commands import diff, explain, init, repository, search, web


def _positive_int(value: str) -> int:
    """argparse type for counts that must be at least 1."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="strucin",
        description="Structural Intelligence for Software Systems",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command")

    # --- init ---
    init_parser = subparsers.add_parser("init", help="Scaffold a .strucin.toml configuration file")
    init_parser.add_argument(
        "--path",
        type=Path,
        default=Path(),
        help="Directory to create .strucin.toml in (default: current directory)",
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing .strucin.toml",
    )

    # --- scan ---
    scan_parser = subparsers.add_parser("scan", help="Scan a repository")
    scan_parser.add_argument("path", type=Path, help="Path to a Python repository")
    scan_parser.add_argument("--json", dest="json_output", action="store_true", help="Output JSON")

    # --- analyze ---
    analyze_parser = subparsers.add_parser("analyze", help="Run static analysis")
    analyze_parser.add_argument("path", type=Path, help="Path to a Python repository")
    analyze_parser.add_argument(
        "--json", dest="json_output", action="store_true", help="Output JSON"
    )

    # --- report ---
    report_parser = subparsers.add_parser("report", help="Generate architecture report")
    report_parser.add_argument("path", type=Path, help="Path to a Python repository")
    report_parser.add_argument(
        "--safe-mode",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Redact sensitive details from report output",
    )

    # --- search ---
    search_parser = subparsers.add_parser("search", help="Semantic code search")
    search_parser.add_argument("query", help="Search query")
    search_parser.add_argument(
        "--path",
        type=Path,
        default=Path(),
        help="Path to a Python repository (default: current directory)",
    )
    search_parser.add_argument(
        "--top-k",
        type=_positive_int,
        default=None,
        help="Number of results to return (default: [search] top_k, or 5)",
    )
    search_parser.add_argument(
        "--json", dest="json_output", action="store_true", help="Output JSON"
    )

    search_parser.add_argument(
        "--refresh",
        action="store_true",
        help="Rebuild the semantic index instead of reusing existing embeddings",
    )

    # --- explain ---
    explain_parser = subparsers.add_parser("explain", help="Generate architecture narration")
    explain_parser.add_argument(
        "--path",
        type=Path,
        default=Path(),
        help="Path to a Python repository (default: current directory)",
    )
    explain_parser.add_argument(
        "--refresh",
        action="store_true",
        help="Regenerate explanation and bypass cache",
    )
    explain_parser.add_argument(
        "--safe-mode",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Redact sensitive details from explain output",
    )

    # --- diff ---
    diff_parser = subparsers.add_parser("diff", help="Compare two analysis snapshots")
    diff_parser.add_argument("before", type=Path, help="Path to earlier analysis.json")
    diff_parser.add_argument("after", type=Path, help="Path to later analysis.json")
    diff_parser.add_argument(
        "--json", dest="json_output", action="store_true", help="Output JSON instead of Markdown"
    )

    # --- web ---
    web_parser = subparsers.add_parser("web", help="Generate interactive architecture dashboard")
    web_parser.add_argument(
        "--path",
        type=Path,
        default=Path(),
        help="Path to a Python repository (default: current directory)",
    )
    web_parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory for dashboard files (default: <repo>/.strucin_web)",
    )
    web_parser.add_argument(
        "--serve",
        action="store_true",
        help="Serve dashboard locally after generation",
    )
    web_parser.add_argument("--host", default="127.0.0.1", help="Host to bind local web server")
    web_parser.add_argument("--port", type=int, default=8765, help="Port to bind local web server")

    for command_parser in (scan_parser, analyze_parser, search_parser, web_parser, diff_parser):
        command_parser.add_argument(
            "--safe-mode",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="Anonymize output and avoid persisting source text",
        )
    for command_parser in (
        scan_parser,
        analyze_parser,
        report_parser,
        explain_parser,
        search_parser,
        web_parser,
    ):
        command_parser.add_argument(
            "--source-root",
            dest="source_roots",
            action="append",
            metavar="DIR",
            help="Repository-relative import root; repeat for multiple roots (overrides config)",
        )

    init_parser.set_defaults(handler=init.run)
    scan_parser.set_defaults(handler=repository.run_scan)
    analyze_parser.set_defaults(handler=repository.run_analyze)
    report_parser.set_defaults(handler=repository.run_report)
    search_parser.set_defaults(handler=search.run)
    explain_parser.set_defaults(handler=explain.run)
    diff_parser.set_defaults(handler=diff.run)
    web_parser.set_defaults(handler=web.run)
    return parser
