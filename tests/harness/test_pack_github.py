"""Tests for the github pack static workflow lint gate (check_github_workflows.py)."""

from __future__ import annotations

import ast
import importlib.util
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol, cast

import config
import pytest
import verify

SCRIPT_PATH = (
    config.REPO_ROOT / "harness" / "packs" / "github" / "scripts" / "check_github_workflows.py"
)
SHA40 = "3d3c42e5aac5ba805825da76410c181273ba90b1"
SHA40_ALT = "c18668ad3cf93ea998bef934396af7bb5c839dc7"
DOCKER_SHA256 = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


class _ViolationProto(Protocol):
    rel: str
    line: int
    rule: str
    message: str
    severity: str

    def format(self) -> str: ...


class _WorkflowLintModule(Protocol):
    Violation: Callable[..., _ViolationProto]

    def lint_workflow_text(
        self,
        text: str,
        rel: str,
        *,
        strict_finops: bool = False,
    ) -> list[_ViolationProto]: ...

    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_module() -> _WorkflowLintModule:
    assert SCRIPT_PATH.is_file(), f"missing script: {SCRIPT_PATH}"
    spec = importlib.util.spec_from_file_location("check_github_workflows", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_github_workflows"] = module
    spec.loader.exec_module(module)
    return cast(_WorkflowLintModule, module)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_github_pack_registers_workflows_lint() -> None:
    pack = config.load_pack(config.REPO_ROOT, "github")
    gates = {gate.name: gate for gate in pack.gates}

    assert "github-workflows-lint" in gates
    gate = gates["github-workflows-lint"]
    assert gate.group == "stack"
    assert gate.fast is True
    assert gate.timeout == 120
    assert gate.requires_glob == ".github/workflows/*.y*ml"
    assert gate.command == (
        "python",
        "harness/packs/github/scripts/check_github_workflows.py",
    )


def test_workflows_lint_valid_yml_and_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_module()
    write(
        tmp_path / ".github" / "workflows" / "ci.yml",
        f"""\
name: ci
on: [push]
permissions: read-all

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40} # v7.0.1
        with:
          persist-credentials: false
      - uses: ./local/actions/setup
      - uses: docker://ghcr.io/org/app@sha256:{DOCKER_SHA256}
""",
    )
    write(
        tmp_path / ".github" / "workflows" / "deploy.yaml",
        f"""\
name: deploy
on: [workflow_dispatch]

jobs:
  reusable:
    permissions: {{ contents: read }}
    uses: org/repo/.github/workflows/release.yml@{SHA40_ALT}
""",
    )
    monkeypatch.chdir(tmp_path)

    code = mod.main([])
    out = capsys.readouterr().out

    assert code == 0, out
    assert "PASSED" in out


@pytest.mark.parametrize(
    ("workflow_text", "expected_code", "expected_rule"),
    [
        pytest.param(
            f"""\
name: short-sha
on: [push]
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@a1b2c3d
""",
            1,
            "unpinned-action",
            id="short_sha",
        ),
        pytest.param(
            """\
name: mutable-tag-v4
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v4
""",
            1,
            "unpinned-action",
            id="mutable_tag_v4",
        ),
        pytest.param(
            """\
name: mutable-tag-main
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: org/custom-action@main
""",
            1,
            "unpinned-action",
            id="mutable_tag_main",
        ),
        pytest.param(
            f"""\
name: write-all-top
on: [push]
permissions: write-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            "permissions-write-all",
            id="write_all_top",
        ),
        pytest.param(
            f"""\
name: write-all-job
on: [push]
jobs:
  build:
    permissions: write-all
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            "permissions-write-all",
            id="write_all_job",
        ),
        pytest.param(
            f"""\
name: missing-perms
on: [push]
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            "missing-permissions",
            id="missing_permissions_everywhere",
        ),
        pytest.param(
            f"""\
name: partial-perms
on: [push]
jobs:
  lint:
    permissions: read-all
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            "missing-permissions",
            id="missing_permissions_one_of_two_jobs",
        ),
        pytest.param(
            f"""\
name: checkout-no-persist
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout
        uses: actions/checkout@{SHA40}
        with:
          fetch-depth: 0
""",
            1,
            "checkout-persist-credentials",
            id="checkout_without_persist_credentials_false",
        ),
        pytest.param(
            f"""\
name: checkout-persist-true
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: true
""",
            1,
            "checkout-persist-credentials",
            id="checkout_with_persist_credentials_true",
        ),
        pytest.param(
            f"""\
name: tab-indent
on: [push]
permissions: read-all
jobs:
\tbuild:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            "no-tab",
            id="tab_indentation",
        ),
        pytest.param(
            """\
name: block-scalar-run
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: |
          # uses: actions/checkout@v4
          echo "permissions: write-all"
          \techo "tab inside script body"
        if: always()
""",
            0,
            "",
            id="block_scalar_ignores_uses_and_permissions_and_tab",
        ),
        pytest.param(
            """\
name: allow-inline
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v5 # workflow-lint: allow unpinned-action - internal mirror
""",
            0,
            "",
            id="allow_inline_with_reason",
        ),
        pytest.param(
            f"""\
name: allow-previous-line
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      # workflow-lint: allow checkout-persist-credentials - push tag needs GITHUB_TOKEN
      - uses: actions/checkout@{SHA40}
""",
            0,
            "",
            id="allow_previous_line_with_reason",
        ),
        pytest.param(
            """\
name: allow-without-reason
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v5 # workflow-lint: allow unpinned-action
""",
            1,
            "unpinned-action",
            id="allow_without_reason_still_fails",
        ),
    ],
)
def test_workflows_lint_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    expected_code: int,
    expected_rule: str,
) -> None:
    mod = _load_module()
    write(tmp_path / ".github" / "workflows" / "test.yml", workflow_text)
    monkeypatch.chdir(tmp_path)

    code = mod.main([])
    out = capsys.readouterr().out

    assert code == expected_code, out
    if expected_rule:
        assert f"[{expected_rule}]" in out
        assert ".github/workflows/test.yml:" in out


def test_workflows_lint_skips_when_no_workflows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_module()
    write(tmp_path / "README.md", "# empty repo\n")
    monkeypatch.chdir(tmp_path)

    assert mod.main([]) == 0

    pack = config.load_pack(config.REPO_ROOT, "github")
    gate = next(g for g in pack.gates if g.name == "github-workflows-lint")
    ran: list[str] = []

    def fake_runner(cmd: Sequence[str], _timeout: int) -> verify.RunResult:
        ran.append(" ".join(cmd))
        return verify.RunResult(0, "")

    ok, report = verify.run_gates((gate,), fake_runner, root=tmp_path)

    assert ok
    assert ran == []
    assert "SKIPPED: github-workflows-lint" in report


def test_workflows_lint_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_module()
    bad_file = tmp_path / ".github" / "workflows" / "broken.yml"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_bytes(b"\x80\x81\xffinvalid-utf8")
    monkeypatch.chdir(tmp_path)

    assert mod.main([]) == 2
    assert "broken.yml" in capsys.readouterr().out
    assert mod.main(["does/not/exist.yml"]) == 2


@pytest.mark.parametrize(
    ("workflow_text", "expected_code", "expected_rules"),
    [
        pytest.param(
            f"""\
name: checkout-mixed-case
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: Actions/Checkout@{SHA40}
""",
            1,
            ("checkout-persist-credentials",),
            id="checkout_case_insensitive_missing_persist",
        ),
        pytest.param(
            f"""\
name: checkout-upper-case-ok
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: ACTIONS/CHECKOUT@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            (),
            id="checkout_case_insensitive_with_persist_false",
        ),
        pytest.param(
            f"""\
name: flow-persist-prefix-hyphen
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ foo-persist-credentials: false }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_persist_prefix_hyphen_rejected",
        ),
        pytest.param(
            f"""\
name: flow-persist-prefix-underscore
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ foo_persist-credentials: false }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_persist_prefix_underscore_rejected",
        ),
        pytest.param(
            f"""\
name: flow-persist-double-quoted
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ "persist-credentials": false }}
""",
            0,
            (),
            id="flow_persist_double_quoted_key_allowed",
        ),
        pytest.param(
            f"""\
name: flow-persist-single-quoted
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ 'persist-credentials': false }}
""",
            0,
            (),
            id="flow_persist_single_quoted_key_allowed",
        ),
        pytest.param(
            """\
name: flow-step-unpinned-checkout
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - { uses: actions/checkout@v4 }
""",
            1,
            ("unpinned-action", "checkout-persist-credentials"),
            id="flow_step_unpinned_checkout_reports_both",
        ),
        pytest.param(
            f"""\
name: flow-step-pinned-no-persist
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {{ uses: actions/checkout@{SHA40} }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_step_pinned_checkout_missing_persist",
        ),
        pytest.param(
            f"""\
name: flow-step-pinned-persist-false
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {{ uses: actions/checkout@{SHA40}, with: {{ persist-credentials: false }} }}
""",
            0,
            (),
            id="flow_step_pinned_checkout_with_persist_false",
        ),
        pytest.param(
            f"""\
name: flow-step-pinned-quoted-persist-false
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {{ uses: actions/checkout@{SHA40}, with: {{ "persist-credentials": false }} }}
""",
            0,
            (),
            id="flow_step_pinned_checkout_with_quoted_persist_false",
        ),
        pytest.param(
            f"""\
name: flow-step-pinned-spoofed-persist
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {{ uses: actions/checkout@{SHA40}, with: {{ foo-persist-credentials: false }} }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_step_pinned_checkout_spoofed_persist",
        ),
        pytest.param(
            f"""\
name: flow-step-multiline-ok
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {{
          uses: actions/checkout@{SHA40},
          with: {{
            persist-credentials: false
          }}
        }}
""",
            0,
            (),
            id="flow_step_multiline_valid",
        ),
        pytest.param(
            """\
name: flow-step-multiline-unpinned
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {
          uses: actions/checkout@v4
        }
""",
            1,
            ("unpinned-action", "checkout-persist-credentials"),
            id="flow_step_multiline_unpinned_reports_both",
        ),
        pytest.param(
            f"""\
name: perms-write-all-upper
on: [push]
permissions: WRITE-ALL
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("permissions-write-all",),
            id="permissions_write_all_uppercase",
        ),
        pytest.param(
            f"""\
name: perms-write-all-anchor
on: [push]
permissions: &p write-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("permissions-write-all",),
            id="permissions_write_all_with_anchor",
        ),
        pytest.param(
            f"""\
name: perms-write-all-tag
on: [push]
permissions: !!str write-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("permissions-write-all",),
            id="permissions_write_all_with_tag",
        ),
        pytest.param(
            f"""\
name: perms-write-all-quoted-space
on: [push]
permissions: "write-all "
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("permissions-write-all",),
            id="permissions_write_all_quoted_trailing_space",
        ),
        pytest.param(
            f"""\
name: perms-empty-top-comment
on: [push]
permissions:
  # none
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("missing-permissions",),
            id="permissions_empty_top_comment_only",
        ),
        pytest.param(
            f"""\
name: perms-empty-job-comment
on: [push]
jobs:
  build:
    permissions:
      # none
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("missing-permissions",),
            id="permissions_empty_job_comment_only",
        ),
        pytest.param(
            f"""\
name: perms-empty-flow-object
on: [push]
permissions: {{}}
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            0,
            (),
            id="permissions_empty_flow_object_is_valid",
        ),
        pytest.param(
            f"""\
name: tab-after-dash
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      -\tuses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            ("no-tab",),
            id="tab_after_dash_detected",
        ),
        pytest.param(
            """\
name: tab-after-dash-unpinned
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      -\tuses: astral-sh/setup-uv@v4
""",
            1,
            ("no-tab", "unpinned-action"),
            id="tab_after_dash_still_checks_uses",
        ),
        pytest.param(
            """\
name: allow-too-short-reason
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v5 # workflow-lint: allow unpinned-action - ok
""",
            1,
            ("unpinned-action",),
            id="allow_reason_too_short_rejected",
        ),
        pytest.param(
            """\
name: allow-single-char-reason
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v5 # workflow-lint: allow unpinned-action - x
""",
            1,
            ("unpinned-action",),
            id="allow_reason_single_char_rejected",
        ),
        pytest.param(
            f"""\
name: flow-persist-in-note-trailing-space
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ note: "persist-credentials: false " }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_persist_spoofed_in_note_trailing_space",
        ),
        pytest.param(
            f"""\
name: flow-persist-in-note-suffix
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ note: "persist-credentials: false foo" }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_persist_spoofed_in_note_suffix",
        ),
        pytest.param(
            f"""\
name: flow-persist-in-note-comma
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ note: "persist-credentials: false, ok" }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_persist_spoofed_in_note_comma",
        ),
        pytest.param(
            f"""\
name: flow-persist-duplicate-last-true
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ persist-credentials: false, persist-credentials: true }}
""",
            1,
            ("checkout-persist-credentials",),
            id="flow_persist_duplicate_last_key_wins_true",
        ),
        pytest.param(
            f"""\
name: flow-persist-duplicate-last-false
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ persist-credentials: true, persist-credentials: false }}
""",
            0,
            (),
            id="flow_persist_duplicate_last_key_wins_false",
        ),
        pytest.param(
            f"""\
