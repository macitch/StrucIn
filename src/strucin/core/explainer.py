from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from dataclasses import replace as dc_replace
from datetime import UTC, datetime
from pathlib import Path

from strucin.core.analyzer import AnalysisResult, FileAnalysis, analyze_repository
from strucin.core.artifacts import build_artifact_metadata, resolve_artifact_path
from strucin.core.cache_io import read_cache_json, write_cache_json
from strucin.core.config import LLMConfig
from strucin.core.privacy import anonymize_analysis, redact_identifiers

_logger = logging.getLogger(__name__)

#: Bump when the explain cache schema or key format changes to force re-generation.
CACHE_VERSION = "3"

MAX_CONTEXT_CHARS = 12_000
MAX_CONTEXT_CYCLES = 20
#: Per-request timeout for provider calls. The SDK default is 10 minutes, retried twice.
LLM_TIMEOUT_SECONDS = 300.0
LLM_MAX_RETRIES = 2
LLM_MAX_TOKENS = 16_000
MAX_SUMMARY_FILES = 8
MAX_ONBOARDING_STEPS = 8

_REDACTED = "[REDACTED_SECRET]"

# Names that end in a credential word: password, db_password, ACCESS_TOKEN, client_secret,
# SECRET_KEY, "api_key". Anchoring on the end of the name keeps "tokenizer" or "author" intact.
_CREDENTIAL_NAME = (
    r"[A-Za-z0-9_.-]*?"
    r"(?:password|passwd|pwd|passphrase|secret|secret[_-]?key|token|api[_-]?key"
    r"|access[_-]?key|private[_-]?key|credentials?)"
)

#: (pattern, replacement) pairs, applied in order. Specific token formats run before the
#: generic ``name = value`` rule so a known key is masked even without a telling name.
SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
            flags=re.MULTILINE,
        ),
        _REDACTED,
    ),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), _REDACTED),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"), _REDACTED),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), _REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), _REDACTED),  # Anthropic and OpenAI keys
    (re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}"), _REDACTED),  # Stripe keys
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), _REDACTED),  # Google API keys
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), _REDACTED),
    # Credentials embedded in any URL scheme: postgres://user:pw@host, https://user:pw@host.
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s@]+:)[^@\s/]+(@)"), rf"\1{_REDACTED}\2"),
    (
        re.compile(r"(?i)\b(authorization['\"]?\s*[:=]\s*)(?:(['\"])[^'\"\n]*\2|[^\n]+)"),
        rf"\1{_REDACTED}",
    ),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), rf"\1{_REDACTED}"),
    (
        re.compile(
            rf"(?i)(\b{_CREDENTIAL_NAME}['\"]?\s*[:=]\s*)(?:(['\"])[^'\"\n]*\2|[^\s'\",;]+)"
        ),
        rf"\1{_REDACTED}",
    ),
]


def _redact_text(text: str) -> str:
    redacted = text
    for pattern, replacement in SECRET_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


@dataclass(frozen=True)
class ExplainOutput:
    repo_root: str
    generated_at: str
    cache_key: str
    content: str


def redact_analysis(analysis: AnalysisResult) -> AnalysisResult:
    """Return a copy of *analysis* with secrets redacted from all docstrings.

    Only ``docstring`` fields are modified; module names, paths, metrics, and
    dependency edges are intentionally preserved so the structural analysis
    remains accurate.  Uses :func:`dataclasses.replace` so new fields added
    to :class:`FileAnalysis` are automatically carried through.
    """
    redacted_files = [
        dc_replace(
            file_info,
            docstring=_redact_text(file_info.docstring) if file_info.docstring else None,
            classes=[
                dc_replace(item, docstring=_redact_text(item.docstring)) if item.docstring else item
                for item in file_info.classes
            ],
            functions=[
                dc_replace(item, docstring=_redact_text(item.docstring)) if item.docstring else item
                for item in file_info.functions
            ],
        )
        for file_info in analysis.files
    ]
    return dc_replace(analysis, files=redacted_files)


