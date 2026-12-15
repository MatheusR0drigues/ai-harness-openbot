"""Unit tests for PowerShell here-strings, interpolation depth, state list, and metadata checks."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GUARD_SCRIPT = REPO_ROOT / "harness" / "packs" / "terraform" / "scripts" / "terraform_guard.py"


def _load_guard() -> ModuleType:
    assert GUARD_SCRIPT.is_file(), f"Missing script: {GUARD_SCRIPT}"
    spec = importlib.util.spec_from_file_location("terraform_guard", GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["terraform_guard"] = module
    spec.loader.exec_module(module)
    return module


def _payload(dialect: str, command: str) -> str:
    if dialect == "antigravity":
        return json.dumps(
            {
                "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
                "conversationId": "conv-tf-ps",
            }
        )
    return json.dumps(
        {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "session_id": "sess-tf-ps",
        }
    )


def _run_guard(raw: str, capsys: pytest.CaptureFixture[str]) -> str:
    guard = _load_guard()
    rc = guard.main([], stdin=raw)
    assert rc == 0
    return capsys.readouterr().out


def _assert_deny(out: str, dialect: str) -> str:
    lines = out.splitlines()
    assert len(lines) == 1, out
    body = cast(dict[str, object], json.loads(lines[0]))
    if dialect == "antigravity":
        assert body["decision"] == "deny"
        reason = body["reason"]
    else:
        inner = cast(dict[str, object], body["hookSpecificOutput"])
        assert inner["permissionDecision"] == "deny"
        reason = inner["permissionDecisionReason"]
    assert isinstance(reason, str) and "BLOCKED" in reason
    return reason


_ALLOWED_HERESTRING_COMMANDS = (
    "gh pr create --body @'\nIt's about terraform and data.google_project\n'@",
    (
        "$body = @'\nDon't run terraform apply or read terraform.tfstate\n'@\n"
        "gh pr create --body $body"
    ),
    (
        'gh pr create --body @"\nSummary of `terraform plan` and data.google_project\n'
        '"quoted" and it\'s ok\n"@'
    ),
    '$body = @"\nItem $($_.FullName) mentions terraform\n"@',
    "$body = @'\r\nIt's terraform and tofu\r\n'@",
    '$body = @"\r\nIt\'s terraform and `$(terraform apply)`\r\n"@',
    "$empty_sq = @'\n'@",
    '$empty_dq = @"\n"@',
)

_BLOCKED_HERESTRING_COMMANDS = (
    'gh pr create --body @"\n$(terraform apply)\n"@',
    'gh pr create --body @"\nIt\'s $(tofu destroy)\n"@',
    'gh pr create --body @"\n$(cat terraform.tfstate)\n"@',
    "$body = @'\nok\n'@\nterraform apply",
    "echo @'foo' && terraform apply # '@",
    "# @'\nterraform apply\n'@",
    'gh pr create --body @"\nfoo"@; terraform apply',
    'pwsh -Command @"\nterraform apply -auto-approve\n"@',
    "pwsh -c @'\nterraform apply -auto-approve\n'@",
    "pwsh @'\nterraform apply -auto-approve\n'@",
    'iex @"\nterraform apply -auto-approve\n"@',
    '$c = @"\nterraform apply -auto-approve\n"@; iex $c',
    '$c = @"\nterraform apply -auto-approve\n"@; echo $c | iex',
)


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _ALLOWED_HERESTRING_COMMANDS)
def test_guard_allows_safe_powershell_herestrings(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    assert out == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _BLOCKED_HERESTRING_COMMANDS)
def test_guard_blocks_dangerous_powershell_herestrings(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    _assert_deny(out, dialect)


_ALLOWED_NESTING_COMMANDS = (
    'Get-ChildItem | ForEach-Object { Write-Host "$($_.FullName)" }',
    (
        "Get-ChildItem | ForEach-Object { "
        'if (Test-Path $_.FullName) { Write-Host "$($var.prop.nested)" } }'
    ),
    "{ { { { { { Write-Host $($_.FullName) } } } } } }",
)

_BLOCKED_NESTING_COMMANDS = (
    'Write-Host "$(terraform apply)"',
    'Write-Host "$($_.FullName) $(terraform destroy)"',
    'Write-Host "$(Get-Item $_.FullName; terraform apply)"',
    "{ { { { { { { Write-Host ok } } } } } } }",
)


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _ALLOWED_NESTING_COMMANDS)
def test_guard_allows_simple_ps_interpolation_and_moderate_nesting(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    assert out == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _BLOCKED_NESTING_COMMANDS)
def test_guard_blocks_executable_subexpressions_and_excessive_depth(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    _assert_deny(out, dialect)


_ALLOWED_STATE_COMMANDS = (
    "terraform state list",
    "tofu state list",
    "terraform state list aws_s3_bucket.b",
    "terraform -chdir=infra state list",
    "terraform state list | grep google",
)

_BLOCKED_STATE_COMMANDS = (
    "terraform state",
    "terraform state show aws_s3_bucket.b",
    "terraform state pull",
    "terraform state mv a b",
    "terraform state rm aws_s3_bucket.b",
    "terraform state push",
    "terraform state replace-provider a b",
    "tofu state show aws_s3_bucket.b",
    "terraform state list -state=terraform.tfstate",
    "terraform state list -state terraform.tfstate",
)


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _ALLOWED_STATE_COMMANDS)
def test_guard_allows_terraform_state_list(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    assert out == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _BLOCKED_STATE_COMMANDS)
def test_guard_blocks_other_state_subcommands_and_sensitive_state_flag(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    _assert_deny(out, dialect)


_ALLOWED_METADATA_COMMANDS = (
    "Get-ChildItem -Recurse -File -Exclude *.tfstate*",
    "Get-ChildItem -Recurse -File -Exclude *.tfvars*,*.tfstate*",
    'Get-ChildItem -Exclude "*.tfstate*"',
    "Test-Path terraform.tfstate",
    "test-path -Path prod.tfvars",
    "Test-Path infra/plan.json",
    "git check-ignore terraform.tfstate",
    "git check-ignore -v prod.tfvars",
    "git ls-files *.tfstate",
    "git status prod.tfvars",
    "git -C infra status terraform.tfstate",
    "git status -- terraform.tfstate 2>/dev/null",
)

_BLOCKED_SENSITIVE_READ_COMMANDS = (
    "Get-Content terraform.tfstate",
    "cat prod.tfvars",
    "Select-String secret terraform.tfstate",
    'python -c "import sys; print(open(sys.argv[1]).read())" terraform.tfstate',
    "cp terraform.tfstate /tmp/copy",
    "rm prod.tfvars",
    "cat -Exclude prod.tfvars prod.tfvars",
    "Get-Content -Path prod.tfvars -Exclude *.bak",
    "python read.py -Exclude terraform.tfstate",
    "Test-Path terraform.tfstate > out.txt",
    "git status prod.tfvars > out.txt",
    "git diff prod.tfvars",
    "git show HEAD:terraform.tfstate",
    "git add prod.tfvars",
    "Test-Path terraform.tfstate && cat terraform.tfstate",
)


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _ALLOWED_METADATA_COMMANDS)
def test_guard_allows_metadata_checks_and_exclude_flag(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    assert out == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _BLOCKED_SENSITIVE_READ_COMMANDS)
def test_guard_still_blocks_sensitive_file_reads_and_redirections(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _run_guard(_payload(dialect, command), capsys)
    _assert_deny(out, dialect)
