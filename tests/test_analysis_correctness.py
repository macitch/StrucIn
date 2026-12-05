"""Regression tests for analysis results that used to be silently wrong."""

from __future__ import annotations

import inspect
import logging
from pathlib import Path

import pytest

from strucin.core import analyzer
from strucin.core.analyzer import analyze_repository


def _package(root: Path, files: dict[str, bytes | str]) -> Path:
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
    for name, content in files.items():
        target = root / "pkg" / name
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return root


def _edges(root: Path) -> set[tuple[str, str]]:
    result = analyze_repository(root, max_workers=1, use_cache=False)
    return {(edge.source, edge.target) for edge in result.dependency_graph_edges}


def test_utf8_bom_file_is_parsed(tmp_path: Path) -> None:
    _package(tmp_path, {"bom.py": b"\xef\xbb\xbfimport pkg.a\nif True:\n    pass\n"})
    result = analyze_repository(tmp_path, max_workers=1, use_cache=False)
    bom = next(f for f in result.files if f.module_path == "pkg.bom")
    assert ("pkg.bom", "pkg.a") in _edges(tmp_path)
    assert bom.cyclomatic_complexity == 2


def test_pep263_encoding_declaration_is_honoured(tmp_path: Path) -> None:
    source = '# -*- coding: latin-1 -*-\n"""Caf\xe9 helpers."""\nimport pkg.a\n'.encode("latin-1")
    _package(tmp_path, {"legacy.py": source})
    result = analyze_repository(tmp_path, max_workers=1, use_cache=False)
    legacy = next(f for f in result.files if f.module_path == "pkg.legacy")
    assert legacy.docstring == "Caf\xe9 helpers."
    assert ("pkg.legacy", "pkg.a") in _edges(tmp_path)


@pytest.mark.parametrize(
    "guard",
    [
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n",
        "import typing\nif typing.TYPE_CHECKING:\n",
    ],
)
def test_type_checking_imports_are_not_runtime_edges(tmp_path: Path, guard: str) -> None:
    _package(
        tmp_path,
        {
            "c.py": guard + "    from pkg import d\n",
            "d.py": "import pkg.c\n",
        },
    )
    result = analyze_repository(tmp_path, max_workers=1, use_cache=False)
    edges = {(edge.source, edge.target) for edge in result.dependency_graph_edges}
    assert ("pkg.d", "pkg.c") in edges
    assert ("pkg.c", "pkg.d") not in edges
    assert result.cycles == []


def test_else_branch_of_type_checking_guard_is_a_runtime_edge(tmp_path: Path) -> None:
    _package(
        tmp_path,
        {
            "c.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    pass\nelse:\n    import pkg.a\n"
            )
        },
    )
    assert ("pkg.c", "pkg.a") in _edges(tmp_path)


def test_missing_submodule_does_not_create_self_cycle(tmp_path: Path) -> None:
    _package(tmp_path, {})
    (tmp_path / "pkg" / "__init__.py").write_text(
        "from .version import __version__\n", encoding="utf-8"
    )
    result = analyze_repository(tmp_path, max_workers=1, use_cache=False)
    assert all(edge.source != edge.target for edge in result.dependency_graph_edges)
    assert result.cycles == []


def test_unparseable_file_is_reported_and_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _package(tmp_path, {"broken.py": "def broken(:\n"})
    with caplog.at_level(logging.WARNING, logger="strucin.core.analyzer"):
        analyze_repository(tmp_path, max_workers=1)
    assert any("pkg/broken.py" in record.getMessage() for record in caplog.records)

    original_parse = analyzer._analyze_single_file
    parsed: list[str] = []

    def record_parse(metadata, source):  # type: ignore[no-untyped-def]
        parsed.append(metadata.path)
        return original_parse(metadata, source)

    monkeypatch.setattr(analyzer, "_analyze_single_file", record_parse)
    analyze_repository(tmp_path, max_workers=1)
    assert parsed == ["pkg/broken.py"]


def test_process_executor_matches_thread_executor_with_warm_cache(tmp_path: Path) -> None:
    _package(tmp_path, {"b.py": "import pkg.a\n", "c.py": "from pkg import b\n"})
    analyze_repository(tmp_path, max_workers=2, executor="thread")
    threaded = analyze_repository(tmp_path, max_workers=2, executor="thread")
    processed = analyze_repository(tmp_path, max_workers=2, executor="process")
    assert processed.files == threaded.files
    assert processed.dependency_graph_edges == threaded.dependency_graph_edges


def test_workers_receive_only_their_own_cache_entry() -> None:
    """Process workers must not be sent the whole cache once per file."""
    parameters = inspect.signature(analyzer._analyze_file_with_cache).parameters
    assert "cache_entries" not in parameters
    assert "cached_entry" in parameters
