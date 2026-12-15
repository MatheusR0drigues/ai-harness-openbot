"""Tests for issue #43: dangerous_shell read-only git config and safe rm -rf targets."""

import guards
import pytest
from payload import Event


def _shell_event(command: str) -> Event:
    return Event(
        agent="antigravity",
        event="pre",
        kind="shell",
        tool="run_command",
        command=command,
        cwd="",
    )


@pytest.mark.parametrize(
    "command",
    [
        "git config --global --list",
        "git config --global -l",
        "git config --system --list",
        "git config --global --get user.name",
        "git config --global --get-all user.email",
        "git config --system --get-regexp '^user\\.'",
        "git config --global --show-origin --get user.name",
        "git config --global user.name",
    ],
)
def test_dangerous_shell_allows_readonly_git_config(command: str) -> None:
    assert guards.dangerous_shell(_shell_event(command)) is None


@pytest.mark.parametrize(
    "command",
    [
        'git config --global user.name "Alice"',
        'git config --system user.name "Alice"',
        "git config --global --unset user.name",
        "git config --global --unset-all user.name",
        'git config --global --add user.name "Alice"',
        'git config --global --replace-all user.name "Alice"',
        "git config --global --edit",
        "git config --global -e",
    ],
)
def test_dangerous_shell_blocks_git_config_writes(command: str) -> None:
    reason = guards.dangerous_shell(_shell_event(command))
    assert reason is not None
    assert "git config" in reason


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf .pytest_cache",
        "rm -rf __pycache__",
        "rm -rf src/__pycache__",
        "rm -rf .ruff_cache",
        "rm -rf .mypy_cache",
        "rm -rf scratch/run-123",
        "rm -rf .gemini/antigravity/brain/conv-1/scratch/tmp_out",
    ],
)
def test_dangerous_shell_allows_rm_rf_on_explicit_cache_or_scratch_subdirs(
    command: str,
) -> None:
    assert guards.dangerous_shell(_shell_event(command)) is None


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "rm -rf .agents",
        "rm -rf /tmp/x",
        "rm -rf scratch",
        "rm -rf scratch/../src",
        "rm -rf scratch/$TARGET",
        "rm -rf .pytest_cache build",
        "rm -rf *",
    ],
)
def test_dangerous_shell_still_blocks_unsafe_rm_rf(command: str) -> None:
    reason = guards.dangerous_shell(_shell_event(command))
    assert reason is not None
    assert "rm -rf" in reason
