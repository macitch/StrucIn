"""Entry point for the ``strucin`` command.

Argument parsing lives in :mod:`strucin.cli.parser`, shared repository setup in
:mod:`strucin.cli.context`, and each command in :mod:`strucin.cli.commands`.
"""

from __future__ import annotations

import logging
import os
import sys
import traceback
from contextlib import suppress

from strucin.cli.parser import build_parser
from strucin.cli.ui import print_error
from strucin.exceptions import StrucInError

__all__ = ["build_parser", "main"]


def _discard_stdout() -> None:
    """Point stdout at devnull so the interpreter's final flush cannot fail again."""
    with suppress(OSError, ValueError):
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(format="%(message)s", level=logging.WARNING)
    parser = build_parser()
    args = parser.parse_args(argv)

    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0

    try:
        exit_code = int(handler(args))
        sys.stdout.flush()  # surface a closed pipe here rather than at interpreter exit
        return exit_code
    except KeyboardInterrupt:
        print_error("Interrupted.")
        return 130
    except BrokenPipeError:  # the reader went away, as with `strucin ... | head`
        _discard_stdout()
        return 1
    except (StrucInError, PermissionError, FileNotFoundError, ValueError) as exc:
        print_error(str(exc))
        return 1
    except Exception as exc:  # pragma: no cover - defensive fallback
        print_error(f"Unexpected failure: {exc}")
        traceback.print_exc()
        return 1
