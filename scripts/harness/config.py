"""Loader and schema validation for harness/core.toml + harness.toml (stdlib only).

harness/core.toml (harness-owned) holds the core gates and the controls baseline;
harness.toml (project-owned) holds project settings, opt-in packs and custom gates
(ADR-0011). Harness Python code remains stack-agnostic: projects configure data here.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, cast

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_RELATIVE = Path("harness") / "core.toml"
CORE_KEYS = frozenset({"controls", "gates"})
DEFAULT_TIMEOUT = 600
GROUPS = ("core", "harness", "stack")
SUPPORTED_PACKS = frozenset(
    {
        "python",
        "node",
        "web-ui",
        "web-bff",
        "research-guard",
        "data-engineering",
        "data-contracts",
        "bi-pbip",
        "terraform",
        "azure-cloud",
        "ai-engineering",
        "github",
        "chatbot-agents",
        "api-contracts",
        "release-craft",
    }
)
CORE_AGENT_NAMES = frozenset(
    {
        "researcher",
        "planner",
        "implementer",
        "code-reviewer",
        "security-auditor",
    }
)
GLOBAL_AGENT_NAMES = CORE_AGENT_NAMES

TOP_LEVEL_KEYS = frozenset(
    {
        "project",
        "packs",
        "skills",
        "secrets",
        "untrusted",
        "code_risks",
        "comments",
        "determinism",
        "controls",
        "gates",
        "agents",
        "init",
        "ecosystem",
    }
)
PROJECT_KEYS = frozenset({"name", "profile"})
PACKS_KEYS = frozenset({"enabled"})
SKILLS_KEYS = frozenset({"enabled"})
AGENTS_KEYS = frozenset({"allow_override"})
INIT_KEYS = frozenset({"skip_templates"})
INIT_TEMPLATE_NAMES = ("anti-patterns", "product", "structure", "tech")
ECOSYSTEM_KEYS = frozenset(
    {
        "name",
        "role",
        "peers",
        "contracts",
        "control_repo",
        "owned_edges",
        "consumed_edges",
        "communicates_with",
        "conformance_profiles",
    }
)
ECOSYSTEM_ROLES = ("producer", "consumer", "peer", "hybrid")
CONTRACT_PREFIXES = ("contracts/", "schemas/")
SECRETS_KEYS = frozenset({"extra_patterns", "exempt_paths", "safe_values", "safe_value_patterns"})
SCAN_KEYS = frozenset({"include", "exempt_paths"})
CONTROLS_KEYS = frozenset({"required_gates", "required_guards"})
PATTERN_KEYS = frozenset({"name", "regex"})
GATE_KEYS = frozenset({"name", "command", "hint", "fast", "group", "timeout", "requires_glob"})
GATE_REQUIRED = ("name", "command", "hint", "group")
PACKS_RELATIVE = Path("harness") / "packs"
PACK_FILE = "pack.toml"
PACK_TOP_KEYS = frozenset({"pack", "gates", "hooks"})
PACK_META_KEYS = frozenset({"name", "description", "rules", "skills", "agents", "recommended_mcps"})
PACK_ITEM_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PACK_HOOK_KEYS = frozenset({"event", "command", "timeout", "matcher"})
PACK_HOOK_EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "SessionStart",
    "PreInvocation",
    "PostInvocation",
    "Stop",
)
DEFAULT_HOOK_TIMEOUT = 30
CATALOG_RELATIVE = Path("harness") / "catalog.toml"
SKILL_REGIMES = ("core", "profile", "constellation", "standalone", "meta")
VALID_PROFILES = (1, 2, 3)
CATALOG_TOP_KEYS = frozenset({"profiles", "packs", "skills"})
CATALOG_PROFILE_KEYS = frozenset({"name", "description", "skills"})
CATALOG_PACK_KEYS = frozenset({"category"})
CATALOG_SKILL_KEYS = frozenset(
    {
        "regime",
        "min_profile",
        "group",
        "requires_skills",
        "composes_with",
        "tags",
        "detect_hints",
        "external_requirements",
    }
)


class ConfigError(ValueError):
    """harness.toml/.harness/config.toml or core.toml is missing or does not match the schema."""


@dataclass(frozen=True, slots=True)
class Layout:
    """Physical path layout for a canonical source repository or a `.harness/` consumer."""

    name: Literal["source", "dotdir"]
    runtime_rel: Path
    core_rel: Path
    config_rel: Path
    baseline_rel: Path
    catalog_rel: Path
    packs_rel: Path
    mcp_catalog_rel: Path = Path("harness") / "mcp-catalog.toml"


SOURCE_LAYOUT = Layout(
    name="source",
    runtime_rel=Path("scripts") / "harness",
    core_rel=Path("harness") / "core.toml",
    config_rel=Path("harness.toml"),
    baseline_rel=Path("harness") / "baseline.json",
    catalog_rel=Path("harness") / "catalog.toml",
    packs_rel=Path("harness") / "packs",
    mcp_catalog_rel=Path("harness") / "mcp-catalog.toml",
)

DOTDIR_LAYOUT = Layout(
    name="dotdir",
    runtime_rel=Path(".harness") / "runtime",
    core_rel=Path(".harness") / "core.toml",
    config_rel=Path(".harness") / "config.toml",
    baseline_rel=Path(".harness") / "baseline.json",
    catalog_rel=Path(".harness") / "catalog.toml",
    packs_rel=Path(".harness") / "packs",
    mcp_catalog_rel=Path(".harness") / "mcp-catalog.toml",
)


def _same_path(first: Path, second: Path) -> bool:
    try:
        return first.resolve() == second.resolve()
    except OSError:
        return first == second


def _is_dotdir_runtime_dir(path: Path) -> bool:
    if path.parts[-2:] == (".harness", "runtime"):
        return True
    try:
        return path.resolve().parts[-2:] == (".harness", "runtime")
    except OSError:
        return False


def detect_layout(root: Path = REPO_ROOT, *, script_dir: Path | None = None) -> Layout:
    """Detect whether `root` uses the canonical source layout or the `.harness/` consumer layout."""
    effective_script_dir = (
        script_dir
        if script_dir is not None
        else (Path(__file__).resolve().parent if _same_path(root, REPO_ROOT) else None)
    )
    if effective_script_dir is not None and _is_dotdir_runtime_dir(effective_script_dir):
        return DOTDIR_LAYOUT
    dotdir = root / ".harness"
    if (
        (dotdir / "core.toml").is_file()
        or (dotdir / "config.toml").is_file()
        or (dotdir / "runtime").is_dir()
    ):
        return DOTDIR_LAYOUT
    return SOURCE_LAYOUT


def resolve_config_path(root: Path, explicit: Path | None = None) -> Path:
    """Resolve the active project config path under `root`, honoring an explicit override."""
    if explicit is not None:
        return explicit
    dotdir_cfg = root / DOTDIR_LAYOUT.config_rel
    if dotdir_cfg.is_file():
        return dotdir_cfg
    legacy_cfg = root / SOURCE_LAYOUT.config_rel
    if legacy_cfg.is_file():
        return legacy_cfg
    return root / detect_layout(root).config_rel


CONFIG_PATH = resolve_config_path(REPO_ROOT)


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    command: tuple[str, ...]
    hint: str
    group: str
    fast: bool = False
    timeout: int = DEFAULT_TIMEOUT
    requires_glob: str = ""


@dataclass(frozen=True, slots=True)
class SecretPattern:
    name: str
    regex: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class ScanSettings:
    """Which paths a file scanner inspects. Empty `include` means the whole repository."""

    include: tuple[str, ...] = ()
    exempt_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ControlsBaseline:
    """The gates and guards the repository refuses to lose."""

    required_gates: tuple[str, ...] = ()
    required_guards: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EcosystemSettings:
    """Declarative multi-repo topology and contract paths read from [ecosystem]."""

    name: str = ""
    role: str = ""
    peers: tuple[str, ...] = ()
    contracts: tuple[str, ...] = ()
    control_repo: str = ""
    owned_edges: tuple[str, ...] = ()
    consumed_edges: tuple[str, ...] = ()
    communicates_with: tuple[str, ...] = ()
    conformance_profiles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    project_name: str
    exempt_paths: tuple[str, ...]
    extra_patterns: tuple[SecretPattern, ...]
    gates: tuple[Gate, ...]
    packs: tuple[str, ...] = ()
    profile: int | None = None
    skills: tuple[str, ...] = ()
    safe_values: tuple[str, ...] = ()
    safe_value_patterns: tuple[re.Pattern[str], ...] = ()
    untrusted: ScanSettings = ScanSettings()
    code_risks: ScanSettings = ScanSettings()
    comments: ScanSettings = ScanSettings()
    determinism: ScanSettings = ScanSettings()
    controls: ControlsBaseline = ControlsBaseline()
    core_required_gates: tuple[str, ...] = ()
    agents_allow_override: tuple[str, ...] = ()
    init_skip_templates: tuple[str, ...] = ()
    ecosystem: EcosystemSettings = EcosystemSettings()


@dataclass(frozen=True, slots=True)
class ProfileEntry:
    """Profile definition read from harness/catalog.toml."""

    level: int
    name: str
    description: str
    skills: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillEntry:
    """Skill metadata and graph edges read from harness/catalog.toml."""

    name: str
    regime: str
    min_profile: int = 1
    group: str = ""
    requires_skills: tuple[str, ...] = ()
    composes_with: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    detect_hints: tuple[str, ...] = ()
    external_requirements: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogPackEntry:
    """Pack category entry read from harness/catalog.toml."""

    name: str
    category: str


@dataclass(frozen=True, slots=True)
class Catalog:
    """Validated declarative catalog read from harness/catalog.toml."""

    profiles: dict[int, ProfileEntry]
    packs: dict[str, CatalogPackEntry]
    skills: dict[str, SkillEntry]


@dataclass(frozen=True, slots=True)
class PackHook:
    """One extra OpenBot hook handler a pack asks `cli.py init` to register."""

    event: str
    command: str
    timeout: int = DEFAULT_HOOK_TIMEOUT
    matcher: str = ""


@dataclass(frozen=True, slots=True)
class Pack:
    """An opt-in stack pack read from harness/packs/<name>/pack.toml."""

    name: str
    description: str
    root: Path
    rules: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    gates: tuple[Gate, ...] = ()
    hooks: tuple[PackHook, ...] = ()
    recommended_mcps: tuple[str, ...] = ()


def _table(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a table")
    return cast(dict[str, object], value)


def _check_keys(table: dict[str, object], allowed: frozenset[str], where: str) -> None:
    for key in table:
        if key not in allowed:
            raise ConfigError(
                f"{where}: unknown key `{key}` (allowed: {', '.join(sorted(allowed))})"
            )


def _str(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where} must be a non-empty string")
    return value


def _str_list(value: object, where: str, *, allow_empty: bool) -> tuple[str, ...]:
    items = cast(list[object], value) if isinstance(value, list) else None
    if items is None or not all(isinstance(i, str) and i for i in items):
        raise ConfigError(f"{where} must be a non-empty list of strings")
    if not items and not allow_empty:
        raise ConfigError(f"{where} must be a non-empty list of strings")
    return tuple(cast(list[str], items))


def _parse_gate(raw: object, index: int) -> Gate:
    table = _table(raw, f"gates[{index}]")
    label = f"gates[{index}]" + (
        f" ({table['name']})" if isinstance(table.get("name"), str) else ""
    )
    _check_keys(table, GATE_KEYS, label)
    for key in GATE_REQUIRED:
        if key not in table:
            raise ConfigError(f"{label}: missing required key `{key}`")
    group = _str(table["group"], f"{label}.group")
    if group not in GROUPS:
        raise ConfigError(f"{label}: group must be one of {', '.join(GROUPS)}; got `{group}`")
    fast = table.get("fast", False)
    if not isinstance(fast, bool):
        raise ConfigError(f"{label}.fast must be a boolean")
    timeout = table.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ConfigError(f"{label}.timeout must be a positive integer (seconds)")
    requires_glob = ""
    if "requires_glob" in table:
        requires_glob = _str(table["requires_glob"], f"{label}.requires_glob")
    return Gate(
        name=_str(table["name"], f"{label}.name"),
        command=_str_list(table["command"], f"{label}.command", allow_empty=False),
        hint=_str(table["hint"], f"{label}.hint"),
        group=group,
        fast=fast,
        timeout=timeout,
        requires_glob=requires_glob,
    )


def _parse_patterns(value: object) -> tuple[SecretPattern, ...]:
    if not isinstance(value, list):
        raise ConfigError("secrets.extra_patterns must be a list of {name, regex} tables")
    patterns: list[SecretPattern] = []
    for index, raw in enumerate(cast(list[object], value)):
        where = f"secrets.extra_patterns[{index}]"
        table = _table(raw, where)
        _check_keys(table, PATTERN_KEYS, where)
        name = _str(table.get("name"), f"{where}.name")
        source = _str(table.get("regex"), f"{where}.regex")
        try:
            patterns.append(SecretPattern(name, re.compile(source)))
        except re.error as exc:
            raise ConfigError(f"{where}: invalid regex `{source}`: {exc}") from exc
    return tuple(patterns)


# Grammar of a project safe-value pattern: a literal prefix, then one positive character class
# (alphanumeric ranges within one range, `_ . /`, optional trailing `-`) with a bounded quantifier.
# It is matched before any `re.compile`, so a project can never declare a catastrophic or
# match-everything regex (`.*`, `(a|a)+$`, `[^@]*`, `[ -~]+`).
_SAFE_VALUE_PATTERN_GRAMMAR = re.compile(
    r"([A-Za-z0-9_.:/-]{4,64})"
    r"(\[(?:[a-z]-[a-z]|[A-Z]-[A-Z]|[0-9]-[0-9]|[A-Za-z0-9_./])+-?\])"
    r"(\+|\*|\{[0-9]{1,4}(?:,[0-9]{1,4})?\})"
)
# Prefixes of well-known token formats: a project may never declare them "safe".
_KNOWN_TOKEN_PREFIXES = (
    "eyJ",
    "sk-",
    "sk_live_",
    "sk_test_",
    "rk_live_",
    "ya29.",
    "glpat-",
    "xox",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "AKIA",
    "ASIA",
    "AIza",
    "dapi",
    "npm_",
    "pypi-",
    "hf_",
    "shpat_",
    "whsec_",
    "sg.",
    "dop_v1_",
    "xapp-",
    "glsa_",
    "rk_test_",
)


def _parse_safe_value_patterns(value: object) -> tuple[re.Pattern[str], ...]:
    if not isinstance(value, list):
        raise ConfigError("secrets.safe_value_patterns must be a list of strings")
    compiled: list[re.Pattern[str]] = []
    for index, raw in enumerate(cast(list[object], value)):
        where = f"secrets.safe_value_patterns[{index}]"
        if not isinstance(raw, str):
            raise ConfigError(f"{where} must be a string")
        grammar = _SAFE_VALUE_PATTERN_GRAMMAR.fullmatch(raw)
        if grammar is None:
            raise ConfigError(
                f"{where} must be a literal prefix (4-64 chars of [A-Za-z0-9_.:/-]) followed by "
                "one [...] class and a +, *, {n} or {n,m} quantifier"
            )
        literal = grammar.group(1).lower()
        known = next(
            (
                p
                for p in _KNOWN_TOKEN_PREFIXES
                if literal.startswith(p.lower()) or p.lower().startswith(literal)
            ),
            None,
        )
        if known is not None:
            raise ConfigError(f"{where} starts with a known token prefix ({known})")
        try:
            compiled.append(
                re.compile(re.escape(grammar.group(1)) + grammar.group(2) + grammar.group(3))
            )
        except re.error as exc:
            raise ConfigError(f"{where} is not a valid regex: {exc}") from exc
    return tuple(compiled)


def _parse_packs(value: object) -> tuple[str, ...]:
    table = _table(value, "packs")
    _check_keys(table, PACKS_KEYS, "packs")
    enabled = _str_list(table.get("enabled", []), "packs.enabled", allow_empty=True)
    for pack in enabled:
        if pack not in SUPPORTED_PACKS:
            raise ConfigError(
                f"packs.enabled: unsupported pack `{pack}` "
                f"(supported: {', '.join(sorted(SUPPORTED_PACKS))})"
            )
    return tuple(dict.fromkeys(enabled))


def _kebab_list(value: object, where: str) -> tuple[str, ...]:
    items = _str_list(value, where, allow_empty=True)
    for item in items:
        if PACK_ITEM_RE.fullmatch(item) is None:
            raise ConfigError(
                f"{where}: invalid identifier `{item}` (expected lowercase kebab-case)"
            )
    return tuple(dict.fromkeys(items))


def _unique_str_list(value: object, where: str) -> tuple[str, ...]:
    items = _str_list(value, where, allow_empty=True)
    for item in items:
        if not item.strip():
            raise ConfigError(f"{where} must be a list of non-empty strings")
    return tuple(dict.fromkeys(items))


def _parse_skills(value: object) -> tuple[str, ...]:
    table = _table(value, "skills")
    _check_keys(table, SKILLS_KEYS, "skills")
    return _kebab_list(table.get("enabled", []), "skills.enabled")


def _parse_profile(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value not in VALID_PROFILES:
        raise ConfigError("project.profile must be 1, 2 or 3")
    return value


def _parse_scan(value: object, where: str) -> ScanSettings:
    table = _table(value, where)
    _check_keys(table, SCAN_KEYS, where)
    return ScanSettings(
        include=_str_list(table.get("include", []), f"{where}.include", allow_empty=True),
        exempt_paths=_str_list(
            table.get("exempt_paths", []), f"{where}.exempt_paths", allow_empty=True
        ),
    )


def _parse_controls(value: object, where: str) -> ControlsBaseline:
    table = _table(value, where)
    _check_keys(table, CONTROLS_KEYS, where)
    return ControlsBaseline(
        required_gates=_str_list(
            table.get("required_gates", []), f"{where}.required_gates", allow_empty=True
        ),
        required_guards=_str_list(
            table.get("required_guards", []), f"{where}.required_guards", allow_empty=True
        ),
    )


def _parse_agents(value: object) -> tuple[str, ...]:
    table = _table(value, "agents")
    _check_keys(table, AGENTS_KEYS, "agents")
    overrides = _str_list(
        table.get("allow_override", []), "agents.allow_override", allow_empty=True
    )
    for name in overrides:
        if name not in GLOBAL_AGENT_NAMES:
            raise ConfigError(
                f"agents.allow_override: unknown agent `{name}` "
                f"(allowed: {', '.join(sorted(GLOBAL_AGENT_NAMES))})"
            )
    return tuple(dict.fromkeys(overrides))


def parse_init(table: object) -> tuple[str, ...]:
    """Validate the [init] table; return the rule seeds `cli.py init` must skip."""
    init = _table(table, "init")
    _check_keys(init, INIT_KEYS, "init")
    raw = init.get("skip_templates", [])
    items = cast(list[object], raw) if isinstance(raw, list) else None
    if items is None or not all(isinstance(item, str) for item in items):
        raise ConfigError("[init] skip_templates must be a list of strings")
    names = cast(list[str], items)
    for name in names:
        if name not in INIT_TEMPLATE_NAMES:
            raise ConfigError(
                f"[init] skip_templates: unknown template `{name}` "
                f"(allowed: {', '.join(INIT_TEMPLATE_NAMES)})"
            )
    return tuple(dict.fromkeys(names))


def agent_overrides(root: Path) -> tuple[str, ...]:
    """Read [agents].allow_override leniently from the active config under `root`."""
    target = resolve_config_path(root)
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return ()
    agents = data.get("agents")
    if not isinstance(agents, dict):
        return ()
    raw = cast(dict[str, object], agents).get("allow_override")
    if not isinstance(raw, list):
        return ()
    return tuple(item for item in cast(list[object], raw) if isinstance(item, str))


def _parse_contract_paths(value: object, where: str) -> tuple[str, ...]:
    items = _str_list(value, where, allow_empty=True)
    cleaned: list[str] = []
    for index, raw in enumerate(items):
        item_where = f"{where}[{index}]"
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ConfigError(
                f"{item_where}: contract path `{raw!r}` must not contain control characters"
            )
        if "\\" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
            raise ConfigError(
                f"{item_where}: contract path `{raw}` must be a relative POSIX path "
                "under `contracts/` or `schemas/`"
            )
        parts = raw.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ConfigError(
                f"{item_where}: contract path `{raw}` must not contain empty, `.` or `..` segments"
            )
        if not raw.startswith(CONTRACT_PREFIXES):
            raise ConfigError(
                f"{item_where}: contract path `{raw}` must start with `contracts/` or `schemas/`"
            )
        if raw not in cleaned:
            cleaned.append(raw)
    return tuple(cleaned)


def _parse_ecosystem(value: object) -> EcosystemSettings:
    if value is None:
        return EcosystemSettings()
    table = _table(value, "ecosystem")
    _check_keys(table, ECOSYSTEM_KEYS, "ecosystem")
    if not table:
        return EcosystemSettings()

    name = ""
    if "name" in table:
        name = _str(table["name"], "ecosystem.name")
        if PACK_ITEM_RE.fullmatch(name) is None:
            raise ConfigError(
                f"ecosystem.name: invalid identifier `{name}` (expected lowercase kebab-case)"
            )

    control_repo = ""
    if "control_repo" in table:
        control_repo = _str(table["control_repo"], "ecosystem.control_repo")
        if PACK_ITEM_RE.fullmatch(control_repo) is None:
            raise ConfigError(
                f"ecosystem.control_repo: invalid identifier `{control_repo}` "
                "(expected lowercase kebab-case)"
            )

    peers = _kebab_list(table.get("peers", []), "ecosystem.peers")
    contracts = _parse_contract_paths(table.get("contracts", []), "ecosystem.contracts")
    owned_edges = _kebab_list(table.get("owned_edges", []), "ecosystem.owned_edges")
    consumed_edges = _kebab_list(table.get("consumed_edges", []), "ecosystem.consumed_edges")
    communicates_with = _kebab_list(
        table.get("communicates_with", []), "ecosystem.communicates_with"
    )
    conformance_profiles = _kebab_list(
        table.get("conformance_profiles", []), "ecosystem.conformance_profiles"
    )

    overlap = sorted(set(owned_edges) & set(consumed_edges))
    if overlap:
        raise ConfigError(
            "ecosystem.owned_edges and ecosystem.consumed_edges must be disjoint; "
            f"overlapping edge(s): {', '.join(overlap)}"
        )

    role = ""
    if "role" in table:
        role = _str(table["role"], "ecosystem.role")
        if role not in ECOSYSTEM_ROLES:
            raise ConfigError(
                f"ecosystem.role must be one of {', '.join(ECOSYSTEM_ROLES)}; got `{role}`"
            )
    else:
        raise ConfigError("ecosystem.role is required when [ecosystem] declares configuration keys")

    return EcosystemSettings(
        name=name,
        role=role,
        peers=peers,
        contracts=contracts,
        control_repo=control_repo,
        owned_edges=owned_edges,
        consumed_edges=consumed_edges,
        communicates_with=communicates_with,
        conformance_profiles=conformance_profiles,
    )


def parse(data: dict[str, object], *, config_label: str = "harness.toml") -> HarnessConfig:
    _check_keys(data, TOP_LEVEL_KEYS, config_label)
    project = _table(data.get("project", {}), "project")
    _check_keys(project, PROJECT_KEYS, "project")
    secrets = _table(data.get("secrets", {}), "secrets")
    _check_keys(secrets, SECRETS_KEYS, "secrets")
    agents_table = data.get("agents")
    agents_allow_override = _parse_agents(agents_table) if agents_table is not None else ()
    init_table = data.get("init")
    init_skip_templates = parse_init(init_table) if init_table is not None else ()
    raw_gates = data.get("gates", [])
    if not isinstance(raw_gates, list):
        raise ConfigError("gates must be an array of tables ([[gates]])")
    gates = tuple(_parse_gate(raw, i) for i, raw in enumerate(cast(list[object], raw_gates)))
    seen: set[str] = set()
    for gate in gates:
        if gate.name in seen:
            raise ConfigError(f"duplicate gate name `{gate.name}`")
        seen.add(gate.name)
    return HarnessConfig(
        project_name=_str(project.get("name", "unnamed-project"), "project.name"),
        profile=_parse_profile(project.get("profile")),
        packs=_parse_packs(data.get("packs", {})),
        skills=_parse_skills(data.get("skills", {})),
        exempt_paths=_str_list(
            secrets.get("exempt_paths", []), "secrets.exempt_paths", allow_empty=True
        ),
        safe_values=_str_list(
            secrets.get("safe_values", []), "secrets.safe_values", allow_empty=True
        ),
        safe_value_patterns=_parse_safe_value_patterns(secrets.get("safe_value_patterns", [])),
        extra_patterns=_parse_patterns(secrets.get("extra_patterns", [])),
        gates=gates,
        untrusted=_parse_scan(data.get("untrusted", {}), "untrusted"),
        code_risks=_parse_scan(data.get("code_risks", {}), "code_risks"),
        comments=_parse_scan(data.get("comments", {}), "comments"),
        determinism=_parse_scan(data.get("determinism", {}), "determinism"),
        controls=_parse_controls(data.get("controls", {}), "controls"),
        agents_allow_override=agents_allow_override,
        init_skip_templates=init_skip_templates,
        ecosystem=_parse_ecosystem(data.get("ecosystem")),
    )


def _read(target: Path) -> dict[str, object]:
    try:
        # utf-8-sig removes BOM potentially added by Windows editors or PowerShell.
        return tomllib.loads(target.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{target.as_posix()} is not valid TOML: {exc}") from exc


def _union(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    return first + tuple(name for name in second if name not in first)


def merge(
    core: HarnessConfig, project: HarnessConfig, *, layout: Layout = SOURCE_LAYOUT
) -> HarnessConfig:
    """Core gates first; a project may add gates and controls, never shadow or drop core ones."""
    core_label = layout.core_rel.as_posix()
    cfg_label = layout.config_rel.as_posix()
    core_names = {gate.name for gate in core.gates}
    for gate in core.gates:
        if gate.group != "core":
            raise ConfigError(f"{core_label}: gate `{gate.name}` must be in group `core`")
    for gate in project.gates:
        if gate.name in core_names:
            raise ConfigError(
                f"{cfg_label}: gate `{gate.name}` is a core gate defined in {core_label}; "
                "a project cannot redefine it (pick another name)"
            )
        if gate.group == "core":
            raise ConfigError(
                f"{cfg_label}: gate `{gate.name}` uses group `core`, which only "
                f"{core_label} may declare; use `stack` (or `harness`)"
            )
    controls = ControlsBaseline(
        required_gates=_union(core.controls.required_gates, project.controls.required_gates),
        required_guards=_union(core.controls.required_guards, project.controls.required_guards),
    )
    return replace(
        project,
        gates=core.gates + project.gates,
        controls=controls,
        core_required_gates=core.controls.required_gates,
    )


def _parse_pack_hook(raw: object, where: str) -> PackHook:
    table = _table(raw, where)
    _check_keys(table, PACK_HOOK_KEYS, where)
    event = _str(table.get("event"), f"{where}.event")
    if event not in PACK_HOOK_EVENTS:
        raise ConfigError(f"{where}.event must be one of {', '.join(PACK_HOOK_EVENTS)}")
    command = _str(table.get("command"), f"{where}.command")
    if '"' in command:
        raise ConfigError(
            f"{where}.command must not contain double quotes (OpenBot escapes them, ADR-0004)"
        )
    timeout = table.get("timeout", DEFAULT_HOOK_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ConfigError(f"{where}.timeout must be a positive integer (seconds)")
    matcher = table.get("matcher", "")
    if not isinstance(matcher, str):
        raise ConfigError(f"{where}.matcher must be a string")
    return PackHook(event=event, command=command, timeout=timeout, matcher=matcher)


def _parse_pack_items(
    meta: dict[str, object],
    field: str,
    where: str,
    root: Path,
    *,
    has_plugin: bool,
) -> tuple[str, ...]:
    raw_items = _str_list(meta.get(field, []), f"{where} [pack].{field}", allow_empty=True)
    items = tuple(dict.fromkeys(raw_items))
    kind = field[:-1]
    for item in items:
        if PACK_ITEM_RE.fullmatch(item) is None:
            raise ConfigError(
                f"{where}: invalid {kind} identifier `{item}` (expected lowercase kebab-case)"
            )
        if has_plugin:
            target = (
                root / "plugin" / "skills" / item / "SKILL.md"
                if field == "skills"
                else root / "plugin" / "agents" / f"{item}.md"
            )
            if not target.is_file():
                rel = target.relative_to(root).as_posix()
                raise ConfigError(f"{where}: {kind} `{item}` does not exist at {rel}")
    return items


def _parse_pack_recommended_mcps(
    meta: dict[str, object],
    where: str,
    root: Path,
    *,
    layout: Layout | None = None,
) -> tuple[str, ...]:
    if "recommended_mcps" not in meta:
        return ()
    raw_items = _str_list(
        meta["recommended_mcps"], f"{where} [pack].recommended_mcps", allow_empty=True
    )
    items = tuple(dict.fromkeys(raw_items))
    for item in items:
        if PACK_ITEM_RE.fullmatch(item) is None:
            raise ConfigError(
                f"{where}: invalid recommended_mcps identifier `{item}` "
                "(expected lowercase kebab-case)"
            )
    active_layout = detect_layout(root) if layout is None else layout
    if (root / active_layout.mcp_catalog_rel).is_file():
        import mcp_catalog

        try:
            known_ids = frozenset(
                entry.id
                for entry in mcp_catalog.load_mcp_catalog(root, layout=active_layout).servers
            )
        except mcp_catalog.McpCatalogError as exc:
            raise ConfigError(f"{where}: cannot validate recommended_mcps ({exc})") from exc
        for item in items:
            if item not in known_ids:
                raise ConfigError(
                    f"{where}: unknown MCP `{item}` in `recommended_mcps` "
                    f"(not declared in {active_layout.mcp_catalog_rel.as_posix()})"
                )
    return items


def load_pack(root: Path, name: str, *, layout: Layout | None = None) -> Pack:
    """Read `<packs_rel>/<name>/pack.toml` under `root`; every pack gate must be `stack`."""
    if name not in SUPPORTED_PACKS:
        raise ConfigError(
            f"unsupported pack `{name}` (supported: {', '.join(sorted(SUPPORTED_PACKS))})"
        )
    active_layout = detect_layout(root) if layout is None else layout
    pack_dir = root / active_layout.packs_rel / name
    manifest = pack_dir / PACK_FILE
    where = f"{active_layout.packs_rel.as_posix()}/{name}/{PACK_FILE}"
    if not manifest.is_file():
        cli_rel = (active_layout.runtime_rel / "cli.py").as_posix()
        raise ConfigError(
            f"{where} does not exist; the pack `{name}` is enabled in "
            f"{active_layout.config_rel.as_posix()} "
            f"but not installed (run `python {cli_rel} init --packs {name}`)"
        )
    data = _read(manifest)
    _check_keys(data, PACK_TOP_KEYS, where)
    meta = _table(data.get("pack", {}), f"{where} [pack]")
    _check_keys(meta, PACK_META_KEYS, f"{where} [pack]")
    declared = _str(meta.get("name"), f"{where} [pack].name")
    if declared != name:
        raise ConfigError(f"{where}: [pack].name `{declared}` must equal the folder `{name}`")
    description = _str(meta.get("description"), f"{where} [pack].description")
    has_plugin = (root / "plugin" / "plugin.json").is_file()
    rules = _str_list(meta.get("rules", []), f"{where} [pack].rules", allow_empty=True)
    for rule in rules:
        rule_path = (pack_dir / rule).resolve()
        try:
            rule_path.relative_to(pack_dir.resolve())
        except ValueError as exc:
            raise ConfigError(f"{where}: rule `{rule}` escapes the pack folder") from exc
        if has_plugin and not rule_path.is_file():
            raise ConfigError(f"{where}: rule `{rule}` does not exist")
    skills = _parse_pack_items(meta, "skills", where, root, has_plugin=has_plugin)
    agents = _parse_pack_items(meta, "agents", where, root, has_plugin=has_plugin)
    recommended_mcps = _parse_pack_recommended_mcps(meta, where, root, layout=active_layout)
    gates_cfg = parse({"gates": data.get("gates", [])})
    for gate in gates_cfg.gates:
        if gate.group != "stack":
            raise ConfigError(f'{where}: gate `{gate.name}` must use group = "stack"')
    raw_hooks = data.get("hooks", [])
    if not isinstance(raw_hooks, list):
        raise ConfigError(f"{where}: hooks must be an array of tables ([[hooks]])")
    hooks = tuple(
        _parse_pack_hook(raw, f"{where} hooks[{index}]")
        for index, raw in enumerate(cast(list[object], raw_hooks))
    )
    return Pack(
        name=name,
        description=description,
        root=pack_dir,
        rules=rules,
        skills=skills,
        agents=agents,
        gates=gates_cfg.gates,
        hooks=hooks,
        recommended_mcps=recommended_mcps,
    )


def merge_packs(
    cfg: HarnessConfig, packs: tuple[Pack, ...], *, layout: Layout = SOURCE_LAYOUT
) -> HarnessConfig:
    """Insert enabled pack gates after the core gates; names must stay unique."""
    if not packs:
        return cfg
    core_count = sum(1 for gate in cfg.gates if gate.group == "core")
    core, project = cfg.gates[:core_count], cfg.gates[core_count:]
    seen = {
        gate.name: f"{layout.core_rel.as_posix()} or {layout.config_rel.as_posix()}"
        for gate in cfg.gates
    }
    pack_gates: list[Gate] = []
    for pack in packs:
        for gate in pack.gates:
            if gate.name in seen:
                raise ConfigError(
                    f"pack `{pack.name}`: gate `{gate.name}` already defined in {seen[gate.name]}"
                )
            seen[gate.name] = f"pack `{pack.name}`"
            pack_gates.append(gate)
    return replace(cfg, gates=core + tuple(pack_gates) + project)


def load(path: Path | None = None, *, harness_root: Path | None = None) -> HarnessConfig:
    """Load config merged over core.toml and the enabled packs next to it.

    When `harness_root` is provided (external mode), `core.toml` and `packs/`
    fall back to `harness_root` if they are not present next to `target`.
    """
    target = resolve_config_path(REPO_ROOT) if path is None else path
    if not target.is_file():
        raise ConfigError(f"{target.as_posix()} does not exist")
    is_dotdir_cfg = target.parent.name == ".harness" and target.name == "config.toml"
    config_root = target.parent.parent if is_dotdir_cfg else target.parent
    local_layout = DOTDIR_LAYOUT if is_dotdir_cfg else detect_layout(config_root)
    core_path = config_root / local_layout.core_rel
    harness_layout = detect_layout(harness_root) if harness_root is not None else None
    if not core_path.is_file() and harness_root is not None and harness_layout is not None:
        fallback_core = harness_root / harness_layout.core_rel
        if fallback_core.is_file():
            core_path = fallback_core
    if not core_path.is_file():
        raise ConfigError(
            f"{core_path.as_posix()} does not exist; it holds the core gates and the controls "
            "baseline (ADR-0011). Restore it from the harness."
        )
    core_data = _read(core_path)
    core_label = local_layout.core_rel.as_posix()
    for key in core_data:
        if key not in CORE_KEYS:
            raise ConfigError(f"{core_label}: unknown key `{key}` (allowed: controls, gates)")
    merged = merge(
        parse(core_data, config_label=core_label),
        parse(_read(target), config_label=local_layout.config_rel.as_posix()),
        layout=local_layout,
    )
    packs_list: list[Pack] = []
    for name in merged.packs:
        if (
            (config_root / local_layout.packs_rel / name / PACK_FILE).is_file()
            or harness_root is None
            or harness_layout is None
        ):
            packs_list.append(load_pack(config_root, name, layout=local_layout))
        else:
            packs_list.append(load_pack(harness_root, name, layout=harness_layout))
    return merge_packs(merged, tuple(packs_list), layout=local_layout)


def _parse_catalog_profiles(raw_profiles: dict[str, object], where: str) -> dict[int, ProfileEntry]:
    profiles: dict[int, ProfileEntry] = {}
    for raw_level, raw_entry in raw_profiles.items():
        if raw_level not in ("1", "2", "3"):
            raise ConfigError(
                f"{where} [profiles]: invalid profile level `{raw_level}` (expected 1, 2 or 3)"
            )
        level = int(raw_level)
        entry_where = f"{where} [profiles.{raw_level}]"
        entry = _table(raw_entry, entry_where)
        _check_keys(entry, CATALOG_PROFILE_KEYS, entry_where)
        profiles[level] = ProfileEntry(
            level=level,
            name=_str(entry.get("name"), f"{entry_where}.name"),
            description=_str(entry.get("description"), f"{entry_where}.description"),
            skills=_kebab_list(entry.get("skills", []), f"{entry_where}.skills"),
        )
    return profiles


def _parse_catalog_packs(raw_packs: dict[str, object], where: str) -> dict[str, CatalogPackEntry]:
    packs: dict[str, CatalogPackEntry] = {}
    for pack_name, raw_pack in raw_packs.items():
        if PACK_ITEM_RE.fullmatch(pack_name) is None:
            raise ConfigError(
                f"{where} [packs]: invalid pack identifier `{pack_name}` "
                "(expected lowercase kebab-case)"
            )
        pack_where = f"{where} [packs.{pack_name}]"
        pack_table = _table(raw_pack, pack_where)
        _check_keys(pack_table, CATALOG_PACK_KEYS, pack_where)
        packs[pack_name] = CatalogPackEntry(
            name=pack_name,
            category=_str(pack_table.get("category"), f"{pack_where}.category"),
        )
    return packs


def _parse_catalog_skills(raw_skills: dict[str, object], where: str) -> dict[str, SkillEntry]:
    skills: dict[str, SkillEntry] = {}
    for slug, raw_skill in raw_skills.items():
        if PACK_ITEM_RE.fullmatch(slug) is None:
            raise ConfigError(
                f"{where} [skills]: invalid skill slug `{slug}` (expected lowercase kebab-case)"
            )
        skill_where = f"{where} [skills.{slug}]"
        skill_table = _table(raw_skill, skill_where)
        _check_keys(skill_table, CATALOG_SKILL_KEYS, skill_where)
        regime = _str(skill_table.get("regime"), f"{skill_where}.regime")
        if regime not in SKILL_REGIMES:
            raise ConfigError(
                f"{skill_where}.regime must be one of {', '.join(SKILL_REGIMES)}; got `{regime}`"
            )
        raw_min = skill_table.get("min_profile", 1)
        if (
            isinstance(raw_min, bool)
            or not isinstance(raw_min, int)
            or raw_min not in VALID_PROFILES
        ):
            raise ConfigError(f"{skill_where}.min_profile must be 1, 2 or 3")
        group = _str(skill_table["group"], f"{skill_where}.group") if "group" in skill_table else ""
        tags = _unique_str_list(skill_table.get("tags", []), f"{skill_where}.tags")
        detect_hints = _unique_str_list(
            skill_table.get("detect_hints", []), f"{skill_where}.detect_hints"
        )
        external_requirements = _unique_str_list(
            skill_table.get("external_requirements", []),
            f"{skill_where}.external_requirements",
        )
        skills[slug] = SkillEntry(
            name=slug,
            regime=regime,
            min_profile=raw_min,
            group=group,
            requires_skills=_kebab_list(
                skill_table.get("requires_skills", []), f"{skill_where}.requires_skills"
            ),
            composes_with=_kebab_list(
                skill_table.get("composes_with", []), f"{skill_where}.composes_with"
            ),
            tags=tags,
            detect_hints=detect_hints,
            external_requirements=external_requirements,
        )
    return skills


def load_catalog(root: Path = REPO_ROOT, *, layout: Layout | None = None) -> Catalog:
    """Read and validate harness/catalog.toml (or .harness/catalog.toml) under `root`."""
    active_layout = detect_layout(root) if layout is None else layout
    manifest = root / active_layout.catalog_rel
    if not manifest.is_file():
        raise ConfigError(f"{manifest.as_posix()} does not exist")
    data = _read(manifest)
    where = active_layout.catalog_rel.as_posix()
    _check_keys(data, CATALOG_TOP_KEYS, where)
    profiles = _parse_catalog_profiles(
        _table(data.get("profiles", {}), f"{where} [profiles]"), where
    )
    packs = _parse_catalog_packs(_table(data.get("packs", {}), f"{where} [packs]"), where)
    skills = _parse_catalog_skills(_table(data.get("skills", {}), f"{where} [skills]"), where)
    return Catalog(profiles=profiles, packs=packs, skills=skills)