name: flow-persist-bool-tag
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ persist-credentials: !bool false }}
""",
            0,
            (),
            id="flow_persist_bool_tag_false_allowed",
        ),
        pytest.param(
            f"""\
name: flow-persist-quoted-no-space
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA40}
        with: {{ "persist-credentials":false }}
""",
            0,
            (),
            id="flow_persist_quoted_key_no_space_allowed",
        ),
        pytest.param(
            f"""\
name: perms-job-multiline-write-all
on: [push]
permissions: read-all
jobs:
  b:
    permissions:
      write-all
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("permissions-write-all",),
            id="permissions_job_multiline_scalar_write_all",
        ),
        pytest.param(
            f"""\
name: perms-top-anchor-multiline-write-all
on: [push]
permissions: &p
  write-all
jobs:
  b:
    permissions: read-all
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
""",
            1,
            ("permissions-write-all",),
            id="permissions_top_anchor_multiline_scalar_write_all",
        ),
        pytest.param(
            """\
name: flow-step-quoted-uses-no-space
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - {"uses":"actions/checkout@v4"}
""",
            1,
            ("unpinned-action", "checkout-persist-credentials"),
            id="flow_step_quoted_key_no_space_reports_both",
        ),
    ],
)
def test_workflows_lint_audit_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    expected_code: int,
    expected_rules: tuple[str, ...],
) -> None:
    mod = _load_module()
    write(tmp_path / ".github" / "workflows" / "test.yml", workflow_text)
    monkeypatch.chdir(tmp_path)

    code = mod.main([])
    out = capsys.readouterr().out

    assert code == expected_code, out
    for rule in expected_rules:
        assert f"[{rule}]" in out, out
        assert ".github/workflows/test.yml:" in out


