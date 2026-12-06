"""Entry point for the ``strucin`` command.

Argument parsing lives in :mod:`strucin.cli.parser`, shared repository setup in
:mod:`strucin.cli.context`, and each command in :mod:`strucin.cli.commands`.
"""

from __future__ import annotations

import logging
import traceback

from strucin.cli.parser import build_parser
from strucin.cli.ui import print_error
from strucin.exceptions import StrucInError

__all__ = ["build_parser", "main"]


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(format="%(message)s", level=logging.WARNING)
    parser = build_parser()
    args = parser.parse_args(argv)

    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0

    try:
        return int(handler(args))
    except (StrucInError, PermissionError, FileNotFoundError, ValueError) as exc:
        print_error(str(exc))
        return 1
    except Exception as exc:  # pragma: no cover - defensive fallback
        print_error(f"Unexpected failure: {exc}")
        traceback.print_exc()
        return 1