def _context_entry(file_info: FileAnalysis) -> dict[str, object]:
    return {
        "module_path": file_info.module_path,
        "path": file_info.path,
        "loc": file_info.loc,
        "fan_in": file_info.fan_in,
        "fan_out": file_info.fan_out,
        "complexity": file_info.cyclomatic_complexity,
        "docstring": file_info.docstring,
    }


def _limited_context(analysis: AnalysisResult) -> str:
    """Return a JSON summary for the LLM that always parses and fits the budget.

    Files are ranked by how connected and complex they are, so on a large
    repository the LLM sees the architectural hubs rather than whichever modules
    sort first alphabetically. ``files_omitted`` says how many did not fit.
    """
    ranked = sorted(
        analysis.files,
        key=lambda f: (-(f.fan_in + f.fan_out), -f.cyclomatic_complexity, -f.loc, f.module_path),
    )
    payload: dict[str, object] = {
        "repo_root": analysis.repo_root,
        "file_count": analysis.file_count,
        "module_count": analysis.module_count,
        "cycle_count": len(analysis.cycles),
        "cycles": analysis.cycles[:MAX_CONTEXT_CYCLES],
        "files_omitted": len(ranked),
        "files": [],
    }
    budget = MAX_CONTEXT_CHARS - len(json.dumps(payload))
    chosen: list[dict[str, object]] = []
    for file_info in ranked:
        entry = _context_entry(file_info)
        size = len(json.dumps(entry)) + 2  # separator between list items
        if size > budget:
            break
        chosen.append(entry)
        budget -= size
    payload["files"] = chosen
    payload["files_omitted"] = len(ranked) - len(chosen)
    serialized = json.dumps(payload)
    while len(serialized) > MAX_CONTEXT_CHARS and chosen:
        chosen.pop()
        payload["files_omitted"] = len(ranked) - len(chosen)
        serialized = json.dumps(payload)
    if len(serialized) > MAX_CONTEXT_CHARS:
        payload["cycles"] = []
        serialized = json.dumps(payload)
    return serialized


