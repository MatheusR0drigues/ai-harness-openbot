"""Testes unitarios para o pack terraform (`check_terraform_sanity.py` e `terraform_guard.py`)."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SANITY_SCRIPT = (
    REPO_ROOT / "harness" / "packs" / "terraform" / "scripts" / "check_terraform_sanity.py"
)
GUARD_SCRIPT = REPO_ROOT / "harness" / "packs" / "terraform" / "scripts" / "terraform_guard.py"


def _load_sanity() -> ModuleType:
    assert SANITY_SCRIPT.is_file(), f"Script ausente: {SANITY_SCRIPT}"
    spec = importlib.util.spec_from_file_location("check_terraform_sanity", SANITY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_terraform_sanity"] = module
    spec.loader.exec_module(module)
    return module


def _load_guard() -> ModuleType:
    assert GUARD_SCRIPT.is_file(), f"Script ausente: {GUARD_SCRIPT}"
    spec = importlib.util.spec_from_file_location("terraform_guard", GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["terraform_guard"] = module
    spec.loader.exec_module(module)
    return module


def _antigravity_payload(tool: str, **args: object) -> str:
    return json.dumps({"toolCall": {"name": tool, "args": args}, "conversationId": "conv-tf"})


def _claude_payload(tool: str, **args: object) -> str:
    return json.dumps({"tool_name": tool, "tool_input": args, "session_id": "sess-tf"})


def _run_guard(raw: str, capsys: pytest.CaptureFixture[str]) -> str:
    guard = _load_guard()
    rc = guard.main([], stdin=raw)
    assert rc == 0
    return capsys.readouterr().out


def _assert_deny_output(out: str, dialect: str) -> str:
    lines = out.splitlines()
    assert len(lines) == 1, out
    loaded: object = json.loads(lines[0])
    assert isinstance(loaded, dict)
    body = cast(dict[str, object], loaded)
    if dialect == "antigravity":
        assert set(body) == {"decision", "reason"}
        assert body["decision"] == "deny"
        reason = body["reason"]
        assert isinstance(reason, str) and reason
        return reason
    assert set(body) == {"hookSpecificOutput"}
    inner_obj = body["hookSpecificOutput"]
    assert isinstance(inner_obj, dict)
    inner = cast(dict[str, object], inner_obj)
    assert set(inner) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}
    assert inner["hookEventName"] == "PreToolUse"
    assert inner["permissionDecision"] == "deny"
    reason = inner["permissionDecisionReason"]
    assert isinstance(reason, str) and reason
    return reason


def test_sanity_allows_compliant_terraform(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "main.tf"
    tf.write_text(
        'ephemeral "random_password" "db_pass" {\n'
        "  length = 24\n"
        "}\n\n"
        'resource "google_sql_database_instance" "main" {\n'
        "  settings {\n"
        "    ip_configuration {\n"
        "      ipv4_enabled = false\n"
        "    }\n"
        "  }\n"
        "  root_password_wo = ephemeral.random_password.db_pass.result\n"
        "}\n\n"
        'resource "google_storage_bucket_iam_member" "bucket_admin" {\n'
        '  bucket = "dados-bronze"\n'
        '  role   = "roles/storage.objectAdmin"\n'
        '  member = "serviceAccount:etl@proj.iam.gserviceaccount.com"\n'
        "}\n\n"
        'resource "aws_security_group" "egress_only" {\n'
        "  egress {\n"
        "    from_port   = 0\n"
        "    to_port     = 0\n"
        '    protocol    = "-1"\n'
        '    cidr_blocks = ["0.0.0.0/0"]\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    assert sanity.scan_root(tmp_path) == []
    assert sanity.main(["--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "TERRAFORM SANITY CHECK PASSED" in out


@pytest.mark.parametrize(
    ("hcl_snippet", "expected_line"),
    [
        ('resource "azuread_application_password" "secret" {\n  application_id = "id"\n}\n', 1),
        (
            'resource "azuread_service_principal_password" "sp_secret" {\n'
            '  service_principal_id = "id"\n'
            "}\n",
            1,
        ),
        (
            'resource "azuread_application_certificate" "cert" {\n  application_id = "id"\n}\n',
            1,
        ),
        (
            'resource "azuread_service_principal_certificate" "sp_cert" {\n'
            '  service_principal_id = "id"\n'
            "}\n",
            1,
        ),
        ('resource "random_password" "legacy" {\n  length = 16\n}\n', 1),
    ],
)
def test_sanity_detects_tf001_secret_generation(
    tmp_path: Path, hcl_snippet: str, expected_line: int
) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "secrets.tf"
    tf.write_text(hcl_snippet, encoding="utf-8")

    findings = sanity.scan_file(tf)
    assert len(findings) == 1
    assert findings[0].rule_id == "TF001"
    assert findings[0].line == expected_line


def test_sanity_detects_tf002_remote_state(tmp_path: Path) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "network.tf"
    tf.write_text(
        'data "terraform_remote_state" "vpc" {\n  backend = "gcs"\n}\n',
        encoding="utf-8",
    )

    findings = sanity.scan_file(tf)
    assert len(findings) == 1
    assert findings[0].rule_id == "TF002"
    assert findings[0].line == 1


@pytest.mark.parametrize(
    ("hcl_snippet", "expected_line"),
    [
        (
            'resource "google_compute_firewall" "rdp" {\n'
            "  allow {\n"
            '    protocol = "tcp"\n'
            '    ports    = ["3389"]\n'
            "  }\n"
            '  source_ranges = ["0.0.0.0/0"]\n'
            "}\n",
            6,
        ),
        (
            'resource "azurerm_network_security_rule" "allow_rdp" {\n'
            '  destination_port_range = "3389"\n'
            '  source_address_prefix  = "0.0.0.0/0"\n'
            "}\n",
            3,
        ),
        (
            'resource "google_sql_database_instance" "db" {\n'
            "  settings {\n"
            "    ip_configuration {\n"
            "      ipv4_enabled = true\n"
            "    }\n"
            "  }\n"
            "}\n",
            4,
        ),
        (
            'resource "google_storage_bucket_iam_member" "public" {\n'
            '  bucket = "public-data"\n'
            '  role   = "roles/storage.objectViewer"\n'
            '  member = "allUsers"\n'
            "}\n",
            4,
        ),
        (
            'resource "google_bigquery_dataset_iam_member" "auth_users" {\n'
            '  dataset_id = "analytics"\n'
            '  role       = "roles/bigquery.dataViewer"\n'
            '  member     = "allAuthenticatedUsers"\n'
            "}\n",
            4,
        ),
    ],
)
def test_sanity_detects_tf003_public_exposure(
    tmp_path: Path, hcl_snippet: str, expected_line: int
) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "exposure.tf"
    tf.write_text(hcl_snippet, encoding="utf-8")

    findings = sanity.scan_file(tf)
    assert len(findings) == 1
    assert findings[0].rule_id == "TF003"
    assert findings[0].line == expected_line


@pytest.mark.parametrize(
    "resource_type",
    [
        "google_project_iam_member",
        "google_project_iam_binding",
        "google_project_iam_policy",
    ],
)
def test_sanity_detects_tf004_project_level_object_admin(
    tmp_path: Path, resource_type: str
) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "iam.tf"
    tf.write_text(
        f'resource "{resource_type}" "broad_storage" {{\n'
        '  project = "dados-prod"\n'
        '  role    = "roles/storage.objectAdmin"\n'
        "}\n",
        encoding="utf-8",
    )

    findings = sanity.scan_file(tf)
    assert len(findings) == 1
    assert findings[0].rule_id == "TF004"
    assert findings[0].line == 3


def test_sanity_ignores_dot_terraform_directory(tmp_path: Path) -> None:
    sanity = _load_sanity()
    dot_tf = tmp_path / ".terraform" / "modules" / "legacy"
    dot_tf.mkdir(parents=True)
    (dot_tf / "main.tf").write_text(
        'data "terraform_remote_state" "ignored" {}\n',
        encoding="utf-8",
    )
    (tmp_path / "ok.tf").write_text(
        'terraform {\n  required_version = ">= 1.11"\n}\n', encoding="utf-8"
    )

    assert sanity.scan_root(tmp_path) == []
    assert sanity.main(["--root", str(tmp_path)]) == 0


def test_sanity_ignore_marker_requires_justification_and_is_line_scoped(tmp_path: Path) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "suppressions.tf"
    tf.write_text(
        'data "terraform_remote_state" "allowed" {}  # tf-sanity: ignore migracao legada\n'
        'data "terraform_remote_state" "missing_reason" {}  # tf-sanity: ignore\n'
        'data "terraform_remote_state" "next_line_not_suppressed" {}\n',
        encoding="utf-8",
    )

    findings = sanity.scan_file(tf)
    assert [(f.line, f.rule_id) for f in findings] == [(2, "TF002"), (3, "TF002")]


def test_sanity_cli_output_includes_file_line_and_rule_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sanity = _load_sanity()
    sub = tmp_path / "infra"
    sub.mkdir()
    (sub / "bad.tf").write_text(
        'resource "random_password" "db" {\n  length = 20\n}\n'
        'data "terraform_remote_state" "net" {}\n',
        encoding="utf-8",
    )

    rc = sanity.main(["--root", str(tmp_path)])
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert rc == 1
    assert "infra/bad.tf:1" in combined
    assert "TF001" in combined
    assert "infra/bad.tf:4" in combined
    assert "TF002" in combined


def test_sanity_reports_decode_error_without_leaking_contents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sanity = _load_sanity()
    bad_file = tmp_path / "broken.tf"
    bad_file.write_bytes(b"\xff\xfeinvalid_utf8")

    rc = sanity.main(["--root", str(tmp_path)])
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert rc == 1
    assert "ERROR:" in combined
    assert "cannot read file" in combined
    assert "invalid_utf8" not in combined


_BLOCKED_SHELL_COMMANDS = (
    "terraform apply",
    "terraform apply -auto-approve",
    "terraform apply plan.tfplan",
    "tofu destroy",
    "terraform import aws_s3_bucket.b bucket",
    "terraform state rm aws_s3_bucket.b",
    "terraform taint aws_instance.web",
    "terraform untaint aws_instance.web",
    "terraform force-unlock lock-id-123",
    "terraform output -json",
    "terraform output -raw db_endpoint",
    "terraform show -json",
    "terraform show -json plan.tfplan",
    "terraform show -json tfplan",
    "terraform show -json tfplan > out.json",
    "terraform show -json plan.tfplan > out.json",
    "terraform show -json tfplan | tee plan.json",
    "terraform show -json plan.tfplan | tee out.txt",
    "terraform show -json plan.tfplan | cat",
    "terraform show -json plan.tfplan | 'c'at",
    r"terraform show -json plan.tfplan | c\at",
    "terraform show -json plan.tfplan | t'ee' leak.txt",
    'terraform show -json plan.tfplan | b"ash" -c "cat > leak.txt"',
    "terraform show -json plan.tfplan | grep .",
    "terraform show -json plan.tfplan | rg .",
    "terraform show -json plan.tfplan | Select-String .",
    "terraform show -json plan.tfplan | findstr .",
    "terraform show -json plan.tfplan | Out-String",
    "t'erraform' apply",
    r"terra\form apply",
    "terraform show -json plan.tfplan | head -n 9999",
    "terraform show -json plan.tfplan | jq .",
    "terraform show -json plan.tfplan | base64",
    "terraform show -json plan.tfplan | dd of=leak.txt",
    "terraform show -json plan.tfplan | Tee-Object leak.txt",
    "terraform show -json plan.tfplan | sc leak.txt",
    "terraform show -json plan.tfplan | (tee leak.txt)",
    "terraform show -json plan.tfplan | { tee leak.txt; }",
    'terraform show -json plan.tfplan | bash -c "cat > leak.txt"',
    "terraform show -json plan.tfplan | ./plan-summary.sh &> out.json",
    "terraform show -json plan.tfplan | ./plan-summary.sh &>> out.json",
    "terraform show -json plan.tfplan | ./plan-summary.sh 1<> out.json",
    "terraform plan -out=myplan.bin",
    "terraform plan -out myplan.bin",
    "terraform plan -out=plan.tfplan > out.txt",
    "terraform plan -out=plan.tfplan &> out.txt",
    "terraform plan -var-file=plan.tfplan",
    "terraform plan plan.tfplan",
    "terraform show plan.tfplan &> leak.txt",
    "terraform show -var=plan.tfplan",
    "terraform -chdir=plan.tfplan show",
    "rm plan.tfplan > out.txt",
    "time -o plan.tfplan terraform plan",
    "time -o plan.tfplan rm dummy",
    "terraform validate && terraform apply",
    "cd dir && terraform apply",
)

_ALLOWED_SHELL_COMMANDS = (
    "terraform fmt -check",
    "terraform validate",
    "terraform plan",
    "terraform plan -out=plan.tfplan",
    "terraform plan -out=plan.tfplan > /dev/null",
    "terraform plan -out plan.tfplan > /dev/null",
    "terraform plan -out=tfplan > /dev/null",
    "tofu plan -out=envs/prod.tfplan > /dev/null",
    "terraform version",
    "terraform providers",
    "terraform init -backend=false",
    "terraform show plan.tfplan",
    "terraform show -json tfplan | ./plan-summary.sh",
    "terraform show -json plan.tfplan | plan-summary.sh -",
    "terraform show -json plan.tfplan | ../.claude/scripts/plan-summary.sh -",
    "rm plan.tfplan",
    "rm -f envs/prod.tfplan",
    "rm tfplan",
    'git commit -m "docs: forbid terraform apply"',
)

_SENSITIVE_TF_FILES = (
    "terraform.tfstate",
    "infra/terraform.tfstate.backup",
    "prod.tfvars",
    "envs/secret.tfvars.json",
    "out.tfplan",
    "infra/tfplan",
    "tfplan",
    "infra/plan.json",
)


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _BLOCKED_SHELL_COMMANDS)
def test_guard_blocks_mutating_and_extracting_shell_commands(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    reason = _assert_deny_output(out, dialect)
    assert "BLOCKED" in reason


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize("command", _ALLOWED_SHELL_COMMANDS)
def test_guard_allows_readonly_shell_commands(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    assert out == ""


@pytest.mark.parametrize(
    ("dialect", "tool", "path_key"),
    [
        ("antigravity", "read_file", "AbsolutePath"),
        ("antigravity", "write_file", "TargetFile"),
        ("antigravity", "edit_file", "TargetFile"),
        ("claude", "Read", "file_path"),
        ("claude", "Write", "file_path"),
        ("claude", "Edit", "file_path"),
        ("claude", "MultiEdit", "file_path"),
    ],
)
@pytest.mark.parametrize("file_path", _SENSITIVE_TF_FILES)
def test_guard_blocks_sensitive_terraform_file_tools(
    dialect: str,
    tool: str,
    path_key: str,
    file_path: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = (
        _antigravity_payload(tool, **{path_key: file_path})
        if dialect == "antigravity"
        else _claude_payload(tool, **{path_key: file_path})
    )
    out = _run_guard(raw, capsys)
    reason = _assert_deny_output(out, dialect)
    assert "BLOCKED" in reason


@pytest.mark.parametrize(
    ("dialect", "tool", "path_key"),
    [
        ("antigravity", "read_file", "AbsolutePath"),
        ("antigravity", "write_file", "TargetFile"),
        ("antigravity", "edit_file", "TargetFile"),
        ("claude", "Read", "file_path"),
        ("claude", "Write", "file_path"),
        ("claude", "Edit", "file_path"),
        ("claude", "MultiEdit", "file_path"),
    ],
)
def test_guard_allows_tfvars_example_file(
    dialect: str,
    tool: str,
    path_key: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = (
        _antigravity_payload(tool, **{path_key: "infra/terraform.tfvars.example"})
        if dialect == "antigravity"
        else _claude_payload(tool, **{path_key: "infra/terraform.tfvars.example"})
    )
    out = _run_guard(raw, capsys)
    assert out == ""


@pytest.mark.parametrize(
    ("raw_payload", "expected_dialect"),
    [
        ("{not valid json", "antigravity"),
        ("[]", "antigravity"),
        ('"just-a-string"', "antigravity"),
        (json.dumps({"unexpected": True}), "antigravity"),
        (json.dumps({"toolCall": {"args": {}}}), "antigravity"),
        (json.dumps({"toolCall": {"name": "run_command", "args": "bad"}}), "antigravity"),
        (json.dumps({"tool_name": "", "tool_input": {}}), "claude"),
        (json.dumps({"tool_name": "Bash", "tool_input": "bad"}), "claude"),
    ],
)
def test_guard_fails_closed_on_malformed_or_unknown_payload(
    raw_payload: str,
    expected_dialect: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = _run_guard(raw_payload, capsys)
    reason = _assert_deny_output(out, expected_dialect)
    assert "BLOCKED" in reason


def test_guard_public_api_contract() -> None:
    guard = _load_guard()
    dialect, decision = guard.evaluate(_claude_payload("Bash", command="terraform apply"))
    assert dialect == "claude"
    assert decision is not None
    assert decision.decision == "deny"

    assert guard.decide("run_command", {"CommandLine": "terraform plan"}) is None
    direct = guard.decide("Bash", {"command": "tofu destroy"})
    assert direct is not None
    assert direct.decision == "deny"


def test_guard_has_no_antigravity_runtime_literals_for_claude_export() -> None:
    assert GUARD_SCRIPT.is_file()
    source = GUARD_SCRIPT.read_text(encoding="utf-8")
    assert "Antigravity" not in source
    assert ".agents/hooks.json" not in source


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize(
    "command",
    [
        "echo $(terraform apply)",
        "echo `terraform destroy`",
        "(terraform apply)",
        "{ terraform apply; }",
        'echo "$(terraform apply)"',
        'echo "`terraform destroy`"',
    ],
)
def test_guard_blocks_subshells_and_command_groupings(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    reason = _assert_deny_output(out, dialect)
    assert "BLOCKED" in reason


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize(
    "command",
    [
        'bash -lc "terraform apply"',
        'sh -ec "terraform destroy"',
        'bash -xc "terraform apply"',
        "exec terraform apply",
        'exec bash -lc "terraform destroy"',
    ],
)
def test_guard_blocks_combined_short_flags_and_exec(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    reason = _assert_deny_output(out, dialect)
    assert "BLOCKED" in reason


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize(
    "command",
    [
        "cat terraform.tfstate",
        "cat prod.tfvars",
        "type terraform.tfstate.backup",
        "Get-Content secret.tfvars.json",
        "cp a.txt out.tfplan",
        "cp plan.tfplan /tmp/copy.bin",
        "cat tfplan",
        "cat plan.tfplan",
        "cat 'tf'plan",
        "cat plan.'tfplan'",
        r"cat tf\plan",
        "cat plan.tfpla?",
        "cat tfpla[n]",
        "strings tfplan",
        "echo x > infra/plan.json",
        "echo x > plan.tfplan",
        "rm prod.tfvars",
        "rm terraform.tfstate",
        "cat < prod.tfvars",
    ],
)
def test_guard_blocks_sensitive_tf_files_via_shell(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    reason = _assert_deny_output(out, dialect)
    assert "BLOCKED" in reason


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize(
    "command",
    [
        "cat terraform.tfvars.example",
        "Get-Content infra/terraform.tfvars.example",
    ],
)
def test_guard_allows_tfvars_example_via_shell(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    assert out == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
@pytest.mark.parametrize(
    "command",
    [
        "terraform show -json | Out-File plan.txt",
        "terraform show -json | Set-Content out.txt",
        "terraform show -json | Add-Content out.txt",
        "terraform show -json tfplan | out-file plan.txt",
    ],
)
def test_guard_blocks_powershell_file_cmdlets_with_show_json(
    dialect: str, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = (
        _antigravity_payload("run_command", CommandLine=command)
        if dialect == "antigravity"
        else _claude_payload("Bash", command=command)
    )
    out = _run_guard(raw, capsys)
    reason = _assert_deny_output(out, dialect)
    assert "BLOCKED" in reason


def test_sanity_ignore_marker_inside_string_literal_does_not_suppress(tmp_path: Path) -> None:
    sanity = _load_sanity()
    tf = tmp_path / "string_ignore.tf"
    tf.write_text(
        'resource "random_password" "db" '
        '{ length = 16; description = "x # tf-sanity: ignore false" }\n'
        'data "terraform_remote_state" "net" { backend = "x # tf-sanity: ignore false" }\n'
        'data "terraform_remote_state" "ok" { backend = "x" }  # tf-sanity: ignore motivo valido\n',
        encoding="utf-8",
    )

    findings = sanity.scan_file(tf)
    assert [(f.line, f.rule_id) for f in findings] == [(1, "TF001"), (2, "TF002")]
    assert sanity._is_suppressed('description = "x # tf-sanity: ignore false"') is False
    assert sanity._is_suppressed('description = "x"  # tf-sanity: ignore motivo valido') is True


def test_sanity_ignores_targets_resolving_outside_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sanity = _load_sanity()
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.tf"
    outside.write_text('resource "random_password" "leak" { length = 16 }\n', encoding="utf-8")

    # Relative path escaping root is ignored.
    assert sanity._collect_targets(root, [Path("../outside.tf")]) == []
    assert sanity.main(["--root", str(root), "../outside.tf"]) == 0
    assert "TERRAFORM SANITY CHECK PASSED" in capsys.readouterr().out

    # Symlink (or simulated symlink resolution) inside root pointing outside root is ignored.
    link = root / "link.tf"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        link.write_text('terraform {\n  required_version = ">= 1.11"\n}\n', encoding="utf-8")
        real_resolve = Path.resolve

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if self == link:
                return real_resolve(outside, strict=strict)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)

    assert sanity._collect_targets(root, [Path("link.tf")]) == []
    assert sanity._iter_tf_files(root) == []
    assert sanity.main(["--root", str(root), "link.tf"]) == 0
    assert "TERRAFORM SANITY CHECK PASSED" in capsys.readouterr().out


def test_sanity_ignores_nested_git_worktrees_and_repos(tmp_path: Path) -> None:
    sanity = _load_sanity()
    wt = tmp_path / "nested_wt"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: ../.git/worktrees/nested_wt\n", encoding="utf-8")
    (wt / "bad.tf").write_text(
        'resource "random_password" "leak" { length = 16 }\n', encoding="utf-8"
    )
    nested = tmp_path / "subrepo"
    (nested / ".git").mkdir(parents=True)
    (nested / "bad2.tf").write_text(
        'resource "random_password" "leak" { length = 16 }\n', encoding="utf-8"
    )

    assert sanity.scan_root(tmp_path) == []


def _tool_payload(dialect: str, tool_kind: str, value: str) -> str:
    if tool_kind == "shell":
        return (
            _antigravity_payload("run_command", CommandLine=value)
            if dialect == "antigravity"
            else _claude_payload("Bash", command=value)
        )
    if tool_kind == "read":
        return (
            _antigravity_payload("read_file", AbsolutePath=value)
            if dialect == "antigravity"
            else _claude_payload("Read", file_path=value)
        )
    return (
        _antigravity_payload("write_file", TargetFile=value)
        if dialect == "antigravity"
        else _claude_payload("Write", file_path=value)
    )


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_blocks_plan_json_in_terraform_context(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    monkeypatch.chdir(clean_dir)

    context_paths = (
        "infra/plan.json",
        "terraform/plan.json",
        "tofu/plan.json",
        ".terraform/plan.json",
    )
    for path in context_paths:
        for kind in ("read", "write"):
            reason = _assert_deny_output(
                _run_guard(_tool_payload(dialect, kind, path), capsys), dialect
            )
            assert "BLOCKED" in reason
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", f"cat {path}"), capsys), dialect
        )
        assert "BLOCKED" in reason

    for cmd in (
        "terraform plan && cat plan.json",
        "tofu validate && cat plan.json",
        "echo x > plan.json && terraform plan",
    ):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", cmd), capsys), dialect
        )
        assert "BLOCKED" in reason

    for idx, marker in enumerate(("main.tf", "main.tofu", ".terraform")):
        marker_dir = tmp_path / f"tf_ctx_{idx}"
        marker_dir.mkdir()
        if marker == ".terraform":
            (marker_dir / marker).mkdir()
        else:
            (marker_dir / marker).write_text("", encoding="utf-8")
        monkeypatch.chdir(marker_dir)
        for kind in ("read", "write"):
            reason = _assert_deny_output(
                _run_guard(_tool_payload(dialect, kind, "plan.json"), capsys), dialect
            )
            assert "BLOCKED" in reason
        for cmd in ("cat plan.json", "echo x > plan.json"):
            reason = _assert_deny_output(
                _run_guard(_tool_payload(dialect, "shell", cmd), capsys), dialect
            )
            assert "BLOCKED" in reason


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_allows_plan_json_outside_terraform_context(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    monkeypatch.chdir(clean_dir)

    allowed_paths = (
        "specs/minha-feature/plan.json",
        ".system_generated/swarm/plan.json",
        "plan.json",
    )
    for path in allowed_paths:
        for kind in ("read", "write"):
            assert _run_guard(_tool_payload(dialect, kind, path), capsys) == ""
        assert _run_guard(_tool_payload(dialect, "shell", f"cat {path}"), capsys) == ""
    assert _run_guard(_tool_payload(dialect, "shell", "echo x > plan.json"), capsys) == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_keeps_unconditional_blocks(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    monkeypatch.chdir(clean_dir)

    blocked_paths = (
        "specs/terraform.tfstate",
        "specs/terraform.tfstate.backup",
        "specs/prod.tfvars",
        "specs/prod.tfvars.json",
        "specs/tfplan",
        "specs/out.tfplan",
    )
    for path in blocked_paths:
        for kind in ("read", "write"):
            reason = _assert_deny_output(
                _run_guard(_tool_payload(dialect, kind, path), capsys), dialect
            )
            assert "BLOCKED" in reason
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", f"cat {path}"), capsys), dialect
        )
        assert "BLOCKED" in reason

    for allowed in ("infra/terraform.tfvars.example", "terraform.tfvars.example"):
        for kind in ("read", "write"):
            assert _run_guard(_tool_payload(dialect, kind, allowed), capsys) == ""
        assert _run_guard(_tool_payload(dialect, "shell", f"cat {allowed}"), capsys) == ""


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_plan_json_traversal_symlink_and_glob(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace = tmp_path / "ws"
    (workspace / "infra").mkdir(parents=True)
    (workspace / "specs" / "minha-feature").mkdir(parents=True)
    monkeypatch.chdir(workspace)

    deny_cases = (
        "specs/../infra/plan.json",
        "infra/plan.json.",
        "infra/plan.jso?",
        "infra/pla*.json",
    )
    for path in deny_cases:
        for kind in ("read", "write"):
            reason = _assert_deny_output(
                _run_guard(_tool_payload(dialect, kind, path), capsys), dialect
            )
            assert "BLOCKED" in reason
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", f"cat {path}"), capsys), dialect
        )
        assert "BLOCKED" in reason

    allow_cases = (
        "infra/../specs/minha-feature/plan.json",
        "specs/minha-feature/plan.json.",
        "specs/minha-feature/plan.jso?",
        "specs/minha-feature/pla*.json",
    )
    for path in allow_cases:
        for kind in ("read", "write"):
            assert _run_guard(_tool_payload(dialect, kind, path), capsys) == ""
        assert _run_guard(_tool_payload(dialect, "shell", f"cat {path}"), capsys) == ""

    infra_target = workspace / "infra" / "plan.json"
    infra_target.write_text("{}", encoding="utf-8")
    symlink_dir = workspace / "specs" / "swarm"
    symlink_dir.mkdir(parents=True)
    link_path = symlink_dir / "plan.json"
    orig_realpath = os.path.realpath

    try:
        link_path.symlink_to(infra_target)
    except (OSError, NotImplementedError):
        link_path.write_text("{}", encoding="utf-8")

        def fake_realpath_symlink(path: str | os.PathLike[str], *, strict: bool = False) -> str:
            if Path(os.fspath(path)) == link_path:
                return str(infra_target)
            return orig_realpath(os.fspath(path), strict=strict)

        monkeypatch.setattr(os.path, "realpath", fake_realpath_symlink)

    for kind in ("read", "write"):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, kind, "specs/swarm/plan.json"), capsys), dialect
        )
        assert "BLOCKED" in reason
    reason = _assert_deny_output(
        _run_guard(_tool_payload(dialect, "shell", "cat specs/swarm/plan.json"), capsys), dialect
    )
    assert "BLOCKED" in reason

    err_dir = workspace / "specs" / "err_dir"
    err_dir.mkdir(parents=True)
    err_plan = err_dir / "plan.json"
    err_plan.write_text("{}", encoding="utf-8")

    def fake_realpath_oserror(path: str | os.PathLike[str], *, strict: bool = False) -> str:
        if Path(os.fspath(path)) == err_plan:
            raise OSError("simulated realpath failure")
        return orig_realpath(os.fspath(path), strict=strict)

    monkeypatch.setattr(os.path, "realpath", fake_realpath_oserror)
    reason = _assert_deny_output(
        _run_guard(_tool_payload(dialect, "read", "specs/err_dir/plan.json"), capsys), dialect
    )
    assert "BLOCKED" in reason
    reason = _assert_deny_output(
        _run_guard(_tool_payload(dialect, "shell", "cat specs/err_dir/plan.json"), capsys), dialect
    )
    assert "BLOCKED" in reason


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_propagates_effective_cwd_and_unparseable_plan_json(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_dir = tmp_path / "clean"
    (clean_dir / "specs" / "minha-feature").mkdir(parents=True)
    monkeypatch.chdir(clean_dir)

    deny_cmds = (
        "cd infra && cat plan.json",
        "cd terraform; type plan.json",
        "pushd infra; Get-Content plan.json",
        "Set-Location infra; Get-Content plan.json",
        "sl infra; Get-Content plan.json",
        "chdir infra && type plan.json",
        "env -C infra cat plan.json",
        "env -Cinfra cat plan.json",
        "env --chdir=infra cat plan.json",
        "cd $dir && cat plan.json",
        "cd %DIR% && type plan.json",
        "cd $(pwd) && cat plan.json",
        "pushd $dir; Get-Content plan.json",
        "Set-Location $dir; Get-Content plan.json",
        "env -C $dir cat plan.json",
        'cd infra && cat "plan.json',
        'cd infra;cat "plan.json;" "unterminated',
        'pushd $dir && cat "plan.json',
        'Set-Location $d; Get-Content "plan.json',
    )
    for cmd in deny_cmds:
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", cmd), capsys), dialect
        )
        assert "BLOCKED" in reason, cmd

    allow_cmds = (
        "cd infra && ls",
        "env -C infra ls",
        "env -Cspecs cat plan.json",
        "cd specs/minha-feature && cat plan.json",
    )
    for cmd in allow_cmds:
        assert _run_guard(_tool_payload(dialect, "shell", cmd), capsys) == "", cmd


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_handles_git_ref_prefix_and_windows_drive_letter(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    monkeypatch.chdir(clean_dir)

    for cmd in (
        "git show HEAD:infra/plan.json",
        "git show origin/main:infra/plan.json",
        "git show abc123:infra/plan.json",
        "git show HEAD:terraform/plan.json",
        "git cat-file -p HEAD:infra/plan.json",
    ):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", cmd), capsys), dialect
        )
        assert "BLOCKED" in reason, cmd

    assert (
        _run_guard(_tool_payload(dialect, "shell", "git show HEAD:specs/feature/plan.json"), capsys)
        == ""
    )

    for kind in ("read", "write"):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, kind, r"C:\repo\infra\plan.json"), capsys), dialect
        )
        assert "BLOCKED" in reason
        assert (
            _run_guard(_tool_payload(dialect, kind, r"C:\repo\specs\feature\plan.json"), capsys)
            == ""
        )


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_checks_cwd_segments_for_relative_plan_json(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    infra_dir = tmp_path / "repo" / "infra"
    infra_dir.mkdir(parents=True)
    specs_dir = tmp_path / "repo" / "specs" / "minha-feature"
    specs_dir.mkdir(parents=True)
    monkeypatch.chdir(infra_dir)

    guard = _load_guard()
    assert guard._is_terraform_context_path("out/plan.json", cwd=Path("/repo/infra")) is True

    for kind in ("read", "write"):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, kind, "out/plan.json"), capsys), dialect
        )
        assert "BLOCKED" in reason
    reason = _assert_deny_output(
        _run_guard(_tool_payload(dialect, "shell", "cat out/plan.json"), capsys), dialect
    )
    assert "BLOCKED" in reason

    for cmd in (
        "pushd /tmp; popd; cat plan.json",
        "popd; cat plan.json",
    ):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", cmd), capsys), dialect
        )
        assert "BLOCKED" in reason, cmd

    assert (
        _run_guard(
            _tool_payload(dialect, "shell", "pushd ../specs/minha-feature; cat plan.json"),
            capsys,
        )
        == ""
    )
    assert (
        _run_guard(_tool_payload(dialect, "read", "../specs/minha-feature/plan.json"), capsys) == ""
    )
    assert (
        _run_guard(_tool_payload(dialect, "shell", "cat ../specs/minha-feature/plan.json"), capsys)
        == ""
    )
    assert (
        _run_guard(_tool_payload(dialect, "shell", "git show HEAD:specs/feature/plan.json"), capsys)
        == ""
    )


@pytest.mark.parametrize("dialect", ["antigravity", "claude"])
def test_guard_plan_json_trailing_slash_globs_and_subshell_tf(
    dialect: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_dir = tmp_path / "clean"
    (clean_dir / "infra").mkdir(parents=True)
    (clean_dir / "specs").mkdir(parents=True)
    monkeypatch.chdir(clean_dir)

    for cmd in (
        "cat infra/plan.json/",
        "cat inf*/plan.json",
        "cat ter*/plan.json",
        "cat tof*/plan.json",
        "cat infra/p*.json",
        "cat infra/p*an.json",
        "cat infra/*.json",
        "echo $(terraform version); cat plan.json",
        "echo $(echo $(terraform version)); cat plan.json",
    ):
        reason = _assert_deny_output(
            _run_guard(_tool_payload(dialect, "shell", cmd), capsys), dialect
        )
        assert "BLOCKED" in reason, cmd

    for path in ("infra/plan.json/", "inf*/plan.json", "infra/p*.json", "infra/p*an.json"):
        for kind in ("read", "write"):
            reason = _assert_deny_output(
                _run_guard(_tool_payload(dialect, kind, path), capsys), dialect
            )
            assert "BLOCKED" in reason, (kind, path)

    for cmd in (
        "cat *.json",
        "cat specs/p*.json",
        "cat infra/config.json",
        "echo $(echo ok); cat plan.json",
    ):
        assert _run_guard(_tool_payload(dialect, "shell", cmd), capsys) == "", cmd