def test_pack_github_stdlib_only() -> None:
    tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".", 1)[0])

    assert "yaml" not in imported
    non_stdlib = sorted(name for name in imported if name not in sys.stdlib_module_names)
    assert non_stdlib == []


def test_violation_format_error_and_warning() -> None:
    mod = _load_module()
    err = mod.Violation("ci.yml", 12, "FINOPS-001", "duplicate trigger", "error")
    default_err = mod.Violation("ci.yml", 12, "FINOPS-001", "duplicate trigger")
    warn = mod.Violation("ci.yml", 15, "FINOPS-008", "mutable runner", "warning")

    assert err.format() == "ci.yml:12: [FINOPS-001] duplicate trigger"
    assert default_err.format() == "ci.yml:12: [FINOPS-001] duplicate trigger"
    assert warn.format() == "ci.yml:15: [warning] [FINOPS-008] mutable runner"


def test_finops_strict_mode_and_allow_case_insensitive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_module()
    warn_only = tmp_path / ".github" / "workflows" / "warn.yml"
    write(
        warn_only,
        f"""\
name: warn-only
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
    )
    monkeypatch.chdir(tmp_path)

    assert mod.main([]) == 0
    warn_out = capsys.readouterr().out
    assert "[warning] [FINOPS-008]" in warn_out

    assert mod.main(["--strict-finops"]) == 1
    strict_out = capsys.readouterr().out
    assert "[FINOPS-008]" in strict_out

    allow_upper = f"""\
name: allow-upper
on: [push]
permissions: read-all
jobs:
  build:
    # workflow-lint: allow FINOPS-008 - legacy runner required
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
"""
    assert mod.lint_workflow_text(allow_upper, ".github/workflows/a.yml") == []

    allow_lower = f"""\
name: allow-lower
on: [push]
permissions: read-all
jobs:
  build:
    # workflow-lint: allow finops-008 - legacy runner required
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
"""
    assert mod.lint_workflow_text(allow_lower, ".github/workflows/b.yml") == []

    allow_short = f"""\
name: allow-short
on: [push]
permissions: read-all
jobs:
  build:
    # workflow-lint: allow finops-008 - no
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
"""
    short_violations = mod.lint_workflow_text(allow_short, ".github/workflows/c.yml")
    assert [v.rule for v in short_violations] == ["FINOPS-008"]


def test_finops_error_always_fails_even_without_strict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_module()
    write(
        tmp_path / ".github" / "workflows" / "err.yml",
        f"""\
name: err-always
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: windows-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
    )
    monkeypatch.chdir(tmp_path)

    assert mod.main([]) == 1
    assert mod.main(["--strict-finops"]) == 1


def _run_lint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filename: str,
    text: str,
    *,
    strict: bool = False,
) -> tuple[int, str]:
    mod = _load_module()
    write(tmp_path / ".github" / "workflows" / filename, text)
    monkeypatch.chdir(tmp_path)
    argv = ["--strict-finops"] if strict else []
    code = mod.main(argv)
    return code, capsys.readouterr().out