def _cache_key_from_analysis(analysis: AnalysisResult) -> str:
    """Hash every analysed field except the timestamp.

    The key must change whenever any input to the narration changes, including
    files that do not fit in the LLM context budget.
    """
    payload = asdict(analysis)
    payload.pop("generated_at", None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _largest_files(analysis: AnalysisResult) -> list[FileAnalysis]:
    return sorted(analysis.files, key=lambda file_info: file_info.loc, reverse=True)


def _hotspots(analysis: AnalysisResult) -> list[FileAnalysis]:
    return sorted(
        analysis.files,
        key=lambda file_info: file_info.loc * file_info.fan_out,
        reverse=True,
    )


def _most_central(analysis: AnalysisResult) -> list[FileAnalysis]:
    return sorted(analysis.files, key=lambda file_info: file_info.fan_in, reverse=True)


def _render_cycle_explanations(analysis: AnalysisResult, safe_mode: bool) -> list[str]:
    lines: list[str] = []
    if not analysis.cycles:
        lines.append("- No dependency cycles were detected.")
        return lines
    for cycle in analysis.cycles:
        if safe_mode:
            lines.append("- Cycle detected between internal modules (names hidden in safe mode).")
        else:
            cycle_path = " -> ".join(f"`{node}`" for node in cycle)
            lines.append(f"- Cycle: {cycle_path}")
        lines.append(
            "  Impact: increases coupling and test setup overhead; changes ripple across modules."
        )
        lines.append(
            "  Suggested break: extract shared interfaces or move shared logic "
            "to a lower-level module."
        )
    return lines


def _render_onboarding_guide(analysis: AnalysisResult, safe_mode: bool) -> list[str]:
    guide: list[str] = []
    hotspots = _hotspots(analysis)[:3]
    central = _most_central(analysis)[:3]
    guide.append("1. Run `strucin scan <repo>` to baseline repository structure.")
    guide.append("2. Run `strucin analyze <repo>` to inspect dependencies and metrics.")
    for index, file_info in enumerate(hotspots, start=3):
        if safe_mode:
            guide.append(
                f"{index}. Review a top hotspot first "
                f"(loc={file_info.loc}, fan_out={file_info.fan_out})."
            )
        else:
            guide.append(
                f"{index}. Review hotspot `{file_info.module_path}` first "
                f"(loc={file_info.loc}, fan_out={file_info.fan_out})."
            )
    next_index = len(guide) + 1
    if central:
        if safe_mode:
            guide.append(
                f"{next_index}. Map inbound dependents around the top "
                f"{len(central)} central modules."
            )
        else:
            module_list = ", ".join(f"`{file_info.module_path}`" for file_info in central)
            guide.append(
                f"{next_index}. Map inbound dependents around central modules: {module_list}."
            )
        next_index += 1
    if analysis.cycles:
        guide.append(f"{next_index}. Resolve {len(analysis.cycles)} dependency cycle(s) early.")
    return guide[:MAX_ONBOARDING_STEPS]


_LLM_SYSTEM_PROMPT = """\
You are an expert software architect. Generate a Markdown architecture narration \
for a Python repository.

Use exactly these section headings (in this order):
# StrucIn Architecture Narration
## System Overview
## Module Summaries
### Top Hotspots
### Largest Modules
### Most Imported Modules
## Cycle Explanations
## Onboarding Guide

Focus on architectural insights and actionable advice, not just repeating metrics."""


def _detect_llm(llm_config: LLMConfig) -> tuple[str, str] | None:
    """Returns (provider, model) or None. Checks Anthropic first, then OpenAI."""
    import os

    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            import anthropic  # noqa: F401

            return ("anthropic", llm_config.anthropic_model)
        except ImportError:
            pass
    if os.environ.get("OPENAI_API_KEY"):
        try:
            import openai  # noqa: F401

            return ("openai", llm_config.openai_model)
        except ImportError:
            pass
    return None


def _call_llm(context: str, provider: str, model: str) -> str | None:
    """Call LLM API. Returns markdown string or None on any failure.

    The system prompt is passed via the provider's dedicated mechanism
    (``system=`` for Anthropic, a ``role:"system"`` message for OpenAI) rather
    than being concatenated into the user message.
    """
    user_content = f"Repository Analysis:\n{context}"
    try:
        if provider == "anthropic":
            import anthropic

            client = anthropic.Anthropic(timeout=LLM_TIMEOUT_SECONDS, max_retries=LLM_MAX_RETRIES)
            msg = client.messages.create(
                model=model,
                max_tokens=LLM_MAX_TOKENS,
                system=_LLM_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_content}],
            )
            if msg.stop_reason in {"max_tokens", "refusal"}:
                _logger.warning(
                    "LLM response incomplete (stop_reason=%s); using template.", msg.stop_reason
                )
                return None
            text = "".join(block.text for block in msg.content if block.type == "text")
            return text or None
        if provider == "openai":
            import openai

            client = openai.OpenAI(timeout=LLM_TIMEOUT_SECONDS, max_retries=LLM_MAX_RETRIES)
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": _LLM_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
            )
            choice = resp.choices[0]
            if choice.finish_reason in {"length", "content_filter"}:
                _logger.warning(
                    "LLM response incomplete (finish_reason=%s); using template.",
                    choice.finish_reason,
                )
                return None
            return choice.message.content or None
    except Exception as exc:  # noqa: BLE001 - any provider failure falls back to the template
        _logger.warning("LLM call failed (%s): %s", type(exc).__name__, exc)
        return None
    _logger.warning("Unknown LLM provider %r; skipping LLM call.", provider)
    return None


