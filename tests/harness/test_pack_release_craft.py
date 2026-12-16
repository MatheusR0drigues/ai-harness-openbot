"""Testes unitarios para o pack release-craft e o gate check_changelog.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections.abc import Callable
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
    assert len(pack.gates) == 2
    sanity, bump = pack.gates
    assert sanity.name == "changelog-sanity"
    assert sanity.group == "stack"
    assert sanity.fast is True
    assert sanity.requires_glob == "CHANGELOG.md"
    assert "--check-version-sync" in sanity.command
    assert bump.name == "version-bump"
    assert bump.group == "stack"
    assert bump.fast is False
    assert bump.requires_glob == "CHANGELOG.md"
    assert "--check-version-sync" in bump.command
    assert "--require-bump" in bump.command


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


def _write_versioned_repo(
    root: Path, version: str, *, changelog_version: str | None = None
) -> None:
    cl_ver = changelog_version or version
    (root / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Pending item.\n\n"
        f"## [{cl_ver}] - 2026-12-15\n\n### Adicionado\n\n- Release `{cl_ver}`.\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "{version}"\n', encoding="utf-8"
    )
    (root / "package.json").write_text(
        f'{{\n  "name": "demo",\n  "version": "{version}"\n}}\n', encoding="utf-8"
    )
    (root / "plugin").mkdir(parents=True, exist_ok=True)
    (root / "plugin" / "plugin.json").write_text(
        f'{{\n  "name": "demo",\n  "version": "{version}"\n}}\n', encoding="utf-8"
    )
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        f'{{\n  "name": "demo",\n  "version": "{version}"\n}}\n', encoding="utf-8"
    )
    (root / "scripts" / "harness").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "harness" / "doctor.py").write_text(
        f'KIT_VERSION = "{version}"\n', encoding="utf-8"
    )
    (root / "README.md").write_text(
        f"# demo\n\nHarness versão **{version}** ([CHANGELOG](CHANGELOG.md)).\n",
        encoding="utf-8",
    )
    (root / "tools").mkdir(parents=True, exist_ok=True)
    (root / "tools" / "_claude_templates.py").write_text(
        f'ROOT_PLUGIN_JSON = \'{{\\n  "version": "{version}"\\n}}\'\n'
        f'PLUGIN_MANIFEST_JSON = \'{{\\n  "version": "{version}"\\n}}\'\n',
        encoding="utf-8",
    )
    (root / "tools" / "export_openbot.py").write_text(
        f'PLUGIN_MANIFEST_JSON = \'{{\\n  "version": "{version}"\\n}}\'\n', encoding="utf-8"
    )


def _fake_git(
    *,
    base_ref: str = "origin/main",
    base_sha: str = "aaa111",
    head_sha: str = "bbb222",
    commits: str = "",
    diff_files: str = "",
    added_files: str = "",
    unstaged_files: str = "",
    staged_files: str = "",
    base_changelog: str = "",
    base_pyproject: str = "",
    base_doctor: str = "",
    is_git_repo: bool = True,
) -> Callable[[list[str], Path], subprocess.CompletedProcess[str]]:
    def _runner(args: list[str], repo_root: Path) -> subprocess.CompletedProcess[str]:
        def _res(rc: int = 0, out: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=["git", *args], returncode=rc, stdout=out, stderr=""
            )

        if not is_git_repo:
            return _res(128, "")
        if args == ["rev-parse", "--verify", base_ref]:
            return _res(0, f"{base_sha}\n")
        if args[:2] == ["rev-parse", "--verify"]:
            return _res(1, "")
        if args == ["rev-parse", "HEAD"]:
            return _res(0, f"{head_sha}\n")
        if args == ["merge-base", base_ref, "HEAD"]:
            return _res(0, f"{base_sha}\n")
        if args == ["log", "--format=%s%n%b", f"{base_sha}..HEAD"]:
            return _res(0, commits)
        if args == ["diff", "--name-only", f"{base_sha}...HEAD"]:
            return _res(0, diff_files)
        if args == ["diff", "--name-only", "--diff-filter=A", f"{base_sha}...HEAD"]:
            return _res(0, added_files)
        if args == ["diff", "--name-only", "HEAD"]:
            return _res(0, unstaged_files)
        if args == ["diff", "--name-only", "--cached"]:
            return _res(0, staged_files)
        if args == ["show", f"{base_sha}:CHANGELOG.md"]:
            return _res(0 if base_changelog else 128, base_changelog)
        if args == ["show", f"{base_sha}:pyproject.toml"]:
            return _res(0 if base_pyproject else 128, base_pyproject)
        if args == ["show", f"{base_sha}:scripts/harness/doctor.py"]:
            return _res(0 if base_doctor else 128, base_doctor)
        if args[:1] == ["show"]:
            return _res(128, "")
        return _res(1, "")

    return _runner


def test_check_changelog_rejects_oversized_and_root_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_changelog_module()
    oversized = tmp_path / "big"
    oversized.mkdir()
    (oversized / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [1.0.0] - 2026-12-15\n\n### Added\n\n- " + ("x" * 1_048_600),
        encoding="utf-8",
    )
    code = mod.main(["--repo-root", str(oversized)])
    captured = capsys.readouterr()
    assert code == 1
    assert "too large" in (captured.out + captured.err).lower()

    escaped = tmp_path / "esc"
    outside = tmp_path / "outside"
    escaped.mkdir()
    outside.mkdir()
    target = escaped / "CHANGELOG.md"
    outside_file = outside / "CHANGELOG.md"
    target.write_text("# Changelog\n", encoding="utf-8")
    outside_file.write_text("# Changelog\n", encoding="utf-8")

    orig_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == target:
            return outside_file
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    code, msg = mod.check_repo(escaped)
    assert code == 1
    assert "escapes repository root" in msg


def test_check_version_sync_passes_when_all_manifests_match(tmp_path: Path) -> None:
    mod = _load_changelog_module()
    _write_versioned_repo(tmp_path, "0.7.0")
    code, msg = mod.check_repo(tmp_path, check_version_sync=True)
    assert code == 0, msg
    assert "PASSED" in msg


def test_check_version_sync_rejects_mismatch_and_unreleased_only(tmp_path: Path) -> None:
    mod = _load_changelog_module()
    _write_versioned_repo(tmp_path, "0.7.0", changelog_version="0.6.2")
    code, msg = mod.check_repo(tmp_path, check_version_sync=True)
    assert code == 1
    assert "pyproject.toml" in msg
    assert "0.6.2" in msg
    assert "0.7.0" in msg

    unrel = tmp_path / "unrel"
    unrel.mkdir()
    (unrel / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Pending.\n", encoding="utf-8"
    )
    (unrel / "pyproject.toml").write_text('[project]\nversion = "0.7.0"\n', encoding="utf-8")
    code2, msg2 = mod.check_repo(unrel, check_version_sync=True)
    assert code2 == 1
    assert "unreleased" in msg2.lower() or "no released semver" in msg2.lower()


def test_require_bump_passes_outside_git_or_clean_base_head(tmp_path: Path) -> None:
    mod = _load_changelog_module()
    _write_versioned_repo(tmp_path, "0.6.2")

    code_non_git, msg_non_git = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(is_git_repo=False),
    )
    assert code_non_git == 0, msg_non_git

    code_same, msg_same = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(base_sha="aaa111", head_sha="aaa111"),
    )
    assert code_same == 0, msg_same


def test_require_bump_allows_pure_docs_or_chore_without_bump(tmp_path: Path) -> None:
    mod = _load_changelog_module()
    _write_versioned_repo(tmp_path, "0.6.2")
    code, msg = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="docs: clarify guide\ntest(harness): add unit test\n",
            diff_files="README.md\ntests/harness/test_x.py\n",
            base_changelog="# Changelog\n\n## [0.6.2] - 2026-12-15\n\n### Fixed\n\n- Prev.\n",
            base_pyproject='[project]\nversion = "0.6.2"\n',
        ),
    )
    assert code == 0, msg


def test_require_bump_enforces_minor_for_feat_or_new_capability(tmp_path: Path) -> None:
    mod = _load_changelog_module()
    base_cl = "# Changelog\n\n## [0.6.2] - 2026-12-15\n\n### Fixed\n\n- Prev.\n"
    base_py = '[project]\nversion = "0.6.2"\n'

    # Sem bump algum -> falha exigindo minor
    _write_versioned_repo(tmp_path, "0.6.2")
    code_same, msg_same = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="feat(packs): add release-craft\n",
            diff_files="harness/packs/release-craft/pack.toml\n",
            added_files="harness/packs/release-craft/pack.toml\n",
            base_changelog=base_cl,
            base_pyproject=base_py,
        ),
    )
    assert code_same == 1
    assert "minor" in msg_same.lower()

    # Apenas patch (0.6.3) em feat -> falha exigindo minor
    _write_versioned_repo(tmp_path, "0.6.3")
    code_patch, msg_patch = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="feat: new feature\n",
            diff_files="plugin/skills/new-skill/SKILL.md\n",
            added_files="plugin/skills/new-skill/SKILL.md\n",
            base_changelog=base_cl,
            base_pyproject=base_py,
        ),
    )
    assert code_patch == 1
    assert "minor" in msg_patch.lower()

    # Adição de skill mesmo com commit chore -> exige minor e passa com 0.7.0
    _write_versioned_repo(tmp_path, "0.7.0")
    code_ok, msg_ok = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="chore: register new skill\n",
            diff_files="plugin/skills/new-skill/SKILL.md\nCHANGELOG.md\n",
            added_files="plugin/skills/new-skill/SKILL.md\n",
            base_changelog=base_cl,
            base_pyproject=base_py,
        ),
    )
    assert code_ok == 0, msg_ok


def test_require_bump_enforces_patch_for_product_fix_or_changelog_edit(tmp_path: Path) -> None:
    mod = _load_changelog_module()
    base_cl = "# Changelog\n\n## [0.6.2] - 2026-12-15\n\n### Fixed\n\n- Prev.\n"
    base_py = '[project]\nversion = "0.6.2"\n'

    # fix em produto sem bump -> falha
    _write_versioned_repo(tmp_path, "0.6.2")
    code_fail, msg_fail = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="fix(guards): handle edge case\n",
            diff_files="scripts/harness/guards.py\n",
            base_changelog=base_cl,
            base_pyproject=base_py,
        ),
    )
    assert code_fail == 1
    assert "patch" in msg_fail.lower() or "bump" in msg_fail.lower()

    # CHANGELOG.md editado no working tree sem bump -> falha
    code_cl, msg_cl = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="chore: update notes\n",
            unstaged_files="CHANGELOG.md\n",
            base_changelog=base_cl,
            base_pyproject=base_py,
        ),
    )
    assert code_cl == 1
    assert "0.6.2" in msg_cl

    # fix em produto com patch 0.6.3 -> passa
    _write_versioned_repo(tmp_path, "0.6.3")
    code_ok, msg_ok = mod.check_repo(
        tmp_path,
        check_version_sync=True,
        require_bump=True,
        git_runner=_fake_git(
            commits="fix(guards): handle edge case\n",
            diff_files="scripts/harness/guards.py\nCHANGELOG.md\n",
            base_changelog=base_cl,
            base_pyproject=base_py,
        ),
    )
    assert code_ok == 0, msg_ok
