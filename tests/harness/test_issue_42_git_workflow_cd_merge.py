"""Tests for issue #42: git_workflow ff-only merge and static variable cd/git -C."""

import subprocess
from pathlib import Path

import guards
import pytest
from payload import Event


def _run_git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_real_repo(tmp_path: Path, branch: str = "main") -> tuple[Path, Path]:
    main_repo = tmp_path / "main_repo"
    main_repo.mkdir()
    _run_git(main_repo, "init", "-b", branch)
    _run_git(main_repo, "config", "user.name", "Test User")
    _run_git(main_repo, "config", "user.email", "test@example.invalid")
    (main_repo / "README.md").write_text("hello\n", encoding="utf-8")
    _run_git(main_repo, "add", "README.md")
    _run_git(main_repo, "commit", "-m", "initial commit")

    wt_feat = tmp_path / "wt_feat"
    _run_git(main_repo, "worktree", "add", "-b", "feat/sample", str(wt_feat))
    return main_repo, wt_feat


def _shell_event(command: str, cwd: Path) -> Event:
    return Event(
        agent="antigravity",
        event="pre",
        kind="shell",
        tool="run_command",
        command=command,
        cwd=str(cwd),
    )


@pytest.mark.parametrize("branch", ["main", "master"])
@pytest.mark.parametrize(
    "command",
    [
        "git merge --ff-only origin/main",
        "git merge --ff-only -- origin/main",
    ],
)
def test_git_workflow_allows_ff_only_merge_on_protected_branch(
    tmp_path: Path, branch: str, command: str
) -> None:
    main_repo, _ = _init_real_repo(tmp_path, branch=branch)
    assert guards.git_workflow(_shell_event(command, main_repo), root=main_repo) is None


def test_git_workflow_allows_ff_only_merge_via_git_dash_c_to_main(tmp_path: Path) -> None:
    main_repo, wt_feat = _init_real_repo(tmp_path, branch="main")
    command = f'git -C "{main_repo.as_posix()}" merge --ff-only origin/main'
    assert guards.git_workflow(_shell_event(command, wt_feat), root=main_repo) is None


@pytest.mark.parametrize(
    "command",
    [
        "git merge origin/main",
        "git merge --no-ff --ff-only origin/main",
        "git merge --ff-only --no-ff origin/main",
        "git merge --ff-only --ff origin/main",
        "git merge --ff-only --squash origin/main",
        "git merge -- origin/main --ff-only",
        "git merge --ff-only $BRANCH",
        "git switch main && git merge --ff-only origin/main",
    ],
)
def test_git_workflow_blocks_non_ff_only_merge_on_main(tmp_path: Path, command: str) -> None:
    main_repo, _ = _init_real_repo(tmp_path, branch="main")
    reason = guards.git_workflow(_shell_event(command, main_repo), root=main_repo)
    assert reason is not None


def test_git_workflow_allows_static_var_cd_and_dash_c_to_feature_worktree(
    tmp_path: Path,
) -> None:
    main_repo, wt_feat = _init_real_repo(tmp_path, branch="main")
    wt_posix = wt_feat.as_posix()

    for command in (
        f'WT="{wt_posix}"; cd "$WT" && git commit -m "feat: ok"',
        f'export WT="{wt_posix}" && cd "$WT" && git commit -m "feat: ok"',
        f'$WT = "{wt_posix}"; Set-Location $WT; git commit -m "feat: ok"',
        f'WT="{wt_posix}" git -C "$WT" commit -m "feat: ok"',
    ):
        assert guards.git_workflow(_shell_event(command, main_repo), root=main_repo) is None


def test_git_workflow_blocks_static_var_cd_to_main_repo(tmp_path: Path) -> None:
    main_repo, wt_feat = _init_real_repo(tmp_path, branch="main")
    main_posix = main_repo.as_posix()

    for command in (
        f'WT="{main_posix}"; cd "$WT" && git commit -m "bad"',
        f'WT="{main_posix}" git -C "$WT" commit -m "bad"',
    ):
        reason = guards.git_workflow(_shell_event(command, wt_feat), root=main_repo)
        assert reason is not None
        assert "branch `main` are blocked" in reason


@pytest.mark.parametrize(
    "command",
    [
        'WT=$(git worktree list --porcelain); cd "$WT" && git commit -m "dynamic"',
        'cd "$UNKNOWN_WT" && git commit -m "unknown"',
        'git -C "$UNKNOWN_WT" commit -m "unknown"',
        'WT=/tmp/wt; WT=$(pwd); cd "$WT" && git commit -m "reassigned"',
    ],
)
def test_git_workflow_blocks_unresolved_dynamic_cd_or_dash_c(tmp_path: Path, command: str) -> None:
    main_repo, wt_feat = _init_real_repo(tmp_path, branch="main")
    reason = guards.git_workflow(_shell_event(command, wt_feat), root=main_repo)
    assert reason is not None
    assert "cannot resolve the directory" in reason
