"""Unit and structure-gate tests for the declarative MCP catalog."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import cast

import check_structure as cs
import config
import mcp_catalog as mc
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_REL = Path("harness") / "mcp-catalog.toml"

EXPECTED_SERVER_IDS = frozenset(
    {
        "spec-board-mcp",
        "microsoft-learn",
        "google-developer-knowledge",
        "terraform-registry-ro",
        "github-readonly",
        "azure-mcp-ro",
        "powerbi-authoring-ro",
        "databricks-devhub-docs",
        "databricks-unity-gateway",
        "playwright-qa-isolated",
        "context7",
    }
)

VALID_MINIMAL_CATALOG = """\
schema_version = 1

[[servers]]
id = "example-ro"
display_name = "Example Docs (RO)"
maintainer = "Example"
provenance = "first-party"
maturity = "GA"
verified_at = "2026-12-21"
official_docs_url = "https://docs.example.com/mcp"
protocol_revision = "2025-03-26"
transport = "streamable-http"
endpoint = "https://mcp.example.com/mcp"
version_pinning_mode = "remote-tofu-sha256"
read_only_enforced = true
read_only_mechanism = "Read-only public documentation endpoint"
required_ro_markers = []
auth_model = "none"
required_scopes = []
required_env_vars = []
recommended_scope = "user"
context_loading_policy = "deferred"
eager_tools = []
domains = ["docs"]
privacy_notice = ""

[servers.trifecta]
reads_private_data = false
ingests_untrusted_content = false
external_egress_or_write = false

[servers.snippets.antigravity]
config_path = "~/.gemini/config/mcp_config.json"
server_key = "example-ro"
config = { serverUrl = "https://mcp.example.com/mcp" }

[servers.snippets.claude_code]
config_path = "~/.claude.json"
server_key = "example-ro"
config = { type = "http", url = "https://mcp.example.com/mcp" }

