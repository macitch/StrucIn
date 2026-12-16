# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.1] - 2026-12-16

### Fixed

- Write the semantic index atomically, so an interrupted write no longer leaves a truncated index.
- Exit cleanly on Ctrl+C (status 130) and, on Linux and macOS, when output is piped to a command that closes early, instead of printing a traceback.
- The complexity pre-commit hook uses `[report] complexity_threshold` unless `--threshold` is given; the shipped hook no longer pins 15.
- `diff` honours `safe_mode` from the configuration around the working directory or the compared snapshots.

### Security

- The local dashboard server serves only the dashboard files, and on loopback rejects foreign `Host` headers, which blocks DNS-rebinding reads of the dashboard data.

### Documentation

- Install instructions and the security policy now point to the PyPI release.
- The security policy describes how `diff` picks up safe mode and what the dashboard server serves.

## [0.2.0] - 2026-12-13

### Changed

- **Breaking:** `.strucin.toml` now fails closed. Invalid TOML, unknown top-level sections, unknown `[security]` keys, and non-boolean `safe_mode` values raise a configuration error instead of silently falling back to defaults, which could disable safe mode.
- **Breaking:** imports under `if TYPE_CHECKING:` are no longer dependency edges, so cycles that exist only for type checkers are not reported. Fan-in and fan-out counts change accordingly.
- `search --top-k` now defaults to `[search] top_k` from `.strucin.toml` and rejects values below 1; previously the configured value was ignored.
- `explain` sends the LLM a JSON summary ranked by how connected and complex each module is, rather than the alphabetically first modules cut off mid-JSON.
- Provider calls use a 300-second timeout with two retries, and incomplete responses (token limit, refusal, content filter) fall back to the template.
- The CLI is split into per-command modules (`strucin.cli.commands`) with a shared command context; output is unchanged.

### Added

- CI runs the test suite on Linux, macOS, and Windows across Python 3.11–3.13.
- Dependabot keeps GitHub Actions up to date; every workflow action is pinned to a commit SHA.
- `publish.yml` verifies the release tag against the package version, runs lint, type checks and tests, builds the package and smoke-tests the wheel before the PyPI upload job runs.

### Fixed

- Treat a Windows symlink loop as an unreadable file instead of crashing `scan` and `analyze`, retry atomic cache replacement when Windows denies a busy target, and recognise POSIX-style absolute output paths in config on Windows.
- Parse files with a UTF-8 BOM or a PEP 263 encoding declaration instead of treating them as syntax errors.
- Stop reporting a module as depending on itself when an unresolved submodule falls back to its package.
- Warn about files that cannot be parsed, and do not cache their empty results.
- Send each process-pool worker only its own cache entry, instead of the whole cache once per file.
- Invalidate cached narrations when any analysed file changes, not only those within the first 12,000 characters.
- Do not cache a template produced because the LLM call failed under the LLM's cache key.
- Print paths and messages containing `[...]` literally instead of crashing with a Rich `MarkupError`.
- The GitHub Action no longer fails on pull requests from forks when it cannot post its comment, reads every page of comments, and only updates a comment a bot posted.
- Ship test fixtures in the sdist so the test suite passes from a source distribution.
- Use the SPDX `license = "MIT"` metadata form ahead of setuptools removing the table form.
- Stop lifecycle cleanup from deleting the Markdown report and narration (`docs/REPORT.md`, `docs/EXPLAIN.md`) after the retention period; cleanup now only removes generated JSON outputs and caches.
- Include CLI commands and the module entry point in coverage, with regression tests for startup, invalid inputs, empty search results, and dashboard server shutdown.
- Correct complexity scores for boolean operators, match cases/guards, comprehensions, assertions, and exception handlers; document the rules and invalidate analysis caches computed with the previous rules.
- Create dependency-graph and narration-metadata parent directories before writing either command's output artifacts, supporting independent nested output paths.
- Include added and removed modules in diff LOC totals and changed-file counts, counting each affected module once.
- Reject search queries whose embedding model differs from the index, even when vector dimensions match, with instructions to restore the model or rebuild with hashing.
- Recover from unreadable or invalid analysis/narration caches, validate cached entries, and replace cache files atomically; narration refresh bypasses old cache reads.
- Refresh semantic indexes when indexed files or embedding settings change, and add `search --refresh` for forced rebuilds.
- Keep `--json` stdout parseable by routing progress and timing summaries to stderr.
- Resolve Python import names from source roots and packaging metadata so src layouts produce correct dependency graphs and cycle checks.
- Use fresh analysis for every GitHub Action command and cycle gate, honor configured output paths, and preserve reports when strict cycle checks fail.

### Security

- Redact more secret forms before building LLM context: prefixed names (`db_password`, `ACCESS_TOKEN`, `client_secret`, `SECRET_KEY`), quoted JSON keys, `Authorization`/`Bearer` values, credentials in any URL scheme, JWTs, and Anthropic, OpenAI, Google, Stripe, GitHub fine-grained and AWS session keys.
- Raise security minimums for Pygments, setuptools, PyTorch, and pytest; audit resolved base, optional AI, development, and build dependencies in CI, including explicit direct minimum versions. Neural embedding extras now require PyTorch 2.13+ (Apple Silicon/macOS 14+ for macOS wheels).
- Confine configured artifacts, automatic caches, and cleanup to the selected output directory.
- Apply safe mode across generated artifacts, search results, dashboards, LLM context, and caches.
- Skip external, broken, looping, and non-regular source/document links; revalidate reads and rebuild older search indexes under the new file policy.

### Documentation

- Update the README for the split CLI modules, the complete configuration sections, explain provider behaviour, the Action's fork handling, and the CI matrix.
- Align installation, validation, lifecycle cleanup, provider/model behavior, and security documentation with the current source checkout; correct the scaffolded narration-metadata example.
- Correct README quickstart paths for `explain` and `web`, and include the required development and narration dependencies in setup examples.

## [0.1.0] - 2025-02-25

### Added
- Repository indexing with module mapping and file metadata
- Static AST analysis (imports, classes, functions, docstrings, cyclomatic complexity)
- Dependency graph and cycle detection
- Architecture report (`REPORT.md`) generation
- Semantic code/document search with hashing fallback and sentence-transformers support
- Architecture narration (`EXPLAIN.md`) via Anthropic/OpenAI or template fallback
- LLM output caching with SHA-256 cache keys and `--refresh` flag
- Secret redaction before sending any content to LLMs
- Interactive web dashboard for dependency exploration
- CLI with `scan`, `analyze`, `report`, `embed`, `search`, `explain`, `web` subcommands
- Config file support (`.strucin.toml`) for model selection and search tuning
- GitHub Actions CI: lint (ruff), typecheck (mypy), test matrix (Python 3.11, 3.12)
- 90%+ test coverage with mock-based tests for LLM and embedding code paths