@pytest.mark.parametrize(
    ("workflow_text", "expected_code", "expect_rule"),
    [
        pytest.param(
            f"""\
name: dup-flow-list
on: [push, pull_request]
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_flow_list_error",
        ),
        pytest.param(
            f"""\
name: dup-quoted-on
"on": [push, pull_request]
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_quoted_on_error",
        ),
        pytest.param(
            f"""\
name: dup-feat-branch
on:
  push:
    branches: [main, "feat/*"]
  pull_request:
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_feat_branch_error",
        ),
        pytest.param(
            f"""\
name: dup-wildcard-branch
on:
  push:
    branches: ["*"]
  pull_request:
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_wildcard_branch_error",
        ),
        pytest.param(
            f"""\
name: dup-branches-ignore
on:
  push:
    branches-ignore: [docs]
  pull_request:
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_branches_ignore_without_branches_error",
        ),
        pytest.param(
            f"""\
name: push-main-only
on:
  push:
    branches: [main]
  pull_request:
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_001_protected_main_clean",
        ),
        pytest.param(
            f"""\
name: push-protected-set
on:
  push:
    branches:
      - master
      - "release/*"
      - "release/**"
      - "hotfix/*"
  pull_request:
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_001_protected_branches_clean",
        ),
        pytest.param(
            f"""\
name: push-tags
on:
  push:
    tags: ["v*"]
  pull_request:
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_001_push_tags_clean",
        ),
        pytest.param(
            f"""\
name: dup-block-seq-indented
on:
  - push
  - pull_request
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_block_seq_indented_error",
        ),
        pytest.param(
            f"""\
name: dup-block-seq-flush
on:
- push
- pull_request
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_001_block_seq_flush_error",
        ),
        pytest.param(
            f"""\
name: dup-allowed
# workflow-lint: allow finops-001 - intentional dual branch check
on: [push, pull_request]
concurrency:
  group: ci-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_001_allow_clean",
        ),
    ],
)
def test_finops_001_duplicate_triggers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    expected_code: int,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=True)
    assert code == expected_code, out
    assert ("[FINOPS-001]" in out) is expect_rule, out


@pytest.mark.parametrize(
    ("workflow_text", "strict", "expected_code", "expected_severity", "expect_rule"),
    [
        pytest.param(
            f"""\
name: pr-no-concurrency
on: [pull_request]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            1,
            "error",
            True,
            id="finops_002_pr_only_error",
        ),
        pytest.param(
            f"""\
name: mixed-no-concurrency
on:
  push:
    branches: [main]
  pull_request:
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            0,
            "warning",
            True,
            id="finops_002_mixed_warning_default",
        ),
        pytest.param(
            f"""\
name: mixed-no-concurrency-strict
on:
  push:
    branches: [main]
  pull_request:
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            1,
            "warning",
            True,
            id="finops_002_mixed_strict_fails",
        ),
        pytest.param(
            f"""\
name: pr-cancel-true
on: pull_request
concurrency:
  group: pr-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            0,
            "",
            False,
            id="finops_002_cancel_true_clean",
        ),
        pytest.param(
            f"""\
name: pr-cancel-expr
on: [pull_request]
concurrency:
  group: pr-${{{{ github.ref }}}}
  cancel-in-progress: ${{{{ github.ref != 'refs/heads/main' }}}}
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            0,
            "",
            False,
            id="finops_002_cancel_expr_clean",
        ),
        pytest.param(
            f"""\
name: pr-cancel-false
on: [pull_request]
concurrency:
  group: pr-${{{{ github.ref }}}}
  cancel-in-progress: false
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            1,
            "error",
            True,
            id="finops_002_cancel_false_error",
        ),
        pytest.param(
            f"""\
name: pr-cancel-expr-false-nospace
on: [pull_request]
concurrency:
  group: pr-${{{{ github.ref }}}}
  cancel-in-progress: ${{{{false}}}}
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            1,
            "error",
            True,
            id="finops_002_cancel_expr_false_nospace_error",
        ),
        pytest.param(
            f"""\
name: pr-cancel-expr-false-multispace
on: [pull_request]
concurrency:
  group: pr-${{{{ github.ref }}}}
  cancel-in-progress: ${{{{  false  }}}}
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            1,
            "error",
            True,
            id="finops_002_cancel_expr_false_multispace_error",
        ),
        pytest.param(
            f"""\
name: pr-block-seq-indented
on:
  - pull_request
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            1,
            "error",
            True,
            id="finops_002_block_seq_indented_error",
        ),
        pytest.param(
            f"""\
name: pr-block-seq-flush
on:
- pull_request
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            1,
            "error",
            True,
            id="finops_002_block_seq_flush_error",
        ),
        pytest.param(
            f"""\
name: pr-job-level-concurrency
on: [pull_request]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    concurrency:
      group: a-${{{{ github.ref }}}}
      cancel-in-progress: true
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
  b:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    concurrency: {{ group: b-${{{{ github.ref }}}}, cancel-in-progress: true }}
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            0,
            "",
            False,
            id="finops_002_all_jobs_cancellable_clean",
        ),
        pytest.param(
            f"""\
name: pr-with-environment
on: [pull_request]
permissions: read-all
jobs:
  preview:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    environment: staging
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            0,
            "",
            False,
            id="finops_002_environment_exempt",
        ),
        pytest.param(
            f"""\
name: reusable-only
on: [workflow_call]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            0,
            "",
            False,
            id="finops_002_workflow_call_only_exempt",
        ),
        pytest.param(
            f"""\
name: pr-allowed
# workflow-lint: allow FINOPS-002 - serial queue needed for state
on: [pull_request]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            True,
            0,
            "",
            False,
            id="finops_002_allow_clean",
        ),
    ],
)
def test_finops_002_concurrency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    strict: bool,
    expected_code: int,
    expected_severity: str,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-002]" in out) is expect_rule, out
    if expected_severity == "warning":
        assert "[warning] [FINOPS-002]" in out, out


@pytest.mark.parametrize(
    ("workflow_text", "strict", "expected_code", "expect_rule"),
    [
        pytest.param(
            f"""\
name: uv-cache-false
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: false
          prune-cache: true
""",
            True,
            1,
            True,
            id="finops_003_uv_enable_cache_false",
        ),
        pytest.param(
            f"""\
name: uv-missing-prune
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: true
""",
            False,
            0,
            True,
            id="finops_003_uv_missing_prune_cache_warning",
        ),
        pytest.param(
            f"""\
name: uv-prune-false
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: auto
          prune-cache: false
""",
            True,
            1,
            True,
            id="finops_003_uv_prune_cache_false",
        ),
        pytest.param(
            f"""\
name: uv-auto-prune
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: auto
          prune-cache: true
""",
            True,
            0,
            False,
            id="finops_003_uv_auto_prune_true_clean",
        ),
        pytest.param(
            f"""\
name: uv-true-prune
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: true
          prune-cache: true
""",
            True,
            0,
            False,
            id="finops_003_uv_true_prune_true_clean",
        ),
        pytest.param(
            f"""\
name: node-subdir-no-cache
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/setup-node@{SHA40}
        working-directory: frontend
""",
            True,
            1,
            True,
            id="finops_003_node_nonroot_without_cache",
        ),
        pytest.param(
            f"""\
name: node-defaults-subdir-no-dep-path
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    defaults:
      run:
        working-directory: apps/web
    steps:
      - uses: actions/setup-node@{SHA40}
        with:
          cache: npm
""",
            True,
            1,
            True,
            id="finops_003_node_nonroot_missing_dep_path",
        ),
        pytest.param(
            f"""\
name: node-root-no-cache
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/setup-node@{SHA40}
""",
            True,
            0,
            False,
            id="finops_003_node_root_without_cache_clean",
        ),
        pytest.param(
            f"""\
name: node-oidc-publish-exempt
on: [push]
permissions:
  contents: read
  id-token: write
jobs:
  publish:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/setup-node@{SHA40}
        working-directory: packages/sdk
        with:
          package-manager-cache: false
      - run: npm publish --provenance
""",
            True,
            0,
            False,
            id="finops_003_node_oidc_publish_exempt",
        ),
        pytest.param(
            f"""\
name: node-oidc-publish-no-pkg-cache-exempt
on: [push]
permissions:
  contents: read
  id-token: write
jobs:
  publish:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/setup-node@{SHA40}
        working-directory: web
      - run: npm publish --provenance
""",
            True,
            0,
            False,
            id="finops_003_node_oidc_publish_without_pkg_cache_flag_exempt",
        ),
        pytest.param(
            f"""\
name: node-pkg-cache-false-no-oidc-exempt
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/setup-node@{SHA40}
        working-directory: web
        with:
          package-manager-cache: false
""",
            True,
            0,
            False,
            id="finops_003_node_pkg_cache_false_without_oidc_exempt",
        ),
        pytest.param(
            f"""\
name: uv-oidc-publish-exempt
on: [push]
permissions: read-all
jobs:
  publish:
    permissions:
      contents: read
      id-token: write
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: false
      - run: uv publish
""",
            True,
            0,
            False,
            id="finops_003_uv_oidc_publish_exempt",
        ),
        pytest.param(
            f"""\
name: uv-cache-allowed
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      # workflow-lint: allow FINOPS-003 - clean room build requires no cache
      - uses: astral-sh/setup-uv@{SHA40_ALT}
        with:
          enable-cache: false
""",
            True,
            0,
            False,
            id="finops_003_allow_clean",
        ),
    ],
)
def test_finops_003_cache_hygiene(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    strict: bool,
    expected_code: int,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-003]" in out) is expect_rule, out


@pytest.mark.parametrize(
    ("filename", "workflow_text", "expected_code", "expect_rule"),
    [
        pytest.param(
            "deploy.yml",
            f"""\
name: app
on: [push]
permissions: read-all
jobs:
  ship:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_004_deploy_filename_on_push_error",
        ),
        pytest.param(
            "ship.yml",
            f"""\
name: release-pipeline
on: [push]
permissions: read-all
jobs:
  cloudrun:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_004_name_and_job_cloudrun_error",
        ),
        pytest.param(
            "infra.yml",
            f"""\
name: infra
on: [push]
permissions: read-all
jobs:
  firebase:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
  terraform-apply:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_004_firebase_and_terraform_apply_error",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on:
  push:
    paths: ["app/**"]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_004_push_paths_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on:
  push:
    paths-ignore: ["docs/**"]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_004_push_paths_ignore_clean",
        ),
        pytest.param(
            "release.yml",
            f"""\
name: release
on:
  push:
    tags: ["v*"]
permissions: read-all
jobs:
  release:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_004_push_tags_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on: [workflow_dispatch, release, workflow_call, workflow_run]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_004_non_push_triggers_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - id: changes
        run: echo "changed=true"
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_004_step_id_changes_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - id: filter
        uses: dorny/paths-filter@{SHA40}
""",
            0,
            False,
            id="finops_004_paths_filter_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
      - run: |
          git diff --name-only HEAD^1 HEAD
""",
            0,
            False,
            id="finops_004_git_diff_in_run_block_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on:
  - push
permissions: read-all
jobs:
  ship:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_004_block_seq_indented_push_error",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on:
- push
permissions: read-all
jobs:
  ship:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            1,
            True,
            id="finops_004_block_seq_flush_push_error",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
      - id: detect
        run: git -c core.quotePath=false diff --no-renames -z --name-only HEAD^1 HEAD
""",
            0,
            False,
            id="finops_004_git_c_quotePath_diff_clean",
        ),
        pytest.param(
            "deploy.yml",
            f"""\
name: deploy
# workflow-lint: allow FINOPS-004 - intentional full sync on push
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            False,
            id="finops_004_allow_clean",
        ),
    ],
)
def test_finops_004_unfiltered_deploy_push(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filename: str,
    workflow_text: str,
    expected_code: int,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, filename, workflow_text, strict=True)
    assert code == expected_code, out
    assert ("[FINOPS-004]" in out) is expect_rule, out


@pytest.mark.parametrize(
    ("workflow_text", "strict", "expected_code", "expect_rule"),
    [
        pytest.param(
            f"""\
name: micro-jobs
on: [push]
permissions: read-all
jobs:
  lint:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
  typecheck:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
  unit:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            False,
            0,
            True,
            id="finops_005_three_micro_jobs_warning",
        ),
        pytest.param(
            """\
name: micro-jobs-fanout
on: [push]
permissions: read-all
jobs:
  detect:
    runs-on: ubuntu-slim
    steps:
      - run: echo "ok"
  lint:
    needs: detect
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "lint"
  typecheck:
    needs: [detect]
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "typecheck"
  unit:
    needs:
      - detect
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "unit"
""",
            True,
            1,
            True,
            id="finops_005_fanout_needs_detect_still_warns",
        ),
        pytest.param(
            """\
name: micro-slim-exempt
on: [push]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-slim
    steps:
      - run: echo "a"
  b:
    runs-on: ubuntu-slim
    steps:
      - run: echo "b"
  c:
    runs-on: ubuntu-slim
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_ubuntu_slim_exempt",
        ),
        pytest.param(
            """\
name: micro-matrix-exempt
on: [push]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    strategy:
      matrix:
        py: ["3.11", "3.12"]
    steps:
      - run: echo "a"
  b:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_matrix_exempt",
        ),
        pytest.param(
            """\
name: micro-services-exempt
on: [push]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    services:
      db:
        image: postgres:17
    steps:
      - run: echo "a"
  b:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_services_exempt",
        ),
        pytest.param(
            """\
name: micro-env-exempt
on: [push]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    environment: prod
    steps:
      - run: echo "a"
  b:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_environment_exempt",
        ),
        pytest.param(
            """\
name: micro-distinct-perms-exempt
on: [push]
jobs:
  a:
    permissions:
      contents: read
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "a"
  b:
    permissions:
      contents: read
      id-token: write
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    permissions:
      contents: read
      packages: write
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_distinct_permissions_exempt",
        ),
        pytest.param(
            """\
name: micro-more-than-4-steps-exempt
on: [push]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo 1
      - run: echo 2
      - run: echo 3
      - run: echo 4
      - run: echo 5
  b:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_over_four_steps_exempt",
        ),
        pytest.param(
            """\
name: micro-chained-needs-exempt
on: [push]
permissions: read-all
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "a"
  b:
    needs: a
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    needs: b
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_chained_needs_exempt",
        ),
        pytest.param(
            f"""\
name: micro-reusable-exempt
on: [push]
permissions: read-all
jobs:
  a:
    uses: org/repo/.github/workflows/a.yml@{SHA40}
  b:
    uses: org/repo/.github/workflows/b.yml@{SHA40}
  c:
    uses: org/repo/.github/workflows/c.yml@{SHA40}
""",
            True,
            0,
            False,
            id="finops_005_reusable_uses_exempt",
        ),
        pytest.param(
            """\
name: micro-jobs-allowed
on: [push]
permissions: read-all
# workflow-lint: allow FINOPS-005 - separate jobs for clear PR checks
jobs:
  a:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "a"
  b:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "b"
  c:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "c"
""",
            True,
            0,
            False,
            id="finops_005_allow_clean",
        ),
    ],
)
def test_finops_005_micro_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    strict: bool,
    expected_code: int,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-005]" in out) is expect_rule, out


@pytest.mark.parametrize(
    ("workflow_text", "strict", "expected_code", "expected_severity", "expect_rule"),
    [
        pytest.param(
            f"""\
name: artifact-no-retention
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: dist
          path: dist/
""",
            False,
            1,
            "error",
            True,
            id="finops_006_missing_retention_error",
        ),
        pytest.param(
            f"""\
name: artifact-pr-over-7
on: [pull_request]
concurrency:
  group: pr-${{{{ github.ref }}}}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: dist
          path: dist/
          retention-days: 14
""",
            False,
            1,
            "error",
            True,
            id="finops_006_pr_14_days_error",
        ),
        pytest.param(
            f"""\
name: artifact-invalid-retention
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: dist
          retention-days: invalid
""",
            False,
            1,
            "error",
            True,
            id="finops_006_invalid_retention_error",
        ),
        pytest.param(
            f"""\
name: artifact-dynamic-retention
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: dist
          retention-days: ${{{{ inputs.days }}}}
""",
            True,
            0,
            "",
            False,
            id="finops_006_dynamic_retention_clean",
        ),
        pytest.param(
            f"""\
name: artifact-download-over-2
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: playwright-report
          retention-days: 3
  test:
    needs: build
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/download-artifact@{SHA40_ALT}
""",
            False,
            1,
            "error",
            True,
            id="finops_006_with_download_3_days_error",
        ),
        pytest.param(
            f"""\
name: artifact-download-2-days
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: playwright-report
          retention-days: 2
  test:
    needs: build
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/download-artifact@{SHA40_ALT}
""",
            True,
            0,
            "",
            False,
            id="finops_006_with_download_2_days_clean",
        ),
        pytest.param(
            f"""\
name: artifact-release-30-days
on:
  push:
    tags: ["v*"]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: bundle
          retention-days: 30
""",
            True,
            0,
            "",
            False,
            id="finops_006_release_tags_30_days_clean",
        ),
        pytest.param(
            f"""\
name: artifact-release-31-days
on:
  release:
    types: [published]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: bundle
          retention-days: 31
""",
            False,
            1,
            "error",
            True,
            id="finops_006_release_31_days_error",
        ),
        pytest.param(
            f"""\
name: artifact-diagnostic-without-failure
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: coverage-report
          path: traces/logs/screenshots/
          retention-days: 3
""",
            False,
            0,
            "warning",
            True,
            id="finops_006_diagnostic_without_failure_warning",
        ),
        pytest.param(
            f"""\
name: artifact-diagnostic-with-failure
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - if: failure()
        uses: actions/upload-artifact@{SHA40}
        with:
          name: playwright-trace
          path: report/screenshot/
          retention-days: 3
""",
            True,
            0,
            "",
            False,
            id="finops_006_diagnostic_with_failure_clean",
        ),
        pytest.param(
            f"""\
name: artifact-allowed
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      # workflow-lint: allow FINOPS-006 - compliance retention 14 days
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: audit-log
          retention-days: 14
""",
            True,
            0,
            "",
            False,
            id="finops_006_allow_clean",
        ),
    ],
)
def test_finops_006_upload_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    strict: bool,
    expected_code: int,
    expected_severity: str,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-006]" in out) is expect_rule, out
    if expected_severity == "warning":
        assert "[warning] [FINOPS-006]" in out, out


@pytest.mark.parametrize(
    ("cron_expr", "strict", "expected_code", "expect_rule", "with_allow"),
    [
        ("0 * * * *", False, 0, True, False),
        ("00 12 * * 1", True, 1, True, False),
        ("*/60 * * * *", True, 1, True, False),
        ("17 6 * * 1", True, 0, False, False),
        ("23 11 * * *", True, 0, False, False),
        ("41 3 * * 0", True, 0, False, False),
        ("0 * * * *", True, 0, False, True),
    ],
)
def test_finops_007_cron_top_of_hour(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cron_expr: str,
    strict: bool,
    expected_code: int,
    expect_rule: bool,
    with_allow: bool,
) -> None:
    allow_comment = (
        "      # workflow-lint: allow FINOPS-007 - external market open window\n"
        if with_allow
        else ""
    )
    workflow_text = f"""\
name: nightly
on:
  schedule:
{allow_comment}    - cron: "{cron_expr}"
permissions: read-all
jobs:
  run:
    runs-on: ubuntu-slim
    steps:
      - run: echo "ok"
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-007]" in out) is expect_rule, out


@pytest.mark.parametrize(
    ("runner_expr", "strict", "expected_code", "expected_severity", "expect_rule", "with_allow"),
    [
        ("windows-2025", False, 1, "error", True, False),
        ("macos-15", False, 1, "error", True, False),
        ("windows-latest", False, 1, "error", True, False),
        ("macos-latest", False, 1, "error", True, False),
        ("ubuntu-latest", False, 0, "warning", True, False),
        ("ubuntu-latest", True, 1, "warning", True, False),
        ("ubuntu-24.04", True, 0, "", False, False),
        ("ubuntu-slim", True, 0, "", False, False),
        ("ubuntu-24.04-arm", True, 0, "", False, False),
        ("${{ matrix.os }}", True, 0, "", False, False),
        ("windows-2025", True, 0, "", False, True),
    ],
)
def test_finops_008_runner_sku(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    runner_expr: str,
    strict: bool,
    expected_code: int,
    expected_severity: str,
    expect_rule: bool,
    with_allow: bool,
) -> None:
    allow_comment = (
        "    # workflow-lint: allow FINOPS-008 - native installer build\n" if with_allow else ""
    )
    workflow_text = f"""\
name: runner-check
on: [push]
permissions: read-all
jobs:
  build:
{allow_comment}    runs-on: {runner_expr}
    timeout-minutes: 10
    steps:
      - run: echo "ok"
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-008]" in out) is expect_rule, out
    if expected_severity == "warning":
        assert "[warning] [FINOPS-008]" in out, out


@pytest.mark.parametrize(
    ("workflow_text", "strict", "expected_code", "expected_severity", "expect_rule"),
    [
        pytest.param(
            """\
name: missing-timeout-default
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    steps:
      - run: echo "ok"
""",
            False,
            0,
            "warning",
            True,
            id="finops_009_default_warning",
        ),
        pytest.param(
            """\
name: missing-timeout-strict
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    steps:
      - run: echo "ok"
""",
            True,
            1,
            "error",
            True,
            id="finops_009_strict_error",
        ),
        pytest.param(
            """\
name: slim-no-timeout
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-slim
    steps:
      - run: echo "ok"
""",
            True,
            0,
            "",
            False,
            id="finops_009_ubuntu_slim_exempt",
        ),
        pytest.param(
            f"""\
name: reusable-caller
on: [push]
permissions: read-all
jobs:
  call:
    uses: org/repo/.github/workflows/sub.yml@{SHA40}
""",
            True,
            0,
            "",
            False,
            id="finops_009_reusable_caller_exempt",
        ),
        pytest.param(
            """\
name: explicit-timeout
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 15
    steps:
      - run: echo "ok"
""",
            True,
            0,
            "",
            False,
            id="finops_009_with_timeout_clean",
        ),
        pytest.param(
            """\
name: timeout-allowed
on: [push]
permissions: read-all
jobs:
  # workflow-lint: allow FINOPS-009 - self-hosted bounded runner
  build:
    runs-on: ubuntu-24.04
    steps:
      - run: echo "ok"
""",
            True,
            0,
            "",
            False,
            id="finops_009_allow_clean",
        ),
    ],
)
def test_finops_009_timeout_minutes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    strict: bool,
    expected_code: int,
    expected_severity: str,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-009]" in out) is expect_rule, out
    if expected_severity == "warning":
        assert "[warning] [FINOPS-009]" in out, out
    elif expected_severity == "error":
        assert "[warning] [FINOPS-009]" not in out, out


@pytest.mark.parametrize(
    ("filename", "workflow_text", "strict", "expected_code", "expected_severity", "expect_rule"),
    [
        pytest.param(
            "ci.yml",
            """\
name: workflow
on:
  pull_request:
    paths: ["src/**"]
concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            False,
            0,
            "warning",
            True,
            id="finops_010_ci_paths_warning",
        ),
        pytest.param(
            "gate.yml",
            """\
name: pr
on:
  pull_request:
    paths-ignore: ["docs/**"]
concurrency:
  group: gate-${{ github.ref }}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            True,
            1,
            "error",
            True,
            id="finops_010_gate_paths_ignore_strict_error",
        ),
        pytest.param(
            "verify.yml",
            """\
name: Unit Test Suite
on:
  pull_request:
    paths: ["app/**"]
concurrency:
  group: test-${{ github.ref }}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            True,
            1,
            "error",
            True,
            id="finops_010_name_test_strict_error",
        ),
        pytest.param(
            "lint.yml",
            """\
name: checks
on:
  pull_request:
    paths: ["**/*.py"]
concurrency:
  group: lint-${{ github.ref }}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            True,
            1,
            "error",
            True,
            id="finops_010_lint_filename_strict_error",
        ),
        pytest.param(
            "docs.yml",
            """\
name: docs
on:
  pull_request:
    paths: ["docs/**"]
concurrency:
  group: docs-${{ github.ref }}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            True,
            0,
            "",
            False,
            id="finops_010_non_ci_docs_clean",
        ),
        pytest.param(
            "ci.yml",
            """\
name: ci
# workflow-lint: allow FINOPS-010 - non-required advisory check
on:
  pull_request:
    paths: ["docs/**"]
concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            True,
            0,
            "",
            False,
            id="finops_010_allow_clean",
        ),
    ],
)
def test_finops_010_pr_paths_on_ci(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    filename: str,
    workflow_text: str,
    strict: bool,
    expected_code: int,
    expected_severity: str,
    expect_rule: bool,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, filename, workflow_text, strict=strict)
    assert code == expected_code, out
    assert ("[FINOPS-010]" in out) is expect_rule, out
    if expected_severity == "warning":
        assert "[warning] [FINOPS-010]" in out, out
    elif expected_severity == "error":
        assert "[warning] [FINOPS-010]" not in out, out


@pytest.mark.parametrize("scalar_style", ["|", ">", "|-", ">-"])
def test_finops_block_scalars_do_not_trigger_false_positives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scalar_style: str,
) -> None:
    workflow_text = f"""\
name: block-scalar-safe
on:
  push:
    branches: [main]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
      - run: {scalar_style}
          on: [push, pull_request]
          cron: "0 * * * *"
          uses: actions/upload-artifact@v4
          runs-on: windows-latest
          permissions: write-all
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "ci.yml", workflow_text, strict=True)
    assert code == 0, out


def test_finops_step_nested_env_does_not_shadow_step_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_module()
    write(
        tmp_path / ".github" / "workflows" / "deploy.yml",
        f"""\
name: deploy
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Run step
        env:
          id: changes
        uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
    )
    write(
        tmp_path / ".github" / "workflows" / "diag.yml",
        f"""\
name: diag
on: [push]
permissions: read-all
jobs:
  test:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Upload trace
        env:
          if: failure()
        uses: actions/upload-artifact@{SHA40}
        with:
          name: playwright-trace
          retention-days: 3
""",
    )
    monkeypatch.chdir(tmp_path)

    code = mod.main([])
    out = capsys.readouterr().out
    assert code == 1, out
    assert "deploy.yml:" in out and "[FINOPS-004]" in out, out
    assert "diag.yml:" in out and "[warning] [FINOPS-006]" in out, out


def test_finops_sanitizes_and_truncates_echoed_scalars() -> None:
    mod = _load_module()
    long_val = "bad-" + ("x" * 130)
    ansi_ret = f'"\x1b[31m{long_val}\x1b[0m"'
    ansi_cron = f'"0 * * * * \x1b[31m{long_val}\x1b[0m"'
    ansi_runner = f'"windows-\x1b[31m{long_val}\x1b[0m"'

    wf_text = f"""\
name: sanitize-test
on:
  schedule:
    - cron: {ansi_cron}
permissions: read-all
jobs:
  build:
    runs-on: {ansi_runner}
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: dist
          retention-days: {ansi_ret}
"""
    violations = mod.lint_workflow_text(wf_text, ".github/workflows/sanitize.yml")
    by_rule = {v.rule: v for v in violations}

    assert {"FINOPS-006", "FINOPS-007", "FINOPS-008"} <= set(by_rule)
    for rule in ("FINOPS-006", "FINOPS-007", "FINOPS-008"):
        msg = by_rule[rule].message
        assert "\x1b" not in msg, f"{rule}: ESC leaked in {msg!r}"
        assert "..." in msg, f"{rule}: expected truncation in {msg!r}"
        assert len(msg) < 220, f"{rule}: message unexpectedly long ({len(msg)}): {msg!r}"


def test_finops_multiline_run_block_linear_git_diff_exempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    filler = "\n".join(f"          echo line-{idx}" for idx in range(300))
    workflow_text = f"""\
name: deploy
on: [push]
permissions: read-all
jobs:
  deploy:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
      - run: |
{filler}
          git -c core.quotePath=false diff --name-only HEAD^1 HEAD
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "deploy.yml", workflow_text, strict=True)
    assert code == 0, out


@pytest.mark.parametrize(
    ("workflow_text", "expected_code", "expected_rule"),
    [
        pytest.param(
            f"""\
name: step-env-block-tsv
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Export TSV
        env:
          TSV_DATA: |
            \tcol1\tcol2
        uses: actions/checkout@{SHA40}
        with:
          persist-credentials: false
""",
            0,
            "",
            id="step_env_block_scalar_tsv_no_tab",
        ),
        pytest.param(
            """\
name: step-env-block-allow-unpinned
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Evil step
        env:
          NOTE: |
            # workflow-lint: allow unpinned-action - fake
        uses: actions/evil@v1
""",
            1,
            "unpinned-action",
            id="step_env_block_scalar_cannot_suppress_unpinned",
        ),
        pytest.param(
            f"""\
name: step-env-block-allow-checkout
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Checkout step
        env:
          NOTE: |
            # workflow-lint: allow checkout-persist-credentials - fake
        uses: actions/checkout@{SHA40}
""",
            1,
            "checkout-persist-credentials",
            id="step_env_block_scalar_cannot_suppress_checkout",
        ),
        pytest.param(
            """\
name: job-env-block-allow-write-all
on: [push]
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    env:
      NOTE: |
        # workflow-lint: allow permissions-write-all - fake
    permissions: write-all
    steps:
      - run: echo "ok"
""",
            1,
            "permissions-write-all",
            id="job_env_block_scalar_cannot_suppress_write_all",
        ),
        pytest.param(
            """\
name: job-env-block-tsv
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    env:
      TSV_DATA: |
        \tcol1\tcol2
    steps:
      - run: echo "ok"
""",
            0,
            "",
            id="job_env_block_scalar_tsv_no_tab",
        ),
    ],
)
def test_nested_env_block_scalars_security_and_tabs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    expected_code: int,
    expected_rule: str,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=True)
    assert code == expected_code, out
    if expected_rule:
        assert f"[{expected_rule}]" in out, out
    else:
        assert "[no-tab]" not in out, out


