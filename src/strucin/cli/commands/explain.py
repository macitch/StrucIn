"""``strucin explain``: generate the architecture narration."""

from __future__ import annotations

import argparse

from strucin.cli.context import open_repository
from strucin.core.explainer import explain_repository, write_explain_metadata, write_explanation


def run(args: argparse.Namespace) -> int:
    ctx = open_repository(
        "explain",
        args.path,
        safe_mode_override=args.safe_mode,
        source_roots_override=args.source_roots,
    )
    if ctx is None:
        return 1
    config = ctx.config

    ctx.progress(1, 2, "Generating architecture narration")
    with ctx.stage("explain_repository"):
        explanation = explain_repository(
            ctx.repo_root,
            refresh=args.refresh,
            safe_mode=ctx.safe_mode,
            excluded_dirs=config.excluded_dirs,
            max_workers=config.performance.max_workers,
            source_roots=config.source_roots,
            executor=config.performance.executor,
            llm_config=config.llm,
        )
    explain_path = ctx.output_path(config.output.explain_markdown)
    metadata_path = ctx.output_path(config.output.explain_metadata)
    ctx.progress(2, 2, "Writing narration artifacts")
    with ctx.stage("write_explain_artifacts"):
        write_explanation(explanation, explain_path)
        write_explain_metadata(explanation, metadata_path)
    print(f"Generated architecture narration at {ctx.display(explain_path)}")
    print(f"Wrote explanation metadata to {ctx.display(metadata_path)}")
    ctx.summary({"safe_mode": ctx.safe_mode, "refresh": args.refresh})
    return 0
