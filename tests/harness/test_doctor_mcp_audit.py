"""Offline, read-only passive MCP config audit tests for scripts/harness/doctor.py."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Sequence
from pathlib import Path

import doctor
import init
import pytest
from config_fixtures import write_core
from verify import RunResult

CATALOG_SRC = init.SOURCE_ROOT / "harness" / "mcp-catalog.toml"


class _FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, command: Sequence[str], timeout: int) -> RunResult:
        self.calls.append(tuple(command))
        return RunResult(0, "tool 1.0\n")


def _only_uv(name: str) -> str | None:
    return "C:/tools/uv.exe" if name == "uv" else None


def _write_core_bundle(root: Path) -> None:
    for rule in init.CORE_RULES:
        path = root / ".agents" / "rules" / rule
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\ntrigger: always_on\n---\n# rule\n", encoding="utf-8")
    for agent in init.CORE_AGENTS:
        path = root / ".agents" / "agents" / f"{agent}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {agent}\n---\n# {agent}\n", encoding="utf-8")
    for skill in init.CORE_SKILLS:
        path = root / ".agents" / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {skill}\ndescription: {'d' * 40}\n---\n", encoding="utf-8")


def _write_healthy_repo(root: Path, *, copy_catalog: bool = True) -> Path:
    write_core(root)
    (root / ".venv").mkdir(parents=True, exist_ok=True)
    (root / ".agents").mkdir(parents=True, exist_ok=True)
    (root / ".agents" / "hooks.json").write_text("{}", encoding="utf-8")
    _write_core_bundle(root)
    if copy_catalog:
        dest = root / "harness" / "mcp-catalog.toml"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CATALOG_SRC, dest)
    cfg = root / "harness.toml"
    cfg.write_text("", encoding="utf-8")
    return cfg


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _snapshot_tree_hashes(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_doctor_unchanged_when_no_mcp_configs_present(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    cfg = _write_healthy_repo(repo)
    fake_home = tmp_path / "home"
    _write_json(
        fake_home / ".gemini" / "config" / "mcp_config.json",
        {"mcpServers": {"bad": {"serverUrl": "http://insecure.example.test/mcp"}}},
    )
    before = _snapshot_tree_hashes(repo)

    checks = doctor.run_checks(
        runner=_FakeRunner(),
        which=_only_uv,
        root=repo,
        config_path=cfg,
        version=(3, 11),
        executable="python",
        home_dir=fake_home,
    )
    exit_code = doctor.main(
        [],
        runner=_FakeRunner(),
        which=_only_uv,
        root=repo,
        config_path=cfg,
        home_dir=fake_home,
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert [c.name for c in checks] == [
        "kit-version",
        "python",
        "config",
        "hooks",
        "core-bundle",
        "local-agents",
    ]
    assert all(c.ok for c in checks)
    assert out.splitlines()[-1] == "DOCTOR PASSED"
    assert doctor.check_mcp_configs(repo, include_user=False, home_dir=fake_home) == ()
    assert _snapshot_tree_hashes(repo) == before


def test_doctor_passive_audit_categories_and_readonly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # (a) MCP09 informative: uncataloged server -> ok=True, exit 0
    repo_a = tmp_path / "case_a_mcp09"
    cfg_a = _write_healthy_repo(repo_a)
    mcp_a = _write_json(
        repo_a / ".agents" / "mcp_config.json",
        {"mcpServers": {"custom-local-docs": {"serverUrl": "https://docs.example.test/mcp"}}},
    )
    hash_a = _sha256(mcp_a)
    code_a = doctor.main([], runner=_FakeRunner(), which=_only_uv, root=repo_a, config_path=cfg_a)
    out_a = capsys.readouterr().out
    assert code_a == 0
    assert "[PASS] mcp-audit:mcp09-info:" in out_a
    assert "custom-local-docs" in out_a
    assert "DOCTOR PASSED" in out_a
    assert _sha256(mcp_a) == hash_a

    # (b) MCP04: floating tag and http:// without TLS -> ok=False, exit 1
    repo_b = tmp_path / "case_b_mcp04"
    cfg_b = _write_healthy_repo(repo_b)
    mcp_b = _write_json(
        repo_b / ".agents" / "mcp_config.json",
        {
            "mcpServers": {
                "floating-npx": {"command": "npx", "args": ["-y", "example-mcp@latest"]},
                "plain-http": {"serverUrl": "http://mcp.example.test/mcp"},
            }
        },
    )
    hash_b = _sha256(mcp_b)
    code_b = doctor.main([], runner=_FakeRunner(), which=_only_uv, root=repo_b, config_path=cfg_b)
    out_b = capsys.readouterr().out
    assert code_b == 1
    assert "[FAIL] mcp-audit:mcp04:" in out_b
    assert "DOCTOR FAILED" in out_b
    assert _sha256(mcp_b) == hash_b

    # (c) MCP01: literal secret via concatenation -> ok=False, exit 1, secret NEVER echoed
    repo_c = tmp_path / "case_c_mcp01"
    cfg_c = _write_healthy_repo(repo_c)
    fake_secret = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    mcp_c = _write_json(
        repo_c / ".agents" / "mcp_config.json",
        {
            "mcpServers": {
                "github-readonly": {
                    "serverUrl": "https://api.githubcopilot.com/mcp/readonly",
                    "headers": {
                        "X-MCP-Readonly": "true",
                        "X-MCP-Lockdown": "true",
                        "X-MCP-Toolsets": "repos",
                        "Authorization": "Bearer " + fake_secret,
                    },
                }
            }
        },
    )
    hash_c = _sha256(mcp_c)
    code_c = doctor.main([], runner=_FakeRunner(), which=_only_uv, root=repo_c, config_path=cfg_c)
    out_c = capsys.readouterr().out
    assert code_c == 1
    assert "[FAIL] mcp-audit:mcp01:" in out_c
    assert fake_secret not in out_c
    assert _sha256(mcp_c) == hash_c

    # (d) MCP02: cataloged RO server missing RO marker -> ok=False, exit 1
    repo_d = tmp_path / "case_d_mcp02"
    cfg_d = _write_healthy_repo(repo_d)
    mcp_d = _write_json(
        repo_d / ".agents" / "mcp_config.json",
        {
            "mcpServers": {
                "github-readonly": {
                    "serverUrl": "https://api.githubcopilot.com/mcp/readonly",
                    "headers": {"X-MCP-Lockdown": "true", "X-MCP-Toolsets": "repos"},
                }
            }
        },
    )
    hash_d = _sha256(mcp_d)
    code_d = doctor.main([], runner=_FakeRunner(), which=_only_uv, root=repo_d, config_path=cfg_d)
    out_d = capsys.readouterr().out
    assert code_d == 1
    assert "[FAIL] mcp-audit:mcp02:" in out_d
    assert "X-MCP-Readonly" in out_d
    assert _sha256(mcp_d) == hash_d

    # (e) MCP10: Lethal Trifecta active across servers -> ok=False, exit 1
    repo_e = tmp_path / "case_e_mcp10"
    cfg_e = _write_healthy_repo(repo_e)
    mcp_e = _write_json(
        repo_e / ".agents" / "mcp_config.json",
        {
            "mcpServers": {
                "github-readonly": {
                    "serverUrl": "https://api.githubcopilot.com/mcp/readonly",
                    "headers": {
                        "X-MCP-Readonly": "true",
                        "X-MCP-Lockdown": "true",
                        "X-MCP-Toolsets": "repos",
                    },
                },
                "context7": {"serverUrl": "https://mcp.context7.com/mcp"},
            }
        },
    )
    hash_e = _sha256(mcp_e)
    code_e = doctor.main([], runner=_FakeRunner(), which=_only_uv, root=repo_e, config_path=cfg_e)
    out_e = capsys.readouterr().out
    assert code_e == 1
    assert "[FAIL] mcp-audit:mcp10:" in out_e
    assert "Lethal Trifecta" in out_e
    assert _sha256(mcp_e) == hash_e

    # (f) schema hygiene: .mcp.json remote without type="http" and Antigravity httpUrl/sseUrl
    repo_f = tmp_path / "case_f_schema"
    cfg_f = _write_healthy_repo(repo_f)
    mcp_f_ag = _write_json(
        repo_f / ".agents" / "mcp_config.json",
        {"mcpServers": {"microsoft-learn": {"httpUrl": "https://learn.microsoft.com/api/mcp"}}},
    )
    mcp_f_cc = _write_json(
        repo_f / ".mcp.json",
        {"mcpServers": {"microsoft-learn": {"url": "https://learn.microsoft.com/api/mcp"}}},
    )
    hash_f_ag = _sha256(mcp_f_ag)
    hash_f_cc = _sha256(mcp_f_cc)
    code_f = doctor.main([], runner=_FakeRunner(), which=_only_uv, root=repo_f, config_path=cfg_f)
    out_f = capsys.readouterr().out
    assert code_f == 1
    assert "[FAIL] mcp-audit:schema:" in out_f
    assert "httpUrl" in out_f
    assert '"type": "http"' in out_f
    assert _sha256(mcp_f_ag) == hash_f_ag
    assert _sha256(mcp_f_cc) == hash_f_cc


@pytest.mark.parametrize(
    "server_cfg",
    [
        {"command": "npx", "args": ["-y", "@azure/mcp@3.0.1"]},
        {"command": "npx", "args": ["--no-install", "@azure/mcp@latest"]},
        {"command": "docker", "args": ["run", "-i", "hashicorp/terraform-mcp-server:latest"]},
        {"command": "uvx", "args": ["mcp-server-fetch"]},
        {"serverUrl": "http://mcp.example.test/mcp"},
    ],
)
def test_doctor_mcp04_variants(tmp_path: Path, server_cfg: dict[str, object]) -> None:
    repo = tmp_path / "repo"
    _write_healthy_repo(repo)
    _write_json(repo / ".agents" / "mcp_config.json", {"mcpServers": {"sample": server_cfg}})

    checks = doctor.check_mcp_configs(repo)
    mcp04 = [c for c in checks if c.name == "mcp-audit:mcp04"]
    assert len(mcp04) == 1
    assert mcp04[0].ok is False


@pytest.mark.parametrize(
    ("server_id", "server_cfg", "missing_marker"),
    [
        (
            "github-readonly",
            {
                "serverUrl": "https://api.githubcopilot.com/mcp/readonly",
                "headers": {"X-MCP-Lockdown": "true", "X-MCP-Toolsets": "repos"},
            },
            "X-MCP-Readonly",
        ),
        (
            "azure-mcp-ro",
            {
                "command": "npx",
                "args": [
                    "--no-install",
                    "@azure/mcp@3.0.1",
                    "server",
                    "start",
                    "--mode",
                    "consolidated",
                ],
            },
            "--read-only",
        ),
        (
            "powerbi-authoring-ro",
            {
                "command": "npx",
                "args": ["--no-install", "@microsoft/powerbi-modeling-mcp@1.0.0"],
            },
            "--readonly",
        ),
    ],
)
def test_doctor_mcp02_missing_readonly_markers(
    tmp_path: Path,
    server_id: str,
    server_cfg: dict[str, object],
    missing_marker: str,
) -> None:
    repo = tmp_path / "repo"
    _write_healthy_repo(repo)
    _write_json(repo / ".agents" / "mcp_config.json", {"mcpServers": {server_id: server_cfg}})

    checks = doctor.check_mcp_configs(repo)
    mcp02 = [c for c in checks if c.name == "mcp-audit:mcp02"]
    assert len(mcp02) == 1
    assert mcp02[0].ok is False
    assert missing_marker in mcp02[0].detail


@pytest.mark.parametrize(
    "server_cfg",
    [
        {
            "serverUrl": "https://mcp.example.test/mcp",
            "headers": {"Authorization": "Bearer " + ("tok_" + "0123456789abcdef0123")},
        },
        {
            "command": "node",
            "args": ["server.js", "--api-key=" + ("AIza" + "0" * 35)],
        },
        {
            "command": "node",
            "args": ["server.js"],
            "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_" + ("z" * 36)},
        },
    ],
)
def test_doctor_mcp01_masks_secret_in_headers_args_and_env(
    tmp_path: Path, server_cfg: dict[str, object]
) -> None:
    repo = tmp_path / "repo"
    _write_healthy_repo(repo)
    _write_json(repo / ".agents" / "mcp_config.json", {"mcpServers": {"sample": server_cfg}})

    checks = doctor.check_mcp_configs(repo)
    mcp01 = [c for c in checks if c.name == "mcp-audit:mcp01"]
    assert len(mcp01) == 1
    assert mcp01[0].ok is False
    assert "0123456789abcdef0123" not in mcp01[0].detail
    assert "0" * 35 not in mcp01[0].detail
    assert "z" * 36 not in mcp01[0].detail


@pytest.mark.parametrize("deprecated_key", ["httpUrl", "sseUrl"])
def test_doctor_schema_rejects_antigravity_deprecated_url_keys(
    tmp_path: Path, deprecated_key: str
) -> None:
    repo = tmp_path / "repo"
    _write_healthy_repo(repo)
    _write_json(
        repo / ".agents" / "mcp_config.json",
        {
            "mcpServers": {
                "microsoft-learn": {deprecated_key: "https://learn.microsoft.com/api/mcp"}
            }
        },
    )

    checks = doctor.check_mcp_configs(repo)
    schema = [c for c in checks if c.name == "mcp-audit:schema"]
    assert len(schema) == 1
    assert schema[0].ok is False
    assert deprecated_key in schema[0].detail


def test_doctor_project_only_default_vs_include_user_mcp(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    cfg = _write_healthy_repo(repo)
    fake_home = tmp_path / "home"

    ag_user = _write_json(
        fake_home / ".gemini" / "config" / "mcp_config.json",
        {"mcpServers": {"microsoft-learn": {"sseUrl": "https://learn.microsoft.com/api/mcp"}}},
    )
    cc_user = _write_json(
        fake_home / ".claude.json",
        {"mcpServers": {"microsoft-learn": {"url": "https://learn.microsoft.com/api/mcp"}}},
    )
    cd_user = _write_json(
        fake_home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json",
        {"mcpServers": {"unpinned": {"command": "uvx", "args": ["mcp-server-fetch"]}}},
    )

    # Default (project-only): ignores user home configs completely
    default_checks = doctor.run_checks(
        runner=_FakeRunner(),
        which=_only_uv,
        root=repo,
        config_path=cfg,
        home_dir=fake_home,
    )
    assert all(c.ok for c in default_checks)
    assert not any(c.name.startswith("mcp-audit") for c in default_checks)

    default_code = doctor.main(
        [],
        runner=_FakeRunner(),
        which=_only_uv,
        root=repo,
        config_path=cfg,
        home_dir=fake_home,
    )
    capsys.readouterr()
    assert default_code == 0

    # Opt-in --include-user-mcp (and include_user_mcp=True): audits all 3 user config paths
    hashes_before = (_sha256(ag_user), _sha256(cc_user), _sha256(cd_user))
    user_checks = doctor.run_checks(
        runner=_FakeRunner(),
        which=_only_uv,
        root=repo,
        config_path=cfg,
        include_user_mcp=True,
        home_dir=fake_home,
    )
    user_failures = [c for c in user_checks if c.name.startswith("mcp-audit:") and not c.ok]
    assert len(user_failures) == 3

    cli_code = doctor.main(
        ["--include-user-mcp"],
        runner=_FakeRunner(),
        which=_only_uv,
        root=repo,
        config_path=cfg,
        home_dir=fake_home,
    )
    out = capsys.readouterr().out
    assert cli_code == 1
    assert "~/.gemini/config/mcp_config.json" in out
    assert "~/.claude.json" in out
    assert "claude_desktop_config.json" in out
    assert "DOCTOR FAILED" in out
    assert (_sha256(ag_user), _sha256(cc_user), _sha256(cd_user)) == hashes_before


@pytest.mark.parametrize(
    ("server_id", "server_cfg", "expected_hint"),
    [
        (
            "github-readonly",
            {
                "serverUrl": "https://api.githubcopilot.com/mcp/readonly",
                "headers": {
                    "X-MCP-Readonly": "false",
                    "X-MCP-Lockdown": "true",
                    "X-MCP-Toolsets": "repos",
                },
            },
            "X-MCP-Readonly",
        ),
        (
            "github-readonly",
            {
                "serverUrl": "https://api.githubcopilot.com/mcp/readonly",
                "headers": {
                    "X-MCP-Readonly": "true",
                    "X-MCP-Lockdown": "false",
                    "X-MCP-Toolsets": "repos",
                },
            },
            "X-MCP-Lockdown",
        ),
        (
            "github-readonly",
            {
                "serverUrl": "https://api.githubcopilot.com/mcp",
                "headers": {
                    "X-MCP-Readonly": "true",
                    "X-MCP-Lockdown": "true",
                    "X-MCP-Toolsets": "repos",
                },
            },
            "/readonly",
        ),
        (
            "terraform-registry-ro",
            {
                "command": "docker",
                "args": [
                    "run",
                    "-i",
                    "--rm",
                    "hashicorp/terraform-mcp-server:v1.5.0",
                    "--toolsets=default",
                ],
                "env": {"TFE_TOKEN": "${TFE_TOKEN}"},
            },
            "TFE_TOKEN",
        ),
        (
            "playwright-qa-isolated",
            {
                "command": "docker",
                "args": [
                    "run",
                    "-i",
                    "--rm",
                    "mcr.microsoft.com/playwright/mcp:v0.0.88",
                    "--headless",
                    "--isolated",
                    "--caps=testing",
                    "--caps=vision",
                ],
            },
            "--caps=vision",
        ),
        (
            "playwright-qa-isolated",
            {
                "command": "docker",
                "args": [
                    "run",
                    "-i",
                    "--rm",
                    "mcr.microsoft.com/playwright/mcp:v0.0.88",
                    "--headless",
                    "--isolated",
                    "--caps=testing",
                    "--enable-tool=browser_evaluate",
                ],
            },
            "browser_evaluate",
        ),
        (
            "databricks-unity-gateway",
            {
                "serverUrl": (
                    "https://workspace.cloud.databricks.com/api/2.0/mcp/system.ai.genie_one_mcp"
                ),
            },
            "/api/2.0/mcp/",
        ),
    ],
    ids=[
        "github-readonly-false",
        "github-lockdown-false",
        "github-missing-readonly-path",
        "terraform-tfe-token",
        "playwright-caps-vision",
        "playwright-browser-evaluate",
        "databricks-legacy-api-2-0",
    ],
)
def test_doctor_mcp02_hardening_boolean_headers_and_denylists(
    tmp_path: Path,
    server_id: str,
    server_cfg: dict[str, object],
    expected_hint: str,
) -> None:
    repo = tmp_path / "repo"
    _write_healthy_repo(repo)
    _write_json(repo / ".agents" / "mcp_config.json", {"mcpServers": {server_id: server_cfg}})

    checks = doctor.check_mcp_configs(repo)
    mcp02 = [c for c in checks if c.name == "mcp-audit:mcp02"]
    assert len(mcp02) == 1
    assert mcp02[0].ok is False
    assert expected_hint in mcp02[0].detail
