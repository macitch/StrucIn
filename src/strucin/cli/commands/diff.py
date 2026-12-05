"""``strucin diff``: compare two ``analysis.json`` snapshots."""

from __future__ import annotations

import argparse

from strucin.cli.ui import print_error
from strucin.core.diff import diff_analyses, render_diff_json, render_diff_markdown
from strucin.core.privacy import anonymize_diff


def run(args: argparse.Namespace) -> int:
    before_path = args.before.resolve()
    after_path = args.after.resolve()
    for path in (before_path, after_path):
        if not path.exists():
            print_error(f"File does not exist: {path}")
            return 1

    result = diff_analyses(before_path, after_path)
    if args.safe_mode:
        result = anonymize_diff(result)
    print(render_diff_json(result) if args.json_output else render_diff_markdown(result))
    return 0
