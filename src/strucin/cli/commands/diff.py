"""``strucin diff``: compare two ``analysis.json`` snapshots."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from pathlib import Path

from strucin.cli.ui import print_error
from strucin.core.config import load_config
from strucin.core.diff import diff_analyses, render_diff_json, render_diff_markdown
from strucin.core.privacy import anonymize_diff


def _config_enables_safe_mode(directories: Iterable[Path]) -> bool:
    """Whether the nearest ``.strucin.toml`` above any directory turns safe mode on.

    ``diff`` takes two files rather than a repository, so it consults the
    configuration around the working directory and around each snapshot.
    """
    for directory in directories:
        for candidate in (directory, *directory.parents):
            if (candidate / ".strucin.toml").is_file():
                if load_config(candidate).security.safe_mode:
                    return True
                break
    return False


def run(args: argparse.Namespace) -> int:
    before_path = args.before.resolve()
    after_path = args.after.resolve()
    for path in (before_path, after_path):
        if not path.exists():
            print_error(f"File does not exist: {path}")
            return 1

    result = diff_analyses(before_path, after_path)
    safe_mode = args.safe_mode
    if safe_mode is None:
        safe_mode = _config_enables_safe_mode((Path.cwd(), before_path.parent, after_path.parent))
    if safe_mode:
        result = anonymize_diff(result)
    print(render_diff_json(result) if args.json_output else render_diff_markdown(result))
    return 0
