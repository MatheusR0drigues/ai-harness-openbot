"""Tests for the github pack static workflow lint gate (check_github_workflows.py)."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Sequence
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


class _WorkflowLintModule(Protocol):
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