def generate_explanation(analysis: AnalysisResult, safe_mode: bool = False) -> str:
    hottest = _hotspots(analysis)[:MAX_SUMMARY_FILES]
    largest = _largest_files(analysis)[:MAX_SUMMARY_FILES]
    central = _most_central(analysis)[:MAX_SUMMARY_FILES]

    lines: list[str] = []
    lines.append("# StrucIn Architecture Narration")
    lines.append("")
    lines.append("## System Overview")
    lines.append(
        f"This repository contains **{analysis.file_count} Python files** and "
        f"**{analysis.module_count} modules** connected by "
        f"**{len(analysis.dependency_graph_edges)} internal dependencies**."
    )
    lines.append(f"Safe mode is **{'enabled' if safe_mode else 'disabled'}**.")
    if analysis.cycles:
        lines.append(
            f"There are **{len(analysis.cycles)} dependency cycle(s)** that should be prioritized."
        )
    else:
        lines.append("No dependency cycles were detected in the current graph.")
    lines.append("")

    lines.append("## Module Summaries")
    lines.append("### Top Hotspots")
    for file_info in hottest:
        score = file_info.loc * file_info.fan_out
        if safe_mode:
            lines.append(
                f"- hotspot={score}, loc={file_info.loc}, fan_out={file_info.fan_out}, "
                f"complexity={file_info.cyclomatic_complexity}"
            )
        else:
            lines.append(
                f"- `{file_info.module_path}` ({file_info.path}): "
                f"hotspot={score}, loc={file_info.loc}, fan_out={file_info.fan_out}, "
                f"complexity={file_info.cyclomatic_complexity}"
            )
            if file_info.docstring:
                preview = file_info.docstring[:80]
                lines.append(f"  docstring: {preview}")
    lines.append("")
    lines.append("### Largest Modules")
    for file_info in largest:
        if safe_mode:
            lines.append(
                f"- loc={file_info.loc}, fan_in={file_info.fan_in}, fan_out={file_info.fan_out}"
            )
        else:
            lines.append(
                f"- `{file_info.module_path}`: loc={file_info.loc}, "
                f"fan_in={file_info.fan_in}, fan_out={file_info.fan_out}"
            )
    lines.append("")
    lines.append("### Most Imported Modules")
    for file_info in central:
        if safe_mode:
            lines.append(f"- fan_in={file_info.fan_in}")
        else:
            lines.append(f"- `{file_info.module_path}`: fan_in={file_info.fan_in}")
    lines.append("")

    lines.append("## Cycle Explanations")
    lines.extend(_render_cycle_explanations(analysis, safe_mode=safe_mode))
    lines.append("")

    lines.append("## Onboarding Guide")
    lines.extend(_render_onboarding_guide(analysis, safe_mode=safe_mode))
    lines.append("")

    return "\n".join(lines)


def _load_cache(cache_path: Path) -> dict[str, dict[str, str]]:
    """Load valid narration entries, treating damaged or unreadable caches as misses."""
    parsed = read_cache_json(cache_path, kind="narration cache")
    if parsed is None or parsed.get("cache_version") != CACHE_VERSION:
        return {}
    entries = parsed.get("entries")
    if not isinstance(entries, dict):
        _logger.warning("Ignoring narration cache with invalid entries; rebuilding.")
        return {}
    valid: dict[str, dict[str, str]] = {}
    for key, entry in entries.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        content, generated_at = entry.get("content"), entry.get("generated_at")
        if not isinstance(content, str) or not isinstance(generated_at, str):
            continue
        try:
            timestamp = datetime.fromisoformat(generated_at).isoformat()
        except ValueError:
            continue
        valid[key] = {"content": content, "generated_at": timestamp}
    if len(valid) != len(entries):
        _logger.warning(
            "Ignoring %d invalid narration cache entries; recomputing.", len(entries) - len(valid)
        )
    return valid


_MAX_CACHE_ENTRIES = 50


