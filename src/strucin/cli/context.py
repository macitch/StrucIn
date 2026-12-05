"""Shared setup, output and timing for repository commands."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import perf_counter

from strucin.cli.ui import format_table, print_error, print_progress
from strucin.core.artifacts import resolve_artifact_path
from strucin.core.config import StrucInConfig, load_config
from strucin.core.lifecycle import cleanup_stale_artifacts
from strucin.core.privacy import REDACTED_REPOSITORY
from strucin.utils.logging import CommandTiming, emit_structured_log


@dataclass
class CommandContext:
    """A validated repository, its effective configuration, and per-run bookkeeping."""

    command: str
    repo_root: Path
    config: StrucInConfig
    json_output: bool = False
    timings: list[CommandTiming] = field(default_factory=list)

    @property
    def safe_mode(self) -> bool:
        return self.config.security.safe_mode

    def display(self, value: object) -> str:
        """Render a path or identifier for the terminal, hiding it in safe mode."""
        return "[REDACTED]" if self.safe_mode else str(value)

    def output_path(self, configured: str) -> Path:
        """Resolve a configured artifact path inside the repository and create its parent."""
        path = resolve_artifact_path(self.repo_root, configured)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def progress(self, step: int, total: int, message: str) -> None:
        # In --json mode stdout must hold exactly one JSON document.
        print_progress(step, total, message, stderr=self.json_output)

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Time the enclosed block and record it for the command summary."""
        started = perf_counter()
        try:
            yield
        finally:
            duration_ms = (perf_counter() - started) * 1000.0
            self.timings.append(CommandTiming(stage=name, duration_ms=duration_ms))

    def print_json(self, payload: dict[str, object]) -> None:
        print(json.dumps(payload, indent=2))

    def summary(self, extra_fields: dict[str, object] | None = None) -> None:
        """Print the timing table (if enabled) and emit the structured log line."""
        if not self.timings:
            return
        total_ms = sum(item.duration_ms for item in self.timings)
        bottleneck = max(self.timings, key=lambda item: item.duration_ms)
        if self.config.observability.timing_enabled:
            print(
                format_table(
                    headers=["Timing", "Value"],
                    rows=[
                        ["Total (ms)", f"{total_ms:.2f}"],
                        ["Bottleneck", f"{bottleneck.stage} ({bottleneck.duration_ms:.2f} ms)"],
                    ],
                ),
                file=sys.stderr if self.json_output else sys.stdout,
            )

        payload: dict[str, object] = {
            "command": self.command,
            "repo_root": REDACTED_REPOSITORY if self.safe_mode else str(self.repo_root),
            "total_ms": round(total_ms, 3),
            "bottleneck_stage": bottleneck.stage,
            "bottleneck_ms": round(bottleneck.duration_ms, 3),
            "timings": {item.stage: round(item.duration_ms, 3) for item in self.timings},
        }
        if extra_fields:
            payload.update(extra_fields)
        emit_structured_log(
            self.config.observability.structured_logging, "command_completed", **payload
        )


def validate_repo_path(target_path: Path) -> bool:
    if not target_path.exists():
        print_error(f"Path does not exist: {target_path}")
        return False
    if not target_path.is_dir():
        print_error(f"Path is not a directory: {target_path}")
        return False
    return True


def resolve_config(
    target_path: Path,
    safe_mode_override: bool | None = None,
    source_roots_override: Sequence[str] | None = None,
) -> StrucInConfig:
    """Load ``.strucin.toml`` and apply command-line overrides."""
    config = load_config(target_path)
    safe_mode = config.security.safe_mode if safe_mode_override is None else safe_mode_override
    return replace(
        config,
        security=replace(config.security, safe_mode=safe_mode),
        source_roots=tuple(source_roots_override)
        if source_roots_override is not None
        else config.source_roots,
    )


def open_repository(
    command: str,
    path: Path,
    *,
    safe_mode_override: bool | None = None,
    source_roots_override: Sequence[str] | None = None,
    json_output: bool = False,
) -> CommandContext | None:
    """Validate *path*, resolve its configuration and run lifecycle cleanup.

    Returns ``None`` after printing an error when *path* is not a directory.
    """
    target_path = path.resolve()
    if not validate_repo_path(target_path):
        return None
    config = resolve_config(target_path, safe_mode_override, source_roots_override)
    cleanup_stale_artifacts(
        repo_root=target_path,
        artifact_filenames=config.output.machine_artifacts(),
        cache_retention_days=config.lifecycle.cache_retention_days,
    )
    return CommandContext(
        command=command, repo_root=target_path, config=config, json_output=json_output
    )
