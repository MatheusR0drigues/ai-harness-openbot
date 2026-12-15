"""Regressao da issue #46: pbip-sanity nao bloqueia Stop hook (--fast) por divida TMDL."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import config
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_pbip_sanity() -> ModuleType:
    module_name = "check_pbip_sanity_issue_46"
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = REPO_ROOT / "harness" / "packs" / "bi-pbip" / "scripts" / "check_pbip_sanity.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _setup_git_bi_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")

    model_dir = tmp_path / "semantic" / "tables"
    model_dir.mkdir(parents=True)
    # Divida pre-existente commitada em TMDL (indentacao por espaco em vez de tab).
    (model_dir / "Legado.tmdl").write_text(
        "table Legado\n measure Receita = SUM(Legado[Valor])\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("# Projeto BI\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: initial legacy tmdl")
    return tmp_path


def test_bi_pbip_pack_uses_changed_only_in_fast_gate() -> None:
    pack = config.load_pack(REPO_ROOT, "bi-pbip")
    assert len(pack.gates) == 1
    gate = pack.gates[0]
    assert gate.name == "pbip-sanity"
    assert gate.fast is True
    assert gate.requires_glob == ""
    assert "--changed-only" in gate.command


def test_changed_only_skips_preexisting_tmdl_debt_when_non_bi_edited(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _setup_git_bi_repo(tmp_path)
    (repo / "README.md").write_text("# Projeto BI atualizado\n", encoding="utf-8")

    pbip_mod = _load_pbip_sanity()
    exit_code = pbip_mod.main(["--root", str(repo), "--changed-only"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "PBIP SANITY CHECK PASSED" in captured.out
    assert "Legado.tmdl" not in captured.err


def test_changed_only_validates_modified_tmdl_while_full_scan_checks_all(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _setup_git_bi_repo(tmp_path)
    (repo / "semantic" / "tables" / "Novo.tmdl").write_text(
        "table Novo\n measure Margem = 1\n",
        encoding="utf-8",
    )

    pbip_mod = _load_pbip_sanity()
    assert pbip_mod.main(["--root", str(repo), "--changed-only"]) == 1
    err_changed = capsys.readouterr().err
    assert "Novo.tmdl:2:" in err_changed
    assert "Legado.tmdl" not in err_changed

    assert pbip_mod.main(["--root", str(repo)]) == 1
    err_full = capsys.readouterr().err
    assert "Legado.tmdl:2:" in err_full
    assert "Novo.tmdl:2:" in err_full
