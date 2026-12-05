"""``strucin init``: write a commented starter ``.strucin.toml``."""

from __future__ import annotations

import argparse

from strucin.cli.ui import print_error, print_success
from strucin.core.artifacts import resolve_artifact_path

INIT_TEMPLATE = """\
# StrucIn configuration
# See https://github.com/macitch/StrucIn for full documentation.

[scan]
# Additional directories to exclude (core exclusions like .git are always applied)
# exclude_dirs = ["docs", "scripts"]
# source_roots = ["src"]  # Override packaging metadata / automatic detection

[search]
# top_k = 5
# dimensions = 256
# embedding_model = "all-MiniLM-L6-v2"

[performance]
# max_workers = 8
# executor = "auto"  # "auto", "thread", or "process"

[lifecycle]
# cache_retention_days = 14

[security]
# safe_mode = false

[observability]
# structured_logging = false
# timing_enabled = true

[llm]
# anthropic_model = "claude-haiku-4-5-20251001"
# openai_model = "gpt-4o-mini"

[output]
# repo_index = "repo_index.json"
# analysis = "analysis.json"
# dependency_graph = "dependency_graph.json"
# report = "docs/REPORT.md"
# semantic_index = "semantic_index.json"
# explain_markdown = "docs/EXPLAIN.md"
# explain_metadata = "explain.json"

[report]
# fan_out_threshold = 5
# complexity_threshold = 15
# loc_threshold = 400
"""


def run(args: argparse.Namespace) -> int:
    target_path = args.path.resolve()
    config_path = resolve_artifact_path(target_path, ".strucin.toml")
    if config_path.exists() and not args.force:
        print_error(f"{config_path} already exists. Use --force to overwrite.")
        return 1
    config_path.write_text(INIT_TEMPLATE, encoding="utf-8")
    print_success(f"Created {config_path}")
    return 0
