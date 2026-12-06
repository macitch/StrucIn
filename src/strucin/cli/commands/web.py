"""``strucin web``: build the dashboard and optionally serve it locally."""

from __future__ import annotations

import argparse

from strucin.cli.context import open_repository, validate_repo_path
from strucin.core.artifacts import resolve_artifact_path
from strucin.web.dashboard import build_dashboard, serve_dashboard


def run(args: argparse.Namespace) -> int:
    # Report a bad path before a bad port, and both before touching any files.
    if not validate_repo_path(args.path.resolve()):
        return 1
    port: int = args.port
    if port <= 0 or port > 65535:
        raise ValueError(f"Port out of range: {port}")

    ctx = open_repository(
        "web",
        args.path,
        safe_mode_override=args.safe_mode,
        source_roots_override=args.source_roots,
    )
    if ctx is None:
        return 1
    config = ctx.config
    output_dir = (
        args.out.resolve()
        if args.out is not None
        else resolve_artifact_path(ctx.repo_root, ".strucin_web")
    )

    ctx.progress(1, 2, "Building web dashboard artifacts")
    with ctx.stage("build_dashboard"):
        html_path = build_dashboard(
            ctx.repo_root,
            output_dir,
            excluded_dirs=config.excluded_dirs,
            max_workers=config.performance.max_workers,
            source_roots=config.source_roots,
            executor=config.performance.executor,
            safe_mode=ctx.safe_mode,
        )
    ctx.progress(2, 2, "Dashboard build complete")
    print(f"Dashboard generated at {ctx.display(html_path)}")

    if not args.serve:
        print("Tip: run with --serve to start a local server.")
        ctx.summary({"served": False})
        return 0

    server = serve_dashboard(output_dir, host=args.host, port=port)
    url = f"http://{args.host}:{port}/index.html"
    print(f"Serving dashboard at {url}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        server.server_close()
    ctx.summary({"served": True})
    return 0
