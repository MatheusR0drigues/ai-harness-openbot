"""Testes unitarios para o pack release-craft e o gate check_changelog.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import config
import pytest

REPO_ROOT = config.REPO_ROOT
SCRIPT_PATH = REPO_ROOT / "harness" / "packs" / "release-craft" / "scripts" / "check_changelog.py"


def _load_changelog_module() -> ModuleType:
    assert SCRIPT_PATH.is_file(), f"missing script: {SCRIPT_PATH}"
    spec = importlib.util.spec_from_file_location("check_changelog", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_changelog"] = module
    spec.loader.exec_module(module)
    return module


def test_release_craft_pack_and_skills_load_cleanly() -> None:
    pack = config.load_pack(REPO_ROOT, "release-craft")
    assert pack.name == "release-craft"
    assert pack.rules == ("rules/release-craft.md",)
    assert pack.skills == ("conventional-commits-pr", "changelog-patch-notes")
    assert len(pack.gates) == 1
    gate = pack.gates[0]
    assert gate.name == "changelog-sanity"
    assert gate.group == "stack"
    assert gate.fast is True
    assert gate.requires_glob == "CHANGELOG.md"


def test_check_changelog_passes_when_changelog_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_changelog_module()
    code = mod.main(["--repo-root", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 0
    assert "SKIPPED" in captured.out or "PASSED" in captured.out


def test_check_changelog_accepts_valid_english_and_ptbr_changelogs(tmp_path: Path) -> None:
    mod = _load_changelog_module()

    en_root = tmp_path / "en"
    en_root.mkdir()
    (en_root / "CHANGELOG.md").write_text(
        "# Changelog\n\n"
        "## [Unreleased]\n\n"
        "### Added\n\n"
        "- Support new `--dry-run` summary.\n\n"
        "## [1.2.0] - 2026-12-15\n\n"
        "### Changed\n\n"
        "- Tighten schema checks.\n\n"
        "### Security\n\n"
        "- Reject symlinks on export.\n",
        encoding="utf-8",
    )
    assert mod.main(["--repo-root", str(en_root)]) == 0

    pt_root = tmp_path / "pt"
    pt_root.mkdir()
    (pt_root / "CHANGELOG.md").write_text(
        "# Changelog\n\n"
        "## [0.6.2] - 2026-12-15\n\n"
        "### Adicionado\n\n"
        "- Novo pack `release-craft`.\n\n"
        "### Corrigido\n\n"
        "- Ajuste no parser UTF-8.\n\n"
        "### Segurança\n\n"
        "- Bloqueio de caminho fora da raiz.\n",
        encoding="utf-8",
    )
    assert mod.main(["--repo-root", str(pt_root)]) == 0


@pytest.mark.parametrize(
    ("content", "expected_msg"),
    [
        ("## [1.0.0] - 2026-12-15\n\n### Added\n\n- Item.\n", "# Changelog"),
        (
            "# Changelog\n\n## [1.0.0] - 2026-12-15\n\n### Added\n\n- One.\n\n"
            "## [1.0.0] - 2026-12-14\n\n### Fixed\n\n- Two.\n",
            "duplicate",
        ),
        (
            "# Changelog\n\n## [1.0.0] - 2026-12-15\n\n"
            "## [0.9.0] - 2026-12-01\n\n### Added\n\n- Ok.\n",
            "empty",
        ),
        (
            "# Changelog\n\n## [1.0.0] - 2026-12-15\n\n### Aleatorio\n\n- Item.\n",
            "subsection",
        ),
        (
            "# Changelog\n\n## [1.0] - 2026-12-15\n\n### Added\n\n- Item.\n",
            "version",
        ),
        (
            "# Changelog\n\n## [1.0.0] - 15/12/2026\n\n### Added\n\n- Item.\n",
            "date",
        ),
    ],
)
def test_check_changelog_rejects_invalid_changelogs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str, expected_msg: str
) -> None:
    mod = _load_changelog_module()
    (tmp_path / "CHANGELOG.md").write_text(content, encoding="utf-8")
    code = mod.main(["--repo-root", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert expected_msg.lower() in (captured.out + captured.err).lower()


def test_check_changelog_rejects_symlinked_changelog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_changelog_module()
    repo = tmp_path / "repo"
    repo.mkdir()
    link = repo / "CHANGELOG.md"
    link.write_text("# Changelog\n\n## [1.0.0] - 2026-12-15\n\n### Added\n\n- X.\n")

    def fake_is_symlink(self: Path) -> bool:
        return self == link

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    code = mod.main(["--repo-root", str(repo)])
    captured = capsys.readouterr()
    assert code == 1
    assert "symlink" in (captured.out + captured.err).lower()
