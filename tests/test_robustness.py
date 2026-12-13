"""0.2.1: atomic index writes, clean interrupts, config-aware hooks and diff, local server."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from strucin.cli.commands import diff as diff_command
from strucin.cli.hooks import main_complexity
from strucin.cli.main import main
from strucin.core.analyzer import analyze_repository, write_analysis
from strucin.core.semantic import build_semantic_index, load_semantic_index, write_semantic_index
from strucin.web.dashboard import start_dashboard_server

BRANCHY = "def f(x):\n    if x:\n        return 1\n    if not x:\n        return 2\n"


# --- semantic index --------------------------------------------------------


def test_failed_index_write_keeps_previous_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "mod.py").write_text("def hello():\n    pass\n", encoding="utf-8")
    index = build_semantic_index(tmp_path, embedding_model="hashing-v1")
    target = tmp_path / "semantic_index.json"
    write_semantic_index(index, target)

    def fail_midway(payload: object, file: object, **kwargs: object) -> None:
        file.write('{"partial":')  # type: ignore[attr-defined]  # file object
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", fail_midway)
    with pytest.raises(OSError, match="disk full"):
        write_semantic_index(index, target)
    assert load_semantic_index(target).chunk_count == index.chunk_count


# --- interrupts and pipes --------------------------------------------------


def test_ctrl_c_exits_130_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(args: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(diff_command, "run", interrupt)
    assert main(["diff", "a.json", "b.json"]) == 130
    captured = capsys.readouterr()
    assert "Interrupted" in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.skipif(sys.platform == "win32", reason="Windows reports a closed pipe as EINVAL")
def test_closed_stdout_pipe_exits_quietly(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "repo")
    read_end, write_end = os.pipe()
    os.close(read_end)  # the reader has gone away, as with `strucin ... | head`
    try:
        result = subprocess.run(
            [sys.executable, "-m", "strucin.cli", "diff", str(snapshot), str(snapshot)],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
        )
    finally:
        os.close(write_end)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Exception ignored" not in result.stderr


# --- complexity hook -------------------------------------------------------


def _branchy_repo(root: Path, threshold: int) -> Path:
    (root / "mod.py").write_text(BRANCHY, encoding="utf-8")  # complexity 3
    (root / ".strucin.toml").write_text(
        f"[report]\ncomplexity_threshold = {threshold}\n", encoding="utf-8"
    )
    return root


def test_complexity_hook_uses_configured_threshold(tmp_path: Path) -> None:
    assert main_complexity([str(_branchy_repo(tmp_path, 2))]) == 1


def test_complexity_hook_flag_overrides_config(tmp_path: Path) -> None:
    assert main_complexity([str(_branchy_repo(tmp_path, 2)), "--threshold", "10"]) == 0


def test_shipped_hook_does_not_pin_a_threshold() -> None:
    hooks = (Path(__file__).parents[1] / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    assert "--threshold" not in hooks


# --- diff safe mode --------------------------------------------------------


def _snapshot(root: Path) -> Path:
    root.mkdir()
    (root / "secretmodule.py").write_text("x = 1\n", encoding="utf-8")
    analysis = analyze_repository(root, use_cache=False)
    before = root / "analysis.json"
    write_analysis(analysis, before, root / "graph.json")
    return before


def _diff_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], config_dir: str, *flags: str
) -> str:
    before = _snapshot(tmp_path / "repo")
    empty = tmp_path / "empty"
    empty.mkdir()
    analysis = analyze_repository(empty, use_cache=False)
    after = tmp_path / "after.json"
    write_analysis(analysis, after, tmp_path / "after-graph.json")
    (tmp_path / config_dir / ".strucin.toml").write_text(
        "[security]\nsafe_mode = true\n", encoding="utf-8"
    )
    capsys.readouterr()
    assert main(["diff", str(before), str(after), *flags]) == 0
    return capsys.readouterr().out


@pytest.mark.parametrize("config_dir", ["repo", "."])
def test_diff_honours_safe_mode_from_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], config_dir: str
) -> None:
    assert "secretmodule" not in _diff_output(tmp_path, capsys, config_dir)


def test_diff_honours_safe_mode_from_working_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    assert "secretmodule" not in _diff_output(tmp_path, capsys, "work")


def test_diff_no_safe_mode_overrides_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "secretmodule" in _diff_output(tmp_path, capsys, "repo", "--no-safe-mode")


# --- dashboard server ------------------------------------------------------


@pytest.fixture
def served(tmp_path: Path):  # type: ignore[no-untyped-def]  # yields (request function)
    for name in ("index.html", "app.js", "styles.css", "data.json"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    (tmp_path / "private.txt").write_text("private", encoding="utf-8")
    server = start_dashboard_server(tmp_path, "127.0.0.1", 0)
    port = server.server_address[1]

    def get(path: str, host: str | None = None) -> tuple[int, str]:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", path, headers={"Host": host or f"127.0.0.1:{port}"})
        response = connection.getresponse()
        body = response.read().decode("utf-8", errors="replace")
        connection.close()
        return response.status, body

    yield get
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("path", ["/", "/index.html", "/app.js", "/styles.css", "/data.json?v=1"])
def test_server_serves_dashboard_files(served, path: str) -> None:  # type: ignore[no-untyped-def]
    assert served(path)[0] == 200


@pytest.mark.parametrize("path", ["/private.txt", "/../private.txt", "/%2e%2e/etc/passwd", "/sub/"])
def test_server_refuses_everything_else(served, path: str) -> None:  # type: ignore[no-untyped-def]
    status, body = served(path)
    assert status == 404
    assert "private" not in body.lower().replace("private.txt", "")


@pytest.mark.parametrize("host", ["localhost:1", "127.0.0.1", "[::1]:8765"])
def test_server_accepts_loopback_host_names(served, host: str) -> None:  # type: ignore[no-untyped-def]
    assert served("/data.json", host)[0] == 200


def test_server_rejects_foreign_host_header(served) -> None:  # type: ignore[no-untyped-def]
    # A web page that rebinds its own domain to 127.0.0.1 sends that domain as Host.
    status, body = served("/data.json", "attacker.example:8765")
    assert status == 403
    assert "data.json" not in body