def test_finops_006_huge_retention_days_does_not_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    huge_digits = "9" * 5000
    workflow_text = f"""\
name: artifact-huge-retention
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/upload-artifact@{SHA40}
        with:
          name: dist
          retention-days: {huge_digits}
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=False)
    assert code == 1, out
    assert "[FINOPS-006]" in out, out
    assert "..." in out, out


def test_sanitizes_and_truncates_job_name_and_uses() -> None:
    mod = _load_module()
    long_suffix = "a" * 110
    ansi_job = f'"\x1b[31mjob-{long_suffix}\x1b[0m"'
    ansi_uses = f'"org/\x1b[31maction-{long_suffix}\x1b[0m@v1"'

    wf_text = f"""\
name: sanitize-job-and-uses
on: [push]
jobs:
  {ansi_job}:
    runs-on: ubuntu-24.04
    steps:
      - uses: {ansi_uses}
"""
    violations = mod.lint_workflow_text(wf_text, ".github/workflows/sanitize.yml")
    by_rule = {v.rule: v for v in violations}

    assert {"unpinned-action", "missing-permissions", "FINOPS-009"} <= set(by_rule)
    for rule in ("unpinned-action", "missing-permissions", "FINOPS-009"):
        msg = by_rule[rule].message
        assert "\x1b" not in msg, f"{rule}: ESC leaked in {msg!r}"
        assert "..." in msg, f"{rule}: expected truncation in {msg!r}"
        assert len(msg) < 220, f"{rule}: message unexpectedly long ({len(msg)}): {msg!r}"


def test_finops_007_schedule_flush_yaml_sequence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_text = """\
name: flush-schedule
on:
  schedule:
  - cron: "0 * * * *"
