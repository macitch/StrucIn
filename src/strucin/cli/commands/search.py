"""``strucin search``: build or reuse the semantic index and run a query."""

from __future__ import annotations

import argparse

from strucin.cli.context import open_repository
from strucin.cli.ui import format_table
from strucin.core.privacy import anonymize_hits
from strucin.core.semantic import (
    build_semantic_index,
    load_semantic_index,
    search_semantic_index,
    write_semantic_index,
)


def run(args: argparse.Namespace) -> int:
    ctx = open_repository(
        "search",
        args.path,
        safe_mode_override=args.safe_mode,
        source_roots_override=args.source_roots,
        json_output=args.json_output,
    )
    if ctx is None:
        return 1
    config = ctx.config
    query: str = args.query
    top_k: int = args.top_k if args.top_k is not None else config.search.top_k
    index_path = ctx.output_path(config.output.semantic_index)

    ctx.progress(1, 2, "Loading semantic index")
    with ctx.stage("load_or_build_semantic_index"):
        cached_index = (
            load_semantic_index(index_path)
            if not args.refresh and not ctx.safe_mode and index_path.exists()
            else None
        )
        semantic_index = build_semantic_index(
            ctx.repo_root,
            dimensions=config.search.dimensions,
            embedding_model=config.search.embedding_model,
            excluded_dirs=config.excluded_dirs,
            max_workers=config.performance.max_workers,
            source_roots=config.source_roots,
            cached_index=cached_index,
        )
        if semantic_index is not cached_index:
            if not ctx.safe_mode:
                write_semantic_index(semantic_index, index_path)
            if not ctx.json_output:
                print(
                    f"Built semantic index with {semantic_index.chunk_count} chunks"
                    + (" in memory." if ctx.safe_mode else f" at {index_path}")
                )

    ctx.progress(2, 2, "Executing semantic query")
    with ctx.stage("search_semantic_index"):
        hits = search_semantic_index(semantic_index, query, top_k=top_k)
    if ctx.safe_mode:
        hits = anonymize_hits(hits, semantic_index)
        query = "[REDACTED_QUERY]"

    if ctx.json_output:
        results = [
            {
                "rank": rank,
                "score": round(hit.score, 4),
                "kind": hit.chunk.kind,
                "module_path": hit.chunk.module_path,
                "symbol": hit.chunk.symbol,
                "path": hit.chunk.path,
                "start_line": hit.chunk.start_line,
                "end_line": hit.chunk.end_line,
            }
            for rank, hit in enumerate(hits, start=1)
        ]
        ctx.print_json({"query": query, "top_k": top_k, "results": results})
        ctx.summary()
        return 0

    print(f"Top {top_k} results for query: {query!r}")
    if not hits:
        print("No semantic matches found.")
        ctx.summary()
        return 0

    rows = [
        [
            str(rank),
            f"{hit.score:.3f}",
            hit.chunk.kind,
            hit.chunk.module_path or "-",
            hit.chunk.symbol or "-",
            f"{hit.chunk.path}:{hit.chunk.start_line}",
        ]
        for rank, hit in enumerate(hits, start=1)
    ]
    print(
        format_table(headers=["Rank", "Score", "Kind", "Module", "Symbol", "Location"], rows=rows)
    )
    ctx.summary()
    return 0
