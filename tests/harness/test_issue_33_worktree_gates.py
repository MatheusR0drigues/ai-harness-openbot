"""Tests for worktree gate resilience, uv sandbox fallback, and monorepo test discovery."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import cast

import check_test_determinism
import pytest
import verify
from config import Gate
from verify import RunResult


def _gate(name: str, command: tuple[str, ...] = ("uv", "run", "pytest")) -> Gate:
    return Gate(name=name, command=command, hint=f"fix {name}", group="stack")


def test_verify_inherits_bytecode_env_and_forces_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_envs: list[dict[str, str]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        assert isinstance(env, dict)
        env_map = cast(dict[object, object], env)
        seen_envs.append({str(k): str(v) for k, v in env_map.items()})
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(verify.subprocess, "run", fake_run)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    result_default = verify.subprocess_runner(["tool", "--check"], 5, cwd=tmp_path)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    result_explicit = verify.subprocess_runner(["tool", "--check"], 5, cwd=tmp_path)

    assert result_default == RunResult(0, "ok\n")
    assert result_explicit == RunResult(0, "ok\n")
    assert seen_envs[0].get("PYTHONUTF8") == "1"
    assert "PYTHONDONTWRITEBYTECODE" not in seen_envs[0]
    assert seen_envs[1].get("PYTHONDONTWRITEBYTECODE") == "1"


@pytest.mark.parametrize("error_cls", [FileNotFoundError, PermissionError])
def test_subprocess_runner_fallbacks_uv_run_pytest_to_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_cls: type[OSError],
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if argv[0] == "uv":
            raise error_cls("uv blocked or missing")
        return subprocess.CompletedProcess(argv, 0, stdout="2 passed\n", stderr="")

    monkeypatch.setattr(verify.subprocess, "run", fake_run)

    result = verify.subprocess_runner(["uv", "run", "--no-sync", "pytest", "-q"], 10, cwd=tmp_path)

    assert result == RunResult(0, "2 passed\n")
    assert calls == [
        ["uv", "run", "--no-sync", "pytest", "-q"],
        [sys.executable, "-m", "pytest", "-q"],
    ]


def test_subprocess_runner_prefers_venv_binary_on_uv_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv_bin = (
        tmp_path / ".venv" / "Scripts" / "pytest.exe"
        if os.name == "nt"
        else tmp_path / ".venv" / "bin" / "pytest"
    )
    venv_bin.parent.mkdir(parents=True)
    venv_bin.write_text("", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if argv[0] == "uv":
            raise PermissionError("Access is denied")
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(verify.subprocess, "run", fake_run)

    result = verify.subprocess_runner(
        ["uv", "run", "--no-sync", "pytest", "-k", "smoke"], 10, cwd=tmp_path
    )

    assert result == RunResult(0, "ok\n")
    assert calls == [
        ["uv", "run", "--no-sync", "pytest", "-k", "smoke"],
        [str(venv_bin), "-k", "smoke"],
    ]


def test_subprocess_runner_fallbacks_uv_run_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if argv[0] == "uv":
            raise PermissionError("Access is denied")
        return subprocess.CompletedProcess(argv, 0, stdout="1\n", stderr="")

    monkeypatch.setattr(verify.subprocess, "run", fake_run)

    result = verify.subprocess_runner(["uv", "run", "python", "-c", "print(1)"], 5, cwd=tmp_path)

    assert result == RunResult(0, "1\n")
    assert calls == [
        ["uv", "run", "python", "-c", "print(1)"],
        [sys.executable, "-c", "print(1)"],
    ]


def test_subprocess_runner_reports_permission_error_for_non_uv_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise PermissionError("Access is denied")

    monkeypatch.setattr(verify.subprocess, "run", fake_run)

    result = verify.subprocess_runner(["terraform", "validate"], 5, cwd=tmp_path)

    assert result.returncode == verify.NOT_FOUND_EXIT
    assert "terraform" in result.output
    assert "permission denied" in result.output


@pytest.mark.parametrize(
    "output",
    [
        'Error: Module not installed\nPlease run "terraform init".',
        "Error: Missing or corrupted provider plugins",
    ],
)
def test_format_failure_diagnoses_missing_terraform_init(output: str) -> None:
    report = verify.format_failure(
        _gate("tf-validate", ("terraform", "validate")), RunResult(1, output)
    )

    assert "--- environment diagnosis ---" in report
    assert "terraform -chdir=<dir> init -backend=false" in report


def test_format_failure_diagnoses_missing_node_modules() -> None:
    output = "Error: Cannot find module '/repo/web/node_modules/vitest/vitest.mjs'"

    report = verify.format_failure(_gate("web-test", ("npm", "test")), RunResult(1, output))

    assert "--- environment diagnosis ---" in report
    assert "npm ci" in report
    assert "pnpm install --frozen-lockfile" in report


def test_determinism_discovers_monorepo_tests_without_root_tests_or_include(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api_test = tmp_path / "api" / "tests" / "test_api.py"
    api_test.parent.mkdir(parents=True)
    api_test.write_text(
        "import time\n\ndef test_wait() -> None:\n    time.sleep(1)\n",
        encoding="utf-8",
    )

    code = check_test_determinism.main([], tmp_path)

    out = capsys.readouterr().out
    assert code == 1
    assert "api/tests/test_api.py:4: [sleep] time.sleep()" in out


def test_determinism_discovery_skips_excluded_and_nested_git_dirs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ignored_nm = tmp_path / "node_modules" / "pkg" / "tests" / "test_bad.py"
    ignored_nm.parent.mkdir(parents=True)
    ignored_nm.write_text("import time\ntime.sleep(1)\n", encoding="utf-8")

    nested_repo = tmp_path / "subrepo"
    (nested_repo / ".git").mkdir(parents=True)
    (nested_repo / "tests").mkdir()
    (nested_repo / "tests" / "test_bad.py").write_text(
        "import time\ntime.sleep(1)\n", encoding="utf-8"
    )

    code = check_test_determinism.main([], tmp_path)

    out = capsys.readouterr().out
    assert code == 0
    assert "no tests/ folder, nothing to check." in out
