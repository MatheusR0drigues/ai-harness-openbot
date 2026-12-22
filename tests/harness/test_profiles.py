"""Opt-in stack packs (harness/packs/<name>/) load, merge and ship clean PT-BR rules."""

from __future__ import annotations

import re
import shutil
import tomllib
from pathlib import Path

import check_structure
import config
import pytest
from config import Pack

PACKS = (
    "python",
    "node",
    "web-ui",
    "web-bff",
    "research-guard",
    "data-engineering",
    "data-contracts",
    "api-contracts",
    "bi-pbip",
    "terraform",
    "azure-cloud",
    "ai-engineering",
    "github",
    "release-craft",
    "chatbot-agents",
)
PACKS_DIR = config.REPO_ROOT / "harness" / "packs"
MAX_RULE_BYTES = 24_000
TRIGGERS = frozenset({"always_on", "glob", "model_decision", "manual"})
FRONTMATTER_KEYS = frozenset({"trigger", "globs", "description"})
YAML_INDICATORS = tuple("-?:,[]{}#&*!|>'\"%@`")
EXPECTED_GATES = {
    "python": (
        "py-format",
        "py-lint",
        "py-types",
        "py-tests",
        "py-audit",
        "py-determinism",
        "py-comments",
        "py-alembic",
    ),
    "node": ("node-lint", "node-types", "node-tests", "node-audit"),
    "web-ui": (),
    "web-bff": (),
    "research-guard": (),
    "data-engineering": ("spark-antipatterns",),
    "data-contracts": (),
    "api-contracts": ("contract-hashes",),
    "bi-pbip": ("pbip-sanity",),
    "terraform": ("terraform-sanity",),
    "azure-cloud": (),
    "ai-engineering": (),
    "github": ("github-workflows-lint",),
    "release-craft": ("changelog-sanity", "version-bump"),
    "chatbot-agents": (),
}
FAST_GATES = {
    "py-format",
    "py-lint",
    "py-determinism",
    "py-comments",
    "py-alembic",
    "node-lint",
    "node-types",
    "spark-antipatterns",
    "contract-hashes",
    "pbip-sanity",
    "terraform-sanity",
    "github-workflows-lint",
    "changelog-sanity",
}
PT_PT_WORDS = re.compile(
    r"\b(?:ficheiros?|ecrãs?|utilizador(?:es|as?)?|telemóve(?:l|is)|registos?|equipas?"
    r"|partilh\w*|aceder|acedid\w*|guardar|rato|sítios?\s+web)\b",
    re.IGNORECASE,
)