[servers.snippets.claude_desktop]
mode = "custom-connector-ui"
instruction = "Settings > Connectors > Add custom connector: https://mcp.example.com/mcp"
"""


def _write(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    return target


def _write_minimal_structure_repo(root: Path) -> Path:
    sections = "\n\n".join(cs.REQUIRED_SECTIONS)
    _write(root, "AGENTS.md", f"# AGENTS.md\n\n{sections}\n")
    _write(root, "scripts/harness/cli.py", "# stub\n")
    pass
    return root


def _server_map(catalog: mc.McpCatalog) -> dict[str, mc.McpServerEntry]:
    return {entry.id: entry for entry in catalog.servers}


def test_catalog_schema_v1_required_fields(tmp_path: Path) -> None:
    catalog = mc.load_mcp_catalog(REPO_ROOT)

    assert catalog.schema_version == 1
    for entry in catalog.servers:
        assert entry.id
        assert entry.display_name
        assert entry.maintainer
        assert entry.provenance in ("first-party", "third-party")
        assert entry.maturity in ("GA", "Beta", "Preview", "Pre-1.0")
        assert entry.verified_at == "2026-12-21"
        assert entry.official_docs_url.startswith("https://")
        assert entry.protocol_revision
        assert entry.transport in ("streamable-http", "stdio")
        if entry.transport == "streamable-http":
            assert entry.endpoint.startswith("https://")
        else:
            assert entry.pinned_artifact
        assert entry.version_pinning_mode in (
            "exact-version",
            "oci-digest",
            "remote-tofu-sha256",
        )
        assert isinstance(entry.read_only_enforced, bool)
        assert entry.read_only_mechanism
        assert entry.auth_model
        assert isinstance(entry.required_scopes, tuple)
        assert isinstance(entry.required_env_vars, tuple)
        assert entry.recommended_scope in ("user", "project")
        assert entry.context_loading_policy in ("deferred", "eager-subset")
        assert len(entry.eager_tools) <= 2
        assert len(entry.domains) >= 1
        assert isinstance(entry.trifecta, mc.TrifectaFlags)
        assert set(entry.snippets.keys()) >= {"antigravity", "claude_code", "claude_desktop"}

    broken_toml = VALID_MINIMAL_CATALOG.replace('maintainer = "Example"\n', "")
    _write(tmp_path, str(CATALOG_REL), broken_toml)
    with pytest.raises(mc.McpCatalogError):
        mc.load_mcp_catalog(tmp_path)


def test_catalog_initial_inventory_11_servers() -> None:
    catalog = mc.load_mcp_catalog(REPO_ROOT)
    by_id = _server_map(catalog)

    assert len(catalog.servers) == 11
    assert set(by_id.keys()) == EXPECTED_SERVER_IDS

    first_party = {k: v for k, v in by_id.items() if v.provenance == "first-party"}
    third_party = {k: v for k, v in by_id.items() if v.provenance == "third-party"}
    assert len(first_party) == 10
    assert set(third_party.keys()) == {"context7"}

    spec_board = by_id["spec-board-mcp"]
    assert spec_board.transport == "stdio"
    assert spec_board.read_only_enforced is True
    assert spec_board.recommended_scope == "user"
    pkg_json_path = REPO_ROOT / "packages" / "spec-board-mcp" / "package.json"
    if pkg_json_path.is_file():
        pkg_json = json.loads(pkg_json_path.read_text(encoding="utf-8"))
        assert spec_board.pinned_artifact == f"packages/spec-board-mcp@{pkg_json['version']}"
    else:
        assert spec_board.pinned_artifact == "packages/spec-board-mcp@0.1.0"
    for client in ("antigravity", "claude_code", "claude_desktop"):
        sb_cfg = cast(dict[str, object], spec_board.snippets[client]["config"])
        sb_args = [str(item) for item in cast(list[object], sb_cfg.get("args", []))]
        assert any(arg.endswith("packages/spec-board-mcp/dist/server.mjs") for arg in sb_args), (
            f"spec-board-mcp {client} snippet must target dist/server.mjs"
        )
        assert not any(arg.endswith("dist/server.js") for arg in sb_args)
    assert spec_board.snippets["antigravity"]["config_path"] == "~/.gemini/config/mcp_config.json"
    assert spec_board.snippets["claude_code"]["config_path"] == "~/.claude.json"
    for client in ("antigravity", "claude_code"):
        sb_cfg = cast(dict[str, object], spec_board.snippets[client]["config"])
        sb_args = [str(item) for item in cast(list[object], sb_cfg.get("args", []))]
        assert sb_args[0].startswith("/"), f"spec-board-mcp {client} must use absolute path"
        assert "--workspace" not in sb_args, f"spec-board-mcp {client} must omit --workspace"

    ms_learn = by_id["microsoft-learn"]
    assert ms_learn.maturity == "GA"
    assert ms_learn.endpoint == "https://learn.microsoft.com/api/mcp"
    assert ms_learn.transport == "streamable-http"
    assert ms_learn.auth_model == "none"
    assert ms_learn.read_only_enforced is True

    google_dk = by_id["google-developer-knowledge"]
    assert google_dk.maturity == "GA"
    assert google_dk.endpoint == "https://developerknowledge.googleapis.com/mcp"
    assert google_dk.transport == "streamable-http"
    assert google_dk.read_only_enforced is True

    tf = by_id["terraform-registry-ro"]
    assert tf.maturity == "GA"
    assert tf.transport == "stdio"
    assert tf.read_only_enforced is True
    assert "TFE_TOKEN" not in tf.required_env_vars
    tf_ag_cfg = cast(dict[str, object], tf.snippets["antigravity"]["config"])
    tf_args = [str(item) for item in cast(list[object], tf_ag_cfg.get("args", []))]
    assert "--toolsets=default" in tf_args
    tf_env = cast(dict[str, object], tf_ag_cfg.get("env", {}))
    assert "TFE_TOKEN" not in tf_env

    gh = by_id["github-readonly"]
    assert gh.maturity == "GA"
    assert gh.endpoint == "https://api.githubcopilot.com/mcp/readonly"
    assert gh.read_only_enforced is True
    for client in ("antigravity", "claude_code"):
        cfg_tbl = cast(dict[str, object], gh.snippets[client]["config"])
        headers = cast(dict[str, object], cfg_tbl.get("headers", {}))
        assert headers.get("X-MCP-Readonly") == "true"
        assert headers.get("X-MCP-Lockdown") == "true"
        assert "X-MCP-Toolsets" in headers

    azure = by_id["azure-mcp-ro"]
    assert azure.maturity == "GA"
    assert azure.pinned_artifact == "@azure/mcp@3.0.1"
    assert azure.read_only_enforced is True
    az_cfg = cast(dict[str, object], azure.snippets["antigravity"]["config"])
    az_args = [str(item) for item in cast(list[object], az_cfg.get("args", []))]
    assert "--read-only" in az_args
    assert "--mode" in az_args
    assert "consolidated" in az_args

    pbi = by_id["powerbi-authoring-ro"]
    assert pbi.maturity == "GA"
    assert pbi.pinned_artifact == "@microsoft/powerbi-modeling-mcp@1.0.0"
    assert pbi.read_only_enforced is True
    pbi_cfg = cast(dict[str, object], pbi.snippets["antigravity"]["config"])
    pbi_args = [str(item) for item in cast(list[object], pbi_cfg.get("args", []))]
    assert "--readonly" in pbi_args

    db_docs = by_id["databricks-devhub-docs"]
    assert db_docs.endpoint == "https://developers.databricks.com/api/mcp"
    assert db_docs.read_only_enforced is True

    db_unity = by_id["databricks-unity-gateway"]
    assert db_unity.maturity == "GA"
    assert "system.ai.genie_one_mcp" in db_unity.endpoint
    assert "/api/2.0/mcp/" not in db_unity.endpoint
    assert db_unity.read_only_enforced is True

    pw = by_id["playwright-qa-isolated"]
    assert pw.maturity == "Pre-1.0"
    assert pw.pinned_artifact == "@playwright/mcp@0.0.88"
    assert pw.read_only_enforced is True
    pw_cfg = cast(dict[str, object], pw.snippets["antigravity"]["config"])
    pw_args = [str(item) for item in cast(list[object], pw_cfg.get("args", []))]
    assert "--headless" in pw_args
    assert "--isolated" in pw_args
    assert "--caps=testing" in pw_args
    assert "--caps=vision" not in pw_args
    joined_pw = " ".join(pw_args)
    for blocked in ("browser_run_code", "browser_run_code_unsafe", "browser_evaluate"):
        assert blocked not in joined_pw
        assert blocked not in pw.eager_tools

    ctx7 = by_id["context7"]
    assert ctx7.endpoint == "https://mcp.context7.com/mcp"
    assert ctx7.provenance == "third-party"
    assert ctx7.privacy_notice.strip() != ""


def test_antigravity_snippets_server_url_and_eager_limit() -> None:
    catalog = mc.load_mcp_catalog(REPO_ROOT)

    for entry in catalog.servers:
        ag = entry.snippets["antigravity"]
        expected_path = (
            "~/.gemini/config/mcp_config.json"
            if entry.recommended_scope == "user"
            else ".agents/mcp_config.json"
        )
        assert ag["config_path"] == expected_path
        cfg = cast(dict[str, object], ag["config"])
        if entry.transport == "streamable-http":
            assert "serverUrl" in cfg
            assert str(cfg["serverUrl"]).startswith("https://")
            assert "httpUrl" not in cfg
            assert "sseUrl" not in cfg
        assert len(entry.eager_tools) <= 2
        tools_cfg = cfg.get("tools")
        if isinstance(tools_cfg, dict):
            eager_count = sum(
                1
                for tool_meta in cast(dict[str, object], tools_cfg).values()
                if isinstance(tool_meta, dict)
                and bool(cast(dict[str, object], tool_meta).get("eager"))
            )
            assert eager_count <= 2


def test_claude_code_and_desktop_snippet_rules() -> None:
    catalog = mc.load_mcp_catalog(REPO_ROOT)

    for entry in catalog.servers:
        cc = entry.snippets["claude_code"]
        expected_cc_path = "~/.claude.json" if entry.recommended_scope == "user" else ".mcp.json"
        assert cc["config_path"] == expected_cc_path
        cc_cfg = cast(dict[str, object], cc["config"])
        if entry.transport == "streamable-http":
            assert cc_cfg.get("type") == "http"
            assert str(cc_cfg.get("url", "")).startswith("https://")

        cd = entry.snippets["claude_desktop"]
        if entry.transport == "stdio":
            assert cd["mode"] == "stdio-json"
            assert cd["config_path"] == "claude_desktop_config.json"
            assert isinstance(cd.get("config"), dict)
        else:
            assert cd["mode"] == "custom-connector-ui"
            assert "Settings > Connectors" in str(cd.get("instruction", ""))
            assert "config_path" not in cd


def test_catalog_forbids_floating_refs_http_and_secrets(tmp_path: Path) -> None:
    assert list((REPO_ROOT / "plugin").rglob("mcp_config.json")) == []

    raw_catalog = (REPO_ROOT / CATALOG_REL).read_text(encoding="utf-8")
    for token in ("@latest", ":latest", "npx -y", "http://"):
        assert token not in raw_catalog

    synthetic_secret = "ghp_" + "A" * 36
    mutated = VALID_MINIMAL_CATALOG.replace(
        'config = { serverUrl = "https://mcp.example.com/mcp" }',
        f'config = {{ serverUrl = "https://mcp.example.com/mcp", '
        f'headers = {{ Authorization = "Bearer {synthetic_secret}" }} }}',
        1,
    )
    _write(tmp_path, str(CATALOG_REL), mutated)
    errors = mc.validate_mcp_catalog(tmp_path)
    assert errors
    assert any("secret" in err.lower() or "mcp01" in err.lower() for err in errors)
    assert synthetic_secret not in "\n".join(errors)


def test_check_structure_validates_mcp_catalog_pass(tmp_path: Path) -> None:
    assert cs.check_mcp_catalog(REPO_ROOT) == []

    _write_minimal_structure_repo(tmp_path)
    assert cs.check_mcp_catalog(tmp_path) == []

    (tmp_path / CATALOG_REL).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / CATALOG_REL, tmp_path / CATALOG_REL)
    assert cs.check_mcp_catalog(tmp_path) == []
    assert cs.main([], root=tmp_path) == 0


@pytest.mark.parametrize(
    ("case_name", "catalog_text", "pack_recommended"),
    [
        (
            "at-latest",
            VALID_MINIMAL_CATALOG.replace(
                'endpoint = "https://mcp.example.com/mcp"',
                'pinned_artifact = "@azure/mcp@latest"',
            ).replace('transport = "streamable-http"', 'transport = "stdio"'),
            None,
        ),
        (
            "npx-y",
            VALID_MINIMAL_CATALOG.replace(
                'config = { serverUrl = "https://mcp.example.com/mcp" }',
                'config = { command = "npx", args = ["-y", "@azure/mcp@3.0.1"] }',
            ),
            None,
        ),
        (
            "uvx-unpinned",
            VALID_MINIMAL_CATALOG.replace(
                'config = { serverUrl = "https://mcp.example.com/mcp" }',
                'config = { command = "uvx", args = ["some-mcp-server"] }',
            ),
            None,
        ),
        (
            "docker-latest",
            VALID_MINIMAL_CATALOG.replace(
                'config = { serverUrl = "https://mcp.example.com/mcp" }',
                'config = { command = "docker", args = ["run", "example/mcp:latest"] }',
            ),
            None,
        ),
        (
            "insecure-http",
            VALID_MINIMAL_CATALOG.replace(
                "https://mcp.example.com/mcp",
                "http://mcp.example.com/mcp",
            ),
            None,
        ),
        (
            "missing-field",
            VALID_MINIMAL_CATALOG.replace('verified_at = "2026-12-21"\n', ""),
            None,
        ),
        (
            "eager-tools-over-limit",
            VALID_MINIMAL_CATALOG.replace(
                "eager_tools = []",
                'eager_tools = ["t1", "t2", "t3"]',
            ),
            None,
        ),
        (
            "antigravity-http-url",
            VALID_MINIMAL_CATALOG.replace(
                'serverUrl = "https://mcp.example.com/mcp"',
                'httpUrl = "https://mcp.example.com/mcp"',
            ),
            None,
        ),
        (
            "antigravity-sse-url",
            VALID_MINIMAL_CATALOG.replace(
                'serverUrl = "https://mcp.example.com/mcp"',
                'sseUrl = "https://mcp.example.com/mcp"',
            ),
            None,
        ),
        (
            "claude-code-missing-type-http",
            VALID_MINIMAL_CATALOG.replace(
                'config = { type = "http", url = "https://mcp.example.com/mcp" }',
                'config = { url = "https://mcp.example.com/mcp" }',
            ),
            None,
        ),
        (
            "claude-desktop-stdio-json-for-http",
            VALID_MINIMAL_CATALOG.replace(
                'mode = "custom-connector-ui"\n'
                'instruction = "Settings > Connectors > Add custom connector: '
                'https://mcp.example.com/mcp"',
                'mode = "stdio-json"\nconfig_path = "claude_desktop_config.json"\n'
                'server_key = "example-ro"\nconfig = { command = "npx", args = [] }',
            ),
            None,
        ),
        (
            "synthetic-secret",
            VALID_MINIMAL_CATALOG.replace(
                'config = { serverUrl = "https://mcp.example.com/mcp" }',
                'config = { serverUrl = "https://mcp.example.com/mcp", '
                'headers = { Authorization = "Bearer ' + ("ghp_" + "B" * 36) + '" } }',
                1,
            ),
            None,
        ),
        (
            "unknown-pack-recommended-mcp",
            VALID_MINIMAL_CATALOG,
            'recommended_mcps = ["nonexistent-mcp"]\n',
        ),
    ],
)
def test_check_mcp_catalog_rejects_all_forbidden_patterns(
    tmp_path: Path,
    case_name: str,
    catalog_text: str,
    pack_recommended: str | None,
) -> None:
    _write_minimal_structure_repo(tmp_path)
    _write(tmp_path, str(CATALOG_REL), catalog_text)
    if pack_recommended is not None:
        _write(
            tmp_path,
            "harness/packs/python/pack.toml",
            '[pack]\nname = "python"\ndescription = "Python pack"\n' + pack_recommended,
        )

    errors = cs.check_mcp_catalog(tmp_path)
    assert errors, f"Expected validation error for {case_name}"
    assert cs.main([], root=tmp_path) == 1


def test_compute_trifecta_and_recommend_mcps() -> None:
    catalog = mc.load_mcp_catalog(REPO_ROOT)
    by_id = _server_map(catalog)

    safe_audit = mc.compute_trifecta([by_id["spec-board-mcp"], by_id["microsoft-learn"]])
    assert safe_audit.reads_private_data is True
    assert safe_audit.ingests_untrusted_content is False
    assert safe_audit.external_egress_or_write is False
    assert safe_audit.lethal_trifecta is False

    lethal_audit = mc.compute_trifecta([by_id["github-readonly"], by_id["context7"]])
    assert lethal_audit.reads_private_data is True
    assert lethal_audit.ingests_untrusted_content is True
    assert lethal_audit.external_egress_or_write is True
    assert lethal_audit.lethal_trifecta is True
    assert "github-readonly" in lethal_audit.contributors["reads_private_data"]
    assert "context7" in lethal_audit.contributors["external_egress_or_write"]

    recs, rec_audit = mc.recommend_mcps(
        catalog,
        {"github": ["github-readonly"], "python": ["google-developer-knowledge"]},
    )
    rec_ids = [item["id"] for item in recs]
    assert rec_ids == ["spec-board-mcp", "github-readonly", "google-developer-knowledge"]
    assert rec_audit.lethal_trifecta is False


@pytest.mark.parametrize(
    ("raw_line", "error_hint"),
    [
        ('recommended_mcps = ["nonexistent-mcp"]', "unknown MCP"),
        ('recommended_mcps = ["https://mcp.example.com/mcp"]', "kebab-case"),
        ('recommended_mcps = ["npx -y @azure/mcp@3.0.1"]', "kebab-case"),
        (
            'recommended_mcps = ["' + ("ghp_" + "C" * 36) + '"]',
            "kebab-case",
        ),
        ('recommended_mcps = "example-ro"', "recommended_mcps"),
        ("recommended_mcps = [123]", "recommended_mcps"),
    ],
    ids=[
        "unknown-id",
        "free-url",
        "shell-command",
        "synthetic-credential",
        "invalid-string-type",
        "invalid-int-element",
    ],
)
def test_load_pack_validates_recommended_mcps(
    tmp_path: Path, raw_line: str, error_hint: str
) -> None:
    _write(tmp_path, str(CATALOG_REL), VALID_MINIMAL_CATALOG)
    _write(
        tmp_path,
        "harness/packs/python/pack.toml",
        '[pack]\nname = "python"\ndescription = "Python pack"\n'
        'recommended_mcps = ["example-ro", "example-ro"]\n',
    )
    pack = config.load_pack(tmp_path, "python")
    assert pack.recommended_mcps == ("example-ro",)

    _write(
        tmp_path,
        "harness/packs/python/pack.toml",
        f'[pack]\nname = "python"\ndescription = "Python pack"\n{raw_line}\n',
    )
    with pytest.raises(config.ConfigError) as exc_info:
        config.load_pack(tmp_path, "python")
    assert error_hint.lower() in str(exc_info.value).lower()


@pytest.mark.parametrize(
    ("pack_name", "expected_mcps"),
    [
        ("azure-cloud", ("microsoft-learn", "azure-mcp-ro")),
        ("bi-pbip", ("microsoft-learn", "powerbi-authoring-ro")),
        ("terraform", ("microsoft-learn", "terraform-registry-ro")),
        ("ai-engineering", ("google-developer-knowledge",)),
        ("python", ("google-developer-knowledge",)),
        ("web-ui", ("google-developer-knowledge", "playwright-qa-isolated")),
        ("web-bff", ("playwright-qa-isolated",)),
        ("github", ("github-readonly",)),
        ("data-engineering", ("databricks-devhub-docs", "databricks-unity-gateway")),
        ("data-contracts", ("databricks-devhub-docs", "databricks-unity-gateway")),
    ],
)
def test_packs_declare_expected_recommended_mcps(
    pack_name: str, expected_mcps: tuple[str, ...]
) -> None:
    pack = config.load_pack(REPO_ROOT, pack_name)
    assert pack.recommended_mcps == expected_mcps

    catalog = mc.load_mcp_catalog(REPO_ROOT)
    core_recs, _ = mc.recommend_mcps(catalog, {})
    assert [item["id"] for item in core_recs] == ["spec-board-mcp"]
    assert core_recs[0]["source"] == "core"


def test_mcp_governance_skill_covers_required_controls() -> None:
    skill_path = REPO_ROOT / "plugin" / "skills" / "mcp-governance" / "SKILL.md"
    assert skill_path.is_file()
    text = skill_path.read_text(encoding="utf-8")
    lowered = text.lower()

    required_remote_1p = (
        "allowlist",
        "tls 1.2+",
        "tofu",
        "sha-256",
        "name",
        "description",
        "inputschema",
        "outputschema",
        "annotations",
        "dlp",
    )
    for term in required_remote_1p:
        assert term in lowered, f"mcp-governance/SKILL.md missing remote 1P control `{term}`"

    # 5 indicadores de Tool Poisoning (MCP03)
    assert "mcp03" in lowered
    for indicator_idx in ("1.", "2.", "3.", "4.", "5."):
        assert indicator_idx in text or "5 indicadores" in lowered
    assert "5 indicadores" in lowered or "cinco indicadores" in lowered

    # Controles para stdio local pinado (Windows e pin exato / digest OCI)
    for term in ("node", "cli.js", "cmd /c npx", "digest oci"):
        assert term in lowered, f"mcp-governance/SKILL.md missing stdio control `{term}`"

    # Orçamento de contexto (global <= 2 1P e projeto diferido / Tool Search com <= 2 eager_tools)
    for term in ("<= 2", "1p", "tool search", "eager_tools"):
        assert term in lowered, f"mcp-governance/SKILL.md missing context budget term `{term}`"

    assert cs.check_leaks(REPO_ROOT) == []


def test_harness_setup_skill_documents_optin_mcp_review() -> None:
    skill_path = REPO_ROOT / "plugin" / "skills" / "harness-setup" / "SKILL.md"
    assert skill_path.is_file()
    text = skill_path.read_text(encoding="utf-8")
    lowered = text.lower()

    for term in (
        "cli.py init --recommend",
        "--json",
        "recommended_mcps",
        "snippets",
        "trifecta_audit",
        "opt-in",
    ):
        assert term in lowered, f"harness-setup/SKILL.md missing `{term}`"

    assert "nunca" in lowered or "proibid" in lowered
    assert "mcp" in lowered
    assert cs.check_leaks(REPO_ROOT) == []


def test_adr_0062_exists_and_documents_scope() -> None:
    adr_path = REPO_ROOT / "docs" / "adr" / "0062-mcp-catalog-and-spec-board.md"
    assert adr_path.is_file(), "missing docs/adr/0062-mcp-catalog-and-spec-board.md"
    text = adr_path.read_text(encoding="utf-8")
    lowered = text.lower()

    assert "# ADR-0062" in text
    assert "Status: Accepted" in text

    for decision_id in ("D1", "D2", "D3", "D4", "D5", "D6", "D7"):
        assert decision_id in text, f"ADR-0062 missing decision `{decision_id}`"

    for owasp_id in (
        "MCP01",
        "MCP02",
        "MCP03",
        "MCP04",
        "MCP09",
        "MCP10",
        "LLM01",
        "LLM02",
        "LLM05",
        "LLM10",
        "ASI02",
        "ASI03",
    ):
        assert owasp_id in text, f"ADR-0062 missing OWASP control `{owasp_id}`"

    for scope_term in (
        "spec-state.v1",
        "packages/spec-board-mcp/",
        "check_tamper.py --update",
    ):
        assert scope_term in lowered or scope_term in text, f"ADR-0062 missing `{scope_term}`"


def test_mcp_catalog_supports_dotdir_layout_and_legacy_migration(tmp_path: Path) -> None:
    import doctor
    import init
    import mcp_catalog

    target = tmp_path / "consumer-repo"
    target.mkdir()
    src_catalog = (REPO_ROOT / "harness" / "mcp-catalog.toml").read_text(encoding="utf-8")
    _write(target, "harness/mcp-catalog.toml", src_catalog)
    _write(
        target,
        "harness.toml",
        '[project]\nname = "consumer-repo"\n\n[packs]\nenabled = ["github"]\n',
    )

    assert init.main(["--target", str(target), "--packs", "github"], source=REPO_ROOT) == 0
    assert (target / ".harness" / "mcp-catalog.toml").is_file()
    assert not (target / "harness" / "mcp-catalog.toml").exists()
    assert (target / ".harness" / "runtime" / "mcp_catalog.py").is_file()

    assert config.detect_layout(target) == config.DOTDIR_LAYOUT
    loaded = mcp_catalog.load_mcp_catalog(target)
    assert len(loaded.servers) >= 11
    assert mcp_catalog.validate_mcp_catalog(target) == []
    assert cs.check_mcp_catalog(target) == []

    _write(
        target,
        ".mcp.json",
        '{"mcpServers": {"microsoft-learn": '
        '{"type": "http", "url": "https://learn.microsoft.com/api/mcp"}}}',
    )
    checks = doctor.check_mcp_configs(target)
    assert len(checks) == 1
    assert checks[0].name == "mcp-audit"
    assert checks[0].ok is True