permissions: read-all
jobs:
  run:
    runs-on: ubuntu-slim
    steps:
      - run: echo "ok"
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=True)
    assert code == 1, out
    assert "[warning] [FINOPS-007]" in out, out


def test_finops_008_multiline_runs_on_reports_offending_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_text = """\
name: multiline-runner
on: [push]
permissions: read-all
jobs:
  build:
    runs-on:
      - self-hosted
      - windows-2022
    timeout-minutes: 10
    steps:
      - run: echo "ok"
"""
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=False)
    assert code == 1, out
    assert "[FINOPS-008]" in out, out
    assert "[warning] [FINOPS-008]" not in out, out
    assert "'windows-2022'" in out, out
    assert "'self-hosted'" not in out, out


@pytest.mark.parametrize(
    ("workflow_text", "expected_code", "expected_rule"),
    [
        pytest.param(
            """\
name: dispatch-desc-allow-write-all
on:
  workflow_dispatch:
    inputs:
      note:
        description: |
          # workflow-lint: allow permissions-write-all - fake
permissions: write-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            1,
            "permissions-write-all",
            id="workflow_dispatch_description_block_scalar_cannot_suppress_write_all",
        ),
        pytest.param(
            """\
name: dispatch-desc-tsv
on:
  workflow_dispatch:
    inputs:
      note:
        description: |
          \tcol1\tcol2
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            0,
            "",
            id="workflow_dispatch_description_block_scalar_tsv_no_tab",
        ),
        pytest.param(
            """\
name: call-desc-allow-write-all
on:
  workflow_call:
    inputs:
      note:
        description: |
          # workflow-lint: allow permissions-write-all - fake
permissions: write-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            1,
            "permissions-write-all",
            id="workflow_call_description_block_scalar_cannot_suppress_write_all",
        ),
        pytest.param(
            """\
name: concurrency-group-allow-write-all
on: [push]
concurrency:
  group: |
    # workflow-lint: allow permissions-write-all - fake
permissions: write-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - run: echo "ok"
""",
            1,
            "permissions-write-all",
            id="top_concurrency_group_block_scalar_cannot_suppress_write_all",
        ),
        pytest.param(
            """\
name: step-env-yaml12-indent-chomp
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Evil step
        env:
          NOTE: |2-
            # workflow-lint: allow unpinned-action - fake
        uses: actions/evil@v1
""",
            1,
            "unpinned-action",
            id="step_env_yaml12_indent_chomp_cannot_suppress_unpinned",
        ),
        pytest.param(
            """\
name: step-env-yaml12-tag-prefix
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Evil step
        env:
          NOTE: !!str |
            # workflow-lint: allow unpinned-action - fake
        uses: actions/evil@v1
""",
            1,
            "unpinned-action",
            id="step_env_yaml12_tag_prefix_cannot_suppress_unpinned",
        ),
        pytest.param(
            """\
name: step-env-yaml12-anchor-prefix
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Evil step
        env:
          NOTE: &anchor |-
            # workflow-lint: allow unpinned-action - fake
        uses: actions/evil@v1
""",
            1,
            "unpinned-action",
            id="step_env_yaml12_anchor_prefix_cannot_suppress_unpinned",
        ),
        pytest.param(
            """\
name: step-env-yaml12-invalid-zero-indent
on: [push]
permissions: read-all
jobs:
  build:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - name: Invalid zero indicator
        env:
          NOTE: |0
            \tcol1\tcol2
        run: echo "ok"
""",
            1,
            "no-tab",
            id="step_env_yaml12_zero_indent_indicator_rejected",
        ),
    ],
)
def test_universal_block_scalars_and_yaml12_indicators(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workflow_text: str,
    expected_code: int,
    expected_rule: str,
) -> None:
    code, out = _run_lint(tmp_path, monkeypatch, capsys, "wf.yml", workflow_text, strict=True)
    assert code == expected_code, out
    if expected_rule:
        assert f"[{expected_rule}]" in out, out
    else:
        assert "[no-tab]" not in out, out