def frontmatter(text: str) -> tuple[dict[str, str], list[str]]:
    """Parse the flat `key: value` frontmatter Antigravity reads; return (fields, problems)."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return {}, ["file must start with a `---` frontmatter line"]
    try:
        end = lines.index("---", 1)
    except ValueError:
        return {}, ["frontmatter has no closing `---`"]
    fields: dict[str, str] = {}
    problems: list[str] = []
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = re.fullmatch(r"([A-Za-z_][\w-]*):(?: (.*))?", line)
        if match is None:
            problems.append(f"not a flat `key: value` line: {line!r}")
            continue
        key, value = match.group(1), (match.group(2) or "").strip()
        if key not in FRONTMATTER_KEYS:
            problems.append(f"unknown key `{key}`")
        if key in fields:
            problems.append(f"duplicate key `{key}`")
        if value[:1] in ('"', "'"):
            quote = value[0]
            inner = value[1:-1]
            escaped = inner.replace('\\"', "") if quote == '"' else inner.replace("''", "")
            if len(value) < 2 or value[-1] != quote or quote in escaped:
                problems.append(f"`{key}` has unbalanced quotes")
            value = inner
        elif ": " in value or " #" in value or value.startswith(YAML_INDICATORS):
            problems.append(f"`{key}` must be quoted: {value!r}")
        if not value:
            problems.append(f"`{key}` is empty")
        fields[key] = value
    trigger = fields.get("trigger", "")
    if trigger not in TRIGGERS:
        problems.append(f"trigger must be one of {sorted(TRIGGERS)}, got `{trigger}`")
    if trigger == "glob" and not fields.get("globs"):
        problems.append("trigger `glob` needs `globs`")
    if trigger == "model_decision" and not fields.get("description"):
        problems.append("trigger `model_decision` needs `description`")
    if not "\n".join(lines[end + 1 :]).strip():
        problems.append("rule body is empty")
    return fields, problems


def load(name: str) -> Pack:
    return config.load_pack(config.REPO_ROOT, name)


def pack_files() -> list[Path]:
    return sorted(
        path for path in PACKS_DIR.rglob("*") if path.is_file() and "__pycache__" not in path.parts
    )


def rule_paths() -> list[Path]:
    return [load(name).root / rule for name in PACKS for rule in load(name).rules]


def test_every_supported_pack_ships() -> None:
    shipped = {path.name for path in PACKS_DIR.iterdir() if path.is_dir()}

    assert shipped == set(PACKS) == config.SUPPORTED_PACKS


@pytest.mark.parametrize("name", PACKS)
def test_pack_loads_with_stack_gates_only(name: str) -> None:
    pack = load(name)

    assert pack.name == name
    assert pack.description.strip()
    assert pack.rules or pack.skills or pack.agents, (
        "every pack ships rules, skills, or declarative agents"
    )
    assert tuple(gate.name for gate in pack.gates) == EXPECTED_GATES[name]
    assert all(gate.group == "stack" for gate in pack.gates)
    assert {gate.name for gate in pack.gates if gate.fast} == FAST_GATES & {
        gate.name for gate in pack.gates
    }
    assert all(gate.hint.strip() for gate in pack.gates)


@pytest.mark.parametrize("name", PACKS)
def test_pack_rules_folder_matches_declared_rules(name: str) -> None:
    pack = load(name)
    shipped = {f"rules/{path.name}" for path in (pack.root / "rules").glob("*.md")}

    assert shipped == set(pack.rules)


@pytest.mark.parametrize(
    "name",
    [
        "python",
        "node",
        "data-engineering",
        "api-contracts",
        "bi-pbip",
        "terraform",
        "github",
        "release-craft",
    ],
)
def test_python_gate_scripts_exist(name: str) -> None:
    for gate in load(name).gates:
        if gate.command[0] == "python":
            assert (config.REPO_ROOT / gate.command[1]).is_file(), gate.name


def test_api_contracts_gate_metadata() -> None:
    gates = load("api-contracts").gates
    assert len(gates) == 1
    assert gates[0].name == "contract-hashes"
    assert gates[0].fast is True
    assert gates[0].timeout == 120
    assert gates[0].requires_glob == "contracts/**/*.sha256"


def test_python_pack_gates_require_matching_files() -> None:
    gates = {gate.name: gate for gate in load("python").gates}

    assert gates["py-audit"].requires_glob == "uv.lock"
    assert all(gate.requires_glob for gate in gates.values())
    assert all(gate.requires_glob == "package.json" for gate in load("node").gates)


def test_research_guard_registers_antigravity_pre_tool_hook() -> None:
    pack = load("research-guard")

    assert pack.hooks == ()
    assert pack.rules == ("rules/research-policy.md",)


@pytest.mark.parametrize("path", rule_paths(), ids=lambda path: path.name)
def test_rule_has_valid_frontmatter_and_size(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    _, problems = frontmatter(text)

    assert not problems, problems
    assert len(path.read_bytes()) < MAX_RULE_BYTES
    assert "\ufeff" not in text


@pytest.mark.parametrize("path", rule_paths(), ids=lambda path: path.name)
def test_rule_uses_brazilian_portuguese(path: Path) -> None:
    found = PT_PT_WORDS.findall(path.read_text(encoding="utf-8"))

    assert not found, f"PT-PT forms found (use PT-BR): {found}"


def test_web_ui_rule_states_wcag_contrast_ratios() -> None:
    fields, _ = frontmatter((PACKS_DIR / "web-ui" / "rules" / "ui_ux_design.md").read_text("utf-8"))
    text = (PACKS_DIR / "web-ui" / "rules" / "ui_ux_design.md").read_text(encoding="utf-8")

    assert fields["trigger"] == "glob"
    assert fields["globs"] == "**/*.html, **/*.css, **/*.tsx, **/*.jsx, **/*.vue"
    assert "WCAG 2.2" in text
    assert "4.5:1" in text
    assert "3:1" in text


def test_python_rule_targets_python_files() -> None:
    fields, _ = frontmatter((PACKS_DIR / "python" / "rules" / "python.md").read_text("utf-8"))

    assert (fields["trigger"], fields["globs"]) == ("glob", "**/*.py")


def test_chatbot_agents_rule_uses_model_decision() -> None:
    text = (PACKS_DIR / "chatbot-agents" / "rules" / "chatbot-agents.md").read_text(
        encoding="utf-8"
    )
    fields, problems = frontmatter(text)

    assert problems == []
    assert fields["trigger"] == "model_decision"
    assert bool(fields.get("description"))


@pytest.mark.parametrize(
    "path", pack_files(), ids=lambda path: path.relative_to(PACKS_DIR).as_posix()
)
def test_pack_file_has_no_project_leaks(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    leaks = [term for line in text.splitlines() for term in check_structure.find_line_leaks(line)]
    assert not leaks, f"{path.name} mentions project-specific or other-IDE terms: {leaks}"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("trigger: glob\n", "start with"),
        ("---\ntrigger: glob\n", "no closing"),
        ("---\ntrigger: glob\n---\nbody\n", "needs `globs`"),
        ("---\ntrigger: model_decision\n---\nbody\n", "needs `description`"),
        ("---\ntrigger: sometimes\n---\nbody\n", "trigger must be one of"),
        ("---\ntrigger: always_on\ndescription: Regras: tudo\n---\nbody\n", "must be quoted"),
        ("---\ntrigger: glob\nglobs: *.py\n---\nbody\n", "must be quoted"),
        ('---\ntrigger: always_on\ndescription: "aberta\n---\nbody\n', "unbalanced"),
        ("---\ntrigger: always_on\n  nested: x\n---\nbody\n", "flat"),
        ("---\ntrigger: always_on\nalias: x\n---\nbody\n", "unknown key"),
        ("---\ntrigger: always_on\n---\n\n", "body is empty"),
    ],
)
def test_frontmatter_validator_rejects_invalid_rules(text: str, problem: str) -> None:
    _, problems = frontmatter(text)

    assert any(problem in item for item in problems), problems


def test_frontmatter_validator_accepts_quoted_values() -> None:
    text = '---\ntrigger: glob\nglobs: "**/*.py"\ndescription: "Regras: Python"\n---\nCorpo\n'

    fields, problems = frontmatter(text)

    assert problems == []
    assert fields == {"trigger": "glob", "globs": "**/*.py", "description": "Regras: Python"}


def test_enabled_packs_merge_their_gates_after_core(tmp_path: Path) -> None:
    for name in PACKS:
        shutil.copytree(
            PACKS_DIR / name,
            tmp_path / "harness" / "packs" / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    core = tmp_path / "harness" / "core.toml"
    core.write_text(
        '[[gates]]\nname = "secrets"\ncommand = ["python", "scripts/harness/check_secrets.py"]\n'
        'hint = "Remova o segredo."\ngroup = "core"\nfast = true\n',
        encoding="utf-8",
    )
    enabled = ", ".join(f'"{name}"' for name in PACKS)
    target = tmp_path / "harness.toml"
    target.write_text(
        f'[project]\nname = "demo"\n\n[packs]\nenabled = [{enabled}]\n\n'
        '[[gates]]\nname = "custom"\n'
        'command = ["make", "check"]\nhint = "Corrija."\ngroup = "stack"\n',
        encoding="utf-8",
    )

    cfg = config.load(target)

    names = [gate.name for gate in cfg.gates]
    assert cfg.packs == PACKS
    assert names == [
        "secrets",
        *EXPECTED_GATES["python"],
        *EXPECTED_GATES["node"],
        *EXPECTED_GATES["data-engineering"],
        *EXPECTED_GATES["api-contracts"],
        *EXPECTED_GATES["bi-pbip"],
        *EXPECTED_GATES["terraform"],
        *EXPECTED_GATES["ai-engineering"],
        *EXPECTED_GATES["github"],
        *EXPECTED_GATES["release-craft"],
        "custom",
    ]


def test_pack_gate_names_do_not_collide_with_repository_gates() -> None:
    def read(path: Path) -> dict[str, object]:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))

    core = config.parse(read(config.REPO_ROOT / "harness" / "core.toml"))
    project = config.parse(read(config.CONFIG_PATH))
    merged = config.merge(core, project)

    combined = config.merge_packs(merged, tuple(load(name) for name in PACKS))

    names = [gate.name for gate in combined.gates]
    assert len(names) == len(set(names))


def test_web_ui_rule_preserves_all_floors_and_adds_visual_craft_bridge() -> None:
    path = PACKS_DIR / "web-ui" / "rules" / "ui_ux_design.md"
    text = path.read_text(encoding="utf-8")
    fields, problems = frontmatter(text)

    assert problems == []
    assert len(path.read_bytes()) < MAX_RULE_BYTES
    assert fields["trigger"] == "glob"
    assert fields["globs"] == "**/*.html, **/*.css, **/*.tsx, **/*.jsx, **/*.vue"

    required_floors_and_bridge = (
        "24x24",
        "4.5:1",
        "3:1",
        ":focus-visible",
        "prefers-reduced-motion",
        "clamp(",
        "calc(",
        'loading="lazy"',
        'fetchpriority="high"',
        "WebP",
        "AVIF",
        "<picture>",
        "aspect-ratio",
        "font-display: swap",
        "$value",
        "$type",
        "$description",
        "oklch",
        "Okabe-Ito",
        "Viridis",
        "Cividis",
        "APCA",
        "#000000",
        "#FFFFFF",
        "@layer components",
        "1280x800",
        "390x844",
        "frontend-visual-craft",
        "transition: all",
        "transition-all",
        "100vh",
        "chips",
        "badges",
        "cards aninhados",
        "ALL CAPS",
    )
    lowered = text.lower()
    missing = [term for term in required_floors_and_bridge if term.lower() not in lowered]
    assert missing == [], f"ui_ux_design.md missing floors or bridge terms: {missing}"


def test_factored_pack_boundaries_and_cohesion() -> None:
    web_ui = load("web-ui")
    assert web_ui.rules == ("rules/ui_ux_design.md",)
    assert web_ui.skills == (
        "dtcg-design-tokens",
        "dataviz-accessibility-darkmode",
        "frontend-visual-craft",
    )
    assert "__Host-" not in (PACKS_DIR / "web-ui" / "rules" / "ui_ux_design.md").read_text(
        encoding="utf-8"
    )

    web_bff = load("web-bff")
    assert web_bff.rules == ("rules/web-bff.md",)
    assert web_bff.skills == ("modular-monolith-bff", "auth-bff-oauth")
    web_bff_text = (PACKS_DIR / "web-bff" / "rules" / "web-bff.md").read_text(encoding="utf-8")
    for term in ("__Host-", "SameSite=Lax", "CSRF"):
        assert term in web_bff_text

    terraform = load("terraform")
    assert terraform.rules == ("rules/terraform.md",)
    assert terraform.skills == ("terraform-iac",)
    assert terraform.agents == ()

    azure_cloud = load("azure-cloud")
    assert azure_cloud.rules == ("rules/azure-cloud.md",)
    assert azure_cloud.agents == ()
    assert azure_cloud.skills == ("entra-fabric-oidc", "azure-terraform-waf")

    data_eng = load("data-engineering")
    assert data_eng.rules == ("rules/data-engineering.md",)
    assert data_eng.agents == ()
    assert data_eng.skills == ("medallion-lakeflow", "spark-delta-optimization")

    data_contracts = load("data-contracts")
    assert data_contracts.rules == ("rules/data-contracts.md",)
    assert data_contracts.agents == ()
    assert data_contracts.skills == ("data-contracts-odcs", "schema-drift-gatekeeper")

    ai_eng = load("ai-engineering")
    assert ai_eng.rules == ("rules/ai-engineering.md",)
    assert ai_eng.agents == ()
    assert ai_eng.skills == ("anthropic-claude-api", "mcp-governance", "secure-rag-design")

    research_guard = load("research-guard")
    assert research_guard.rules == ("rules/research-policy.md",)
    assert research_guard.skills == ()

    github = load("github")
    assert github.rules == ("rules/github.md",)
    assert github.agents == ()
    assert github.skills == ("pipeline-ci-cd",)


def test_all_packs_have_empty_agents_and_schema_keeps_optional_key() -> None:
    """Requisito 1.5: todos os 15 packs têm agents == () mantendo 'agents' em PACK_META_KEYS."""
    assert "agents" in config.PACK_META_KEYS
    assert len(config.SUPPORTED_PACKS) == 15
    for name in sorted(config.SUPPORTED_PACKS):
        assert load(name).agents == (), f"pack `{name}` must have empty agents"


@pytest.mark.parametrize(
    ("pack_name", "rule_rel", "expected_trigger", "expected_globs", "expected_skills"),
    [
        (
            "azure-cloud",
            "rules/azure-cloud.md",
            "model_decision",
            None,
            ("azure-terraform-waf", "entra-fabric-oidc"),
        ),
        (
            "ai-engineering",
            "rules/ai-engineering.md",
            "model_decision",
            None,
            ("anthropic-claude-api", "mcp-governance", "secure-rag-design"),
        ),
        (
            "github",
            "rules/github.md",
            "glob",
            ".github/workflows/*.yml, .github/workflows/*.yaml, "
            ".github/actions/**/action.yml, .github/actions/**/action.yaml",
            ("pipeline-ci-cd",),
        ),
        (
            "data-contracts",
            "rules/data-contracts.md",
            "glob",
            "**/*odcs*.yaml, **/*odcs*.yml, **/datacontract*.yaml, **/datacontract*.yml, "
            "contracts/**/*.yaml, contracts/**/*.yml, schemas/**/*.yaml, schemas/**/*.yml",
            ("data-contracts-odcs", "schema-drift-gatekeeper"),
        ),
    ],
)
def test_new_domain_pack_rules_have_valid_frontmatter_and_skill_pointers(
    pack_name: str,
    rule_rel: str,
    expected_trigger: str,
    expected_globs: str | None,
    expected_skills: tuple[str, ...],
) -> None:
    pack = load(pack_name)
    assert rule_rel in pack.rules

    path = PACKS_DIR / pack_name / rule_rel
    assert path.is_file(), f"missing rule file: {path}"
    assert len(path.read_bytes()) < MAX_RULE_BYTES

    text = path.read_text(encoding="utf-8")
    fields, problems = frontmatter(text)
    assert problems == []
    assert fields["trigger"] == expected_trigger
    if expected_globs is not None:
        assert fields["globs"] == expected_globs
    else:
        assert bool(fields.get("description"))

    for slug in expected_skills:
        assert slug in text, f"{rule_rel} missing skill pointer `{slug}`"


def test_bi_pbip_rule_expands_globs_and_points_to_skills() -> None:
    path = PACKS_DIR / "bi-pbip" / "rules" / "bi-pbip.md"
    assert len(path.read_bytes()) < MAX_RULE_BYTES

    text = path.read_text(encoding="utf-8")
    fields, problems = frontmatter(text)
    assert problems == []
    assert fields["trigger"] == "glob"
    assert fields["globs"] == (
        "**/*.tmdl, **/*.pbip, **/*.pbir, **/report.json, "
        "**/page.json, **/visual.json, **/bookmarks.json"
    )

    for slug in ("powerbi-pbip-tmdl", "dataviz-accessibility-darkmode", "dtcg-design-tokens"):
        assert slug in text, f"bi-pbip.md missing skill pointer `{slug}`"

    for floor in (
        "Star Schema",
        "DIVIDE()",
        "Value.NativeQuery",
        "pbip-sanity",
        "Okabe-Ito",
        "4.5:1",
        "3:1",
    ):
        assert floor in text, f"bi-pbip.md missing preserved floor `{floor}`"


def test_data_engineering_rule_points_to_data_skills() -> None:
    path = PACKS_DIR / "data-engineering" / "rules" / "data-engineering.md"
    assert len(path.read_bytes()) < MAX_RULE_BYTES

    text = path.read_text(encoding="utf-8")
    fields, problems = frontmatter(text)
    assert problems == []
    assert (fields["trigger"], fields["globs"]) == ("glob", "**/*.py, **/*.sql")

    for slug in ("medallion-lakeflow", "spark-delta-optimization", "dataops-ci-cd"):
        assert slug in text, f"data-engineering.md missing skill pointer `{slug}`"

    for floor in (
        ".toPandas()",
        "@pandas_udf",
        "CLUSTER BY",
        "assertDataFrameEqual",
        "StructType",
        "quarentena",
        "DLQ",
        "IS DISTINCT FROM",
    ):
        assert floor in text, f"data-engineering.md missing preserved floor `{floor}`"


def test_chatbot_agents_rule_points_to_all_six_pack_skills() -> None:
    path = PACKS_DIR / "chatbot-agents" / "rules" / "chatbot-agents.md"
    assert len(path.read_bytes()) < MAX_RULE_BYTES

    text = path.read_text(encoding="utf-8")
    fields, problems = frontmatter(text)
    assert problems == []
    assert fields["trigger"] == "model_decision"
    assert bool(fields.get("description"))

    for slug in (
        "chatbot-context-memory",
        "chatbot-agent-loop",
        "chatbot-protocols-hitl",
        "chatbot-evals-llmops",
        "mcp-governance",
        "secure-rag-design",
    ):
        assert slug in text, f"chatbot-agents.md missing skill pointer `{slug}`"

    for floor in (
        "KV-Cache",
        "CoALA",
        "max_turns",
        "Adaptive Thinking",
        "Authorization-First Retrieval",
        "AG-UI 1.0",
        "CaMeL",
        "pass^k",
        "OTel GenAI",
    ):
        assert floor in text, f"chatbot-agents.md missing preserved floor `{floor}`"
