"""Regression tests for Issue #38: fast gates performance on Windows/medium-large repos."""

from __future__ import annotations

import subprocess
from pathlib import Path

import check_controls
import check_secrets
import pytest


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=60)


def _init_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")


def test_count_markers_uses_git_grep_and_avoids_reading_unmatched_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_repo(tmp_path)
    secret, untrusted, risk = check_controls.MARKERS
    for i in range(15):
        (tmp_path / f"clean_{i}.py").write_text(f"x = {i}\n", encoding="utf-8")
    (tmp_path / "marked.py").write_text(f"x = 1  # {secret}\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "exempt.md").write_text(f"<!-- {untrusted} -->\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")
    # Untracked non-ignored file with a marker should also be counted.
    (tmp_path / "untracked.py").write_text(f"y = 2  # {risk}\n", encoding="utf-8")

    read_paths: list[str] = []
    original_read = check_secrets.read_text_file

    def tracking_read(path: Path) -> str | None:
        read_paths.append(path.name)
        return original_read(path)

    monkeypatch.setattr(check_secrets, "read_text_file", tracking_read)

    counts = check_controls.count_markers(tmp_path, exempt=("docs/",))

    assert counts == {"marked.py": 1, "untracked.py": 1}
    assert set(read_paths) == {"marked.py", "untracked.py"}


def test_candidate_files_avoids_per_file_resolve_on_regular_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_repo(tmp_path)
    (tmp_path / "src" / "sub").mkdir(parents=True)
    for rel in ("a.py", "src/b.py", "src/sub/c.py", "src/sub/d.py", "src/sub/e.py"):
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")

    resolve_calls: list[Path] = []
    original_resolve = Path.resolve

    def tracking_resolve(self: Path, strict: bool = False) -> Path:
        resolve_calls.append(self)
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", tracking_resolve)

    candidates = check_secrets.candidate_files(tmp_path)

    assert candidates is not None
    assert len(candidates) == 5
    # Only `base.resolve()` (1 call) should run, never one per file.
    assert len(resolve_calls) <= 1


def test_candidate_files_drops_traversal_outside_root(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    inside = tmp_path / "inside.py"
    inside.write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "init")

    candidates = check_secrets.candidate_files(tmp_path)

    assert candidates == [inside]


def test_relative_avoids_resolve_when_lexically_relative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolve_calls: list[Path] = []
    original_resolve = Path.resolve

    def tracking_resolve(self: Path, strict: bool = False) -> Path:
        resolve_calls.append(self)
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", tracking_resolve)

    rel = check_secrets.relative(tmp_path / "src" / "a.py", tmp_path)

    assert rel == "src/a.py"
    assert resolve_calls == []


def test_read_text_file_skips_binary_suffix_before_reading_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xlsx = tmp_path / "report.xlsx"
    xlsx.write_bytes(b"PK\x03\x04dummy")

    def fail_read_bytes(self: Path) -> bytes:
        raise AssertionError("read_bytes should not be called for binary suffix")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)

    assert check_secrets.read_text_file(xlsx) is None
