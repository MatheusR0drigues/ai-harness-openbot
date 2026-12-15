"""Tests for issue #40: harness_integrity allows read-only sed/cat/grep on scripts/harness."""

from pathlib import Path

import guards
import pytest
from payload import Event


def _shell_event(command: str, cwd: Path) -> Event:
    return Event(
        agent="antigravity",
        event="pre",
        kind="shell",
        tool="run_command",
        command=command,
        cwd=str(cwd),
    )


@pytest.mark.parametrize(
    "command",
    [
        "sed -n 1,50p scripts/harness/guards.py",
        "sed -n '1,40p' scripts/harness/validate_spec.py",
        "sed -e 's/foo/bar/' scripts/harness/check_structure.py",
        (
            "python scripts/harness/validate_spec.py --all; "
            "sed -n 1,40p scripts/harness/validate_spec.py"
        ),
        "cat scripts/harness/guards.py",
        "grep -n 'def ' scripts/harness/guards.py",
        "sed -i 's/a/b/' README.md",
    ],
)
def test_harness_integrity_allows_readonly_commands(tmp_path: Path, command: str) -> None:
    (tmp_path / "scripts" / "harness").mkdir(parents=True)
    reason = guards.harness_integrity(
        _shell_event(command, tmp_path),
        root=tmp_path,
        state_dir=tmp_path / ".state",
    )
    assert reason is None


@pytest.mark.parametrize(
    "command",
    [
        "sed -i 's/a/b/' scripts/harness/guards.py",
        "sed -i.bak 's/a/b/' scripts/harness/guards.py",
        "sed -ni 's/a/b/p' scripts/harness/guards.py",
        "sed --in-place 's/a/b/' scripts/harness/guards.py",
        "sed --in-place=.bak 's/a/b/' scripts/harness/guards.py",
        "sed -n 1,20p scripts/harness/guards.py > scripts/harness/out.py",
        "cat scripts/harness/guards.py > scripts/harness/cli.py",
        "grep -n def scripts/harness/guards.py > scripts/harness/out.txt",
    ],
)
def test_harness_integrity_blocks_inplace_sed_and_redirections(
    tmp_path: Path, command: str
) -> None:
    (tmp_path / "scripts" / "harness").mkdir(parents=True)
    reason = guards.harness_integrity(
        _shell_event(command, tmp_path),
        root=tmp_path,
        state_dir=tmp_path / ".state",
    )
    assert reason is not None
    assert "mutating protected harness path" in reason