def _write_cache(cache_path: Path, cache: dict[str, dict[str, str]]) -> None:
    if len(cache) > _MAX_CACHE_ENTRIES:
        oldest_keys = sorted(cache, key=lambda k: cache[k].get("generated_at", ""))
        for key in oldest_keys[: len(cache) - _MAX_CACHE_ENTRIES]:
            del cache[key]
    payload = {"cache_version": CACHE_VERSION, "entries": cache}
    write_cache_json(cache_path, payload)


def explain_repository(
    repo_path: Path,
    refresh: bool = False,
    safe_mode: bool = False,
    excluded_dirs: set[str] | None = None,
    max_workers: int | None = None,
    executor: str = "auto",
    llm_config: LLMConfig | None = None,
    *,
    source_roots: Sequence[str] | None = None,
) -> ExplainOutput:
    cache_name = "explain_safe_cache.json" if safe_mode else "explain_cache.json"
    cache_path = resolve_artifact_path(repo_path, f".strucin_cache/{cache_name}")
    analysis = analyze_repository(
        repo_path,
        excluded_dirs=excluded_dirs,
        max_workers=max_workers,
        executor=executor,
        use_cache=not safe_mode,
        source_roots=source_roots,
    )
    redacted = anonymize_analysis(analysis) if safe_mode else redact_analysis(analysis)
    llm_info = _detect_llm(llm_config) if llm_config is not None else None
    llm_tag = f"{llm_info[0]}:{llm_info[1]}" if llm_info else "template"
    if safe_mode:
        llm_tag = hashlib.sha256(llm_tag.encode("utf-8")).hexdigest()
    cache_key = f"safe_mode={safe_mode}:llm={llm_tag}:{_cache_key_from_analysis(redacted)}"
    cache = {} if refresh else _load_cache(cache_path)
    cached = cache.get(cache_key)
    content = None
    generated_at = datetime.now(UTC).isoformat()
    if isinstance(cached, dict) and isinstance(cached.get("content"), str):
        try:
            # Validate before copying cache metadata into a shareable artifact.
            generated_at = datetime.fromisoformat(cached["generated_at"]).isoformat()
            content = cached["content"]
        except (KeyError, TypeError, ValueError):
            pass
    if content is not None and not safe_mode:
        return ExplainOutput(
            repo_root=redacted.repo_root,
            generated_at=generated_at,
            cache_key=cache_key,
            content=content,
        )
    cacheable = True
    if content is None:
        if llm_info:
            content = _call_llm(_limited_context(redacted), llm_info[0], llm_info[1])
            # A template produced because the provider failed must not be stored under the
            # LLM's cache key, or every later run would return it until --refresh.
            cacheable = content is not None
        content = content or generate_explanation(redacted, safe_mode=safe_mode)
    if safe_mode:
        content = _redact_text(redact_identifiers(content, analysis))
        # Never carry unrelated entries or arbitrary cached metadata into a safe cache.
        cache = {}
    if cacheable:
        cache[cache_key] = {"generated_at": generated_at, "content": content}
    else:
        cache.pop(cache_key, None)
    # Always rewrite: in safe mode this also scrubs any entry that failed validation.
    try:
        _write_cache(cache_path, cache)
    except OSError as exc:
        _logger.warning(
            "Narration cache write failed (%s); continuing without cache.", type(exc).__name__
        )
    return ExplainOutput(
        repo_root=redacted.repo_root,
        generated_at=generated_at,
        cache_key=cache_key,
        content=content,
    )


def write_explanation(output: ExplainOutput, output_path: Path) -> None:
    output_path.write_text(output.content, encoding="utf-8")


def write_explain_metadata(output: ExplainOutput, output_path: Path) -> None:
    metadata = {
        "artifact_metadata": build_artifact_metadata(
            "explain_metadata",
            generated_at=output.generated_at,
        ),
        "repo_root": output.repo_root,
        "generated_at": output.generated_at,
        "cache_key": output.cache_key,
    }
    output_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
