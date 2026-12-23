"""Project the local OpenBot harness kit into a target repository (stdlib only).

  python scripts/harness/cli.py init [--target PATH]
      [--packs python,node,web-ui,research-guard,data-engineering,bi-pbip,
               terraform,ai-engineering,github]
      [--dry-run] [--force]

Run it from the ai-harness source repository (or point `--target` at the project). It writes:
  kit-owned      .harness/runtime/*.py (excluding init.py and catalog.py),
                 .harness/core.toml, .harness/baseline.json, .harness/catalog.toml,
                 .agents/rules/{security,ai-security,behavior,testing}.md,
                 .agents/agents/<agent>.md, .agents/skills/<skill>/**,
                 .harness/packs/<pack>/** (without rules/) and pack assets under .agents/
  project-owned  AGENTS.md, .harness/config.toml, .github/workflows/harness-verify.yml,
                 .agents/rules/{anti-patterns,product,structure,tech}.md,
                 docs/adr/0000-template.md (profile != 1), docs/links.txt (research-guard only)

Project-owned files are created once and never overwritten (not even with `--force`), so a
re-run upgrades the kit without touching what the project wrote. Legacy consumers (`harness.toml`,
`scripts/harness/`, `harness/`) are safely migrated to `.harness/` with atomic writes before
removing allowlisted kit-owned legacy artifacts and empty legacy directories (`os.rmdir`).
The rule seeds named in `[init] skip_templates` of the target's `.harness/config.toml` (or
legacy `harness.toml`) are reported as skipped and never read, created or changed. A kit-owned
file that differs from the kit is a conflict: nothing is written unless `--force` is given.
The hooks file is merged: missing kit entries are added and every other entry is kept as is; a kit
entry that differs from the kit (or a retired pack group) is a conflict, and `--force` replaces
only the kit entries. An invalid hooks file stops the run before any write. The whole plan is
computed and validated before the first write, so an invalid request or a conflict writes
nothing; each file is then replaced atomically, but an OS error in the middle of the apply step
can leave earlier files written (re-run after fixing the cause). No CI propagation workflow,
lock file or GitHub App integration is ever generated (ADR-0012).

Exit code: 0 when the plan was applied (or is applicable, with `--dry-run`), 1 otherwise.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import catalog
import check_tamper
import config
import dialect
from config import Catalog, ConfigError, Pack

SOURCE_ROOT = config.REPO_ROOT
TARGET_LAYOUT = config.DOTDIR_LAYOUT
OMITTED_CONSUMER_SCRIPTS = frozenset({"init.py", "catalog.py"})
EXTRA_LEGACY_RUNTIME_SCRIPTS = frozenset({"init.py", "catalog.py", "dag_runner.py"})
TARGET_RUNTIME = TARGET_LAYOUT.runtime_rel.as_posix()
TARGET_CORE = TARGET_LAYOUT.core_rel.as_posix()
TARGET_CONFIG = TARGET_LAYOUT.config_rel.as_posix()
TARGET_BASELINE = TARGET_LAYOUT.baseline_rel.as_posix()
TARGET_CATALOG = TARGET_LAYOUT.catalog_rel.as_posix()
TARGET_MCP_CATALOG = TARGET_LAYOUT.mcp_catalog_rel.as_posix()
LEGACY_PBIP_BASELINE = "harness/pbip-sanity-baseline.json"
TARGET_PBIP_BASELINE = ".harness/pbip-sanity-baseline.json"
TARGET_PACKS = TARGET_LAYOUT.packs_rel.as_posix()
TEMPLATES = Path("harness") / "templates"
KIT_SCRIPTS = config.SOURCE_LAYOUT.runtime_rel
CORE_RULES = ("security.md", "ai-security.md", "behavior.md", "testing.md")
CORE_AGENTS = ("researcher", "planner", "implementer", "code-reviewer", "security-auditor")
CORE_SKILLS = (
    "spec-fast-track",
    "spec-driven",
    "review",
    "fix-bug",
    "write-tests",
    "git-worktree-flow",
)
HOOKS_TEMPLATE = "hooks.antigravity.json"
HARNESS_TEMPLATE = "harness.toml"
ADR_TEMPLATE = "docs/adr/0000-template.md"
PROJECT_TEMPLATES = (
    ("AGENTS.md", "AGENTS.md"),
    (".agents/rules/anti-patterns.md", "anti-patterns.md"),
    (".agents/rules/product.md", "product.md"),
    (".agents/rules/structure.md", "structure.md"),
    (".agents/rules/tech.md", "tech.md"),
    (".github/workflows/harness-verify.yml", "harness-verify.yml"),
)
# Project-owned seeds a pack needs in the target, as (destination, harness/templates/ file).
PACK_PROJECT_TEMPLATES: dict[str, tuple[tuple[str, str], ...]] = {
    "research-guard": (("docs/links.txt", "links.txt"),),
}
SKIPPED_PARTS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
SKIPPED_SUFFIXES = frozenset({".pyc", ".pyo"})
PROJECT_NAME_PLACEHOLDER = re.compile(r'(?m)^name = "projeto-sem-nome"$')
PACKS_PLACEHOLDER = re.compile(r"(?m)^enabled = \[\]$")
USAGE = (
    "usage: cli.py init [--target PATH] [--profile 1|2|3] "
    "[--packs python,node,web-ui,web-bff,research-guard,data-engineering,data-contracts,"
    "api-contracts,bi-pbip,terraform,azure-cloud,ai-engineering,github,chatbot-agents] "
    "[--skills CSV] [--exclude-skills CSV] [--sync-config] "
    "[--catalog | --recommend] [--json] [--dry-run] [--force]"
)
WRITE_STATUSES = frozenset({"create", "overwrite", "merge", "migrate"})
MUTATION_STATUSES = WRITE_STATUSES | frozenset({"remove"})
REPORT_STATUSES = (
    "create",
    "overwrite",
    "unchanged",
    "kept",
    "conflict",
    "merge",
    "migrate",
    "remove",
    "skipped",
)


class InitError(ValueError):
    """The requested projection is invalid or unsafe."""


@dataclass(frozen=True, slots=True)
class Options:
    target: Path
    packs: tuple[str, ...] = ()
    dry_run: bool = False
    force: bool = False
    profile: int | None = None
    skills: tuple[str, ...] = ()
    exclude_skills: tuple[str, ...] = ()
    sync_config: bool = False
    show_catalog: bool = False
    recommend: bool = False
    as_json: bool = False
    packs_explicit: bool = False
    profile_explicit: bool = False
    skills_explicit: bool = False


@dataclass(frozen=True, slots=True)
class Action:
    path: str  # POSIX path relative to the target
    status: str  # create|overwrite|unchanged|kept|conflict|merge|migrate|remove|skipped
    data: bytes


@dataclass(frozen=True, slots=True)
class _ResolvedSelection:
    profile: int | None
    packs: tuple[str, ...]
    loaded_packs: tuple[Pack, ...]
    config_skills: tuple[str, ...]
    extra_skills: tuple[str, ...]
    exclude_set: frozenset[str]


def _parse_skill_csv(value: str, flag: str) -> tuple[str, ...]:
    names = [name.strip() for name in value.split(",") if name.strip()]
    if not names:
        raise InitError(f"{flag} needs at least one skill identifier")
    for name in names:
        if config.PACK_ITEM_RE.fullmatch(name) is None:
            raise InitError(f"{flag}: invalid skill identifier `{name}` (expected kebab-case)")
    return tuple(dict.fromkeys(names))


def parse_args(argv: Sequence[str], cwd: Path) -> Options:
    """Manual parsing on purpose: usage errors must exit 1, not argparse's 2."""
    target = cwd
    packs: tuple[str, ...] = ()
    dry_run = force = sync_config = show_catalog = recommend = as_json = False
    packs_explicit = profile_explicit = skills_explicit = False
    profile: int | None = None
    skills: tuple[str, ...] = ()
    exclude_skills: tuple[str, ...] = ()
    args = list(argv)
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ("--target", "--packs", "--profile", "--skills", "--exclude-skills"):
            if index + 1 >= len(args) or args[index + 1].startswith("--"):
                raise InitError(f"{arg} needs a value")
            value = args[index + 1]
            index += 2
            if arg == "--target":
                candidate = Path(value)
                target = candidate if candidate.is_absolute() else cwd / candidate
            elif arg == "--packs":
                names = [name.strip() for name in value.split(",") if name.strip()]
                packs = () if names == ["none"] else tuple(dict.fromkeys(names))
                packs_explicit = True
            elif arg == "--profile":
                if value not in ("1", "2", "3"):
                    raise InitError(f"--profile must be 1, 2 or 3; got `{value}`")
                profile = int(value)
                profile_explicit = True
            elif arg == "--skills":
                skills = () if value.strip() == "none" else _parse_skill_csv(value, "--skills")
                skills_explicit = True
            else:
                exclude_skills = _parse_skill_csv(value, "--exclude-skills")
            continue
        if arg == "--dry-run":
            dry_run = True
        elif arg == "--force":
            force = True
        elif arg == "--sync-config":
            sync_config = True
        elif arg == "--catalog":
            show_catalog = True
        elif arg == "--recommend":
            recommend = True
        elif arg == "--json":
            as_json = True
        else:
            raise InitError(f"unknown argument `{arg}`")
        index += 1
    if show_catalog and recommend:
        raise InitError("--catalog and --recommend are mutually exclusive")
    if (show_catalog or recommend) and (
        force
        or sync_config
        or dry_run
        or packs_explicit
        or profile_explicit
        or skills_explicit
        or bool(exclude_skills)
    ):
        raise InitError(
            "--catalog and --recommend cannot be combined with write or selection flags"
        )
    if as_json and not (show_catalog or recommend):
        raise InitError("--json is only valid with --catalog or --recommend")
    for name in packs:
        if name not in config.SUPPORTED_PACKS:
            supported = ", ".join(sorted(config.SUPPORTED_PACKS))
            raise InitError(f"unsupported pack `{name}` (supported: {supported})")
    return Options(
        target=target,
        packs=packs,
        dry_run=dry_run,
        force=force,
        profile=profile,
        skills=skills,
        exclude_skills=exclude_skills,
        sync_config=sync_config,
        show_catalog=show_catalog,
        recommend=recommend,
        as_json=as_json,
        packs_explicit=packs_explicit,
        profile_explicit=profile_explicit,
        skills_explicit=skills_explicit,
    )


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def check_target(source: Path, target: Path) -> Path:
    """Resolve the target and refuse the kit itself and the global OpenBot config."""
    resolved = target.resolve()
    if not resolved.is_dir():
        raise InitError(f"target `{target}` is not an existing directory")
    if resolved == source.resolve() or _is_within(resolved, source.resolve()):
        raise InitError(
            "refusing to project the kit onto its own source repository (or a folder inside "
            "it); pass `--target <project repository>`"
        )
    gemini = (Path.home() / ".gemini").resolve()
    if resolved == gemini or _is_within(resolved, gemini):
        wt_root = (Path.home() / ".gemini" / "antigravity" / "worktrees").resolve()
        is_antigravity_worktree = (
            _is_within(resolved, wt_root) and resolved != wt_root and (resolved / ".git").exists()
        )
        if not is_antigravity_worktree:
            raise InitError(
                "refusing to write under `~/.gemini/`: the global OpenBot configuration is "
                "installed by the human (Stage 4), never by `cli.py init`"
            )
    return resolved


def _ensure_safe_source(path: Path, root: Path | None = None, *, allow_dir: bool = False) -> Path:
    """Reject symlinks and paths that resolve outside `root` (OWASP A01 / ASI02)."""
    if path.is_symlink() or os.path.islink(path):
        raise InitError(f"kit source `{path.as_posix()}` is a symlink; refusing to read")
    if root is not None:
        resolved_root = root.resolve()
        try:
            path.resolve().relative_to(resolved_root)
        except ValueError as exc:
            raise InitError(
                f"kit source `{path.as_posix()}` resolves outside `{root.as_posix()}`; "
                "refusing to read"
            ) from exc
    if not allow_dir and not path.is_file():
        raise InitError(f"kit file `{path.as_posix()}` is missing or not a file")
    return path


def _read_bytes(path: Path, root: Path | None = None) -> bytes:
    _ensure_safe_source(path, root)
    try:
        return path.read_bytes()
    except OSError as exc:
        raise InitError(f"kit file `{path.as_posix()}` cannot be read ({exc})") from exc


def _tree(folder: Path, root: Path | None = None) -> Iterator[Path]:
    base_root = folder if root is None else root
    _ensure_safe_source(folder, base_root, allow_dir=True)
    if not folder.is_dir():
        raise InitError(f"kit directory `{folder.as_posix()}` is missing or not a directory")
    for dirpath, dirnames, filenames in os.walk(folder):
        current = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIPPED_PARTS)
        for dirname in dirnames:
            _ensure_safe_source(current / dirname, base_root, allow_dir=True)
        for name in sorted(filenames):
            path = current / name
            if path.suffix not in SKIPPED_SUFFIXES:
                _ensure_safe_source(path, base_root)
                yield path


_PACKS_REF_RE = re.compile(r"(?<![.\w])harness/packs/")
_RUNTIME_REF_RE = re.compile(r"(?<![.\w])scripts/harness/")
_MD_PREFIX = r"(?<![.\w/:])"
_MD_RUNTIME_RE = re.compile(rf"{_MD_PREFIX}scripts/harness/(?!cli\.py\s+init\b)")
_MD_PACKS_RE = re.compile(rf"{_MD_PREFIX}harness/packs/")
_MD_CORE_RE = re.compile(rf"{_MD_PREFIX}harness/core\.toml\b")
_MD_BASELINE_RE = re.compile(rf"{_MD_PREFIX}harness/baseline\.json\b")
_MD_CATALOG_RE = re.compile(rf"{_MD_PREFIX}harness/catalog\.toml\b")
_MD_MCP_CATALOG_RE = re.compile(rf"{_MD_PREFIX}harness/mcp-catalog\.toml\b")
_MD_PBIP_BASELINE_RE = re.compile(rf"{_MD_PREFIX}harness/pbip-sanity-baseline\.json\b")
_MD_CONFIG_RE = re.compile(rf"{_MD_PREFIX}harness\.toml\b")


def _rewrite_consumer_markdown(data: bytes, relative: str) -> bytes:
    """Rewrite kit-source paths to `.harness/` in installed consumer Markdown assets."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InitError(f"{relative} is not valid UTF-8 ({exc})") from exc
    is_adocao = relative.endswith("/harness-setup/resources/adocao.md")
    out_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        if is_adocao and line.startswith(("| I-03 |", "| I-10 |")):
            out_lines.append(line)
            continue
        rewritten = _MD_RUNTIME_RE.sub(f"{TARGET_RUNTIME}/", line)
        rewritten = _MD_PACKS_RE.sub(f"{TARGET_PACKS}/", rewritten)
        rewritten = _MD_CORE_RE.sub(TARGET_CORE, rewritten)
        rewritten = _MD_BASELINE_RE.sub(TARGET_BASELINE, rewritten)
        rewritten = _MD_CATALOG_RE.sub(TARGET_CATALOG, rewritten)
        rewritten = _MD_MCP_CATALOG_RE.sub(TARGET_MCP_CATALOG, rewritten)
        rewritten = _MD_PBIP_BASELINE_RE.sub(TARGET_PBIP_BASELINE, rewritten)
        lowered = rewritten.lower()
        preserve_legacy_cfg = TARGET_CONFIG in rewritten or (
            is_adocao and ("legado" in lowered or "ainda declarar" in lowered)
        )
        if not preserve_legacy_cfg:
            rewritten = _MD_CONFIG_RE.sub(TARGET_CONFIG, rewritten)
        out_lines.append(rewritten)
    return "".join(out_lines).encode("utf-8")


def _read_consumer_asset(path: Path, root: Path, dest: str) -> bytes:
    raw = _read_bytes(path, root)
    return _rewrite_consumer_markdown(raw, dest) if dest.endswith(".md") else raw


def _rewrite_core_toml(data: bytes) -> bytes:
    """Rewrite runtime script references in core.toml for `.harness/` and validate TOML."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InitError(f"{TARGET_CORE} is not valid UTF-8 ({exc})") from exc
    rewritten = _RUNTIME_REF_RE.sub(f"{TARGET_RUNTIME}/", text)
    try:
        parsed = tomllib.loads(rewritten)
    except tomllib.TOMLDecodeError as exc:
        raise InitError(f"rewritten {TARGET_CORE} is invalid ({exc})") from exc
    for key in parsed:
        if key not in config.CORE_KEYS:
            raise InitError(f"rewritten {TARGET_CORE} has unknown key `{key}`")
    try:
        config.parse(parsed, config_label=TARGET_CORE)
    except ConfigError as exc:
        raise InitError(f"rewritten {TARGET_CORE} is invalid ({exc})") from exc
    return rewritten.encode("utf-8")


def _rewrite_pack_toml(data: bytes, pack_name: str) -> bytes:
    """Rewrite pack/runtime path references in pack.toml for `.harness/` and validate TOML."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InitError(f"pack `{pack_name}` manifest is not valid UTF-8 ({exc})") from exc
    rewritten = _PACKS_REF_RE.sub(f"{TARGET_PACKS}/", text)
    rewritten = _RUNTIME_REF_RE.sub(f"{TARGET_RUNTIME}/", rewritten)
    where = f"{TARGET_PACKS}/{pack_name}/{config.PACK_FILE}"
    try:
        parsed = tomllib.loads(rewritten)
    except tomllib.TOMLDecodeError as exc:
        raise InitError(f"rewritten {where} is invalid ({exc})") from exc
    unknown = set(parsed) - config.PACK_TOP_KEYS
    if unknown:
        raise InitError(f"rewritten {where} has unknown keys: {', '.join(sorted(unknown))}")
    try:
        config.parse({"gates": parsed.get("gates", [])}, config_label=where)
    except ConfigError as exc:
        raise InitError(f"rewritten {where} is invalid ({exc})") from exc
    return rewritten.encode("utf-8")


def kit_files(source: Path) -> Iterator[tuple[str, bytes]]:
    """Kit-owned runtime: .harness/runtime/*.py, .harness/core.toml, catalog, Core Bundle."""
    scripts = sorted((source / KIT_SCRIPTS).glob("*.py"))
    if not scripts:
        raise InitError(f"kit source `{source.as_posix()}` has no {KIT_SCRIPTS.as_posix()}/")
    for path in scripts:
        if path.name in OMITTED_CONSUMER_SCRIPTS:
            continue
        yield f"{TARGET_RUNTIME}/{path.name}", _read_bytes(path, source)
    yield (
        TARGET_CORE,
        _rewrite_core_toml(_read_bytes(source / config.CORE_RELATIVE, source)),
    )
    catalog_path = source / config.CATALOG_RELATIVE
    if catalog_path.is_file() or catalog_path.is_symlink():
        yield TARGET_CATALOG, _read_bytes(catalog_path, source)
    mcp_catalog_path = source / config.SOURCE_LAYOUT.mcp_catalog_rel
    if mcp_catalog_path.is_file() or mcp_catalog_path.is_symlink():
        yield TARGET_MCP_CATALOG, _read_bytes(mcp_catalog_path, source)

    plugin_root = source / "plugin"
    _ensure_safe_source(plugin_root, source, allow_dir=True)
    if not plugin_root.is_dir():
        raise InitError(f"kit source `{source.as_posix()}` has no plugin/ directory")
    for rule in CORE_RULES:
        dest = f".agents/rules/{rule}"
        yield dest, _read_consumer_asset(plugin_root / "rules" / rule, plugin_root, dest)
    for agent in CORE_AGENTS:
        dest = f".agents/agents/{agent}.md"
        yield dest, _read_consumer_asset(plugin_root / "agents" / f"{agent}.md", plugin_root, dest)
    for skill in CORE_SKILLS:
        skill_root = plugin_root / "skills" / skill
        for path in _tree(skill_root, root=plugin_root):
            relative = path.relative_to(skill_root).as_posix()
            dest = f".agents/skills/{skill}/{relative}"
            yield dest, _read_consumer_asset(path, plugin_root, dest)


def load_packs(source: Path, names: Sequence[str]) -> tuple[Pack, ...]:
    try:
        return tuple(config.load_pack(source, name, layout=config.SOURCE_LAYOUT) for name in names)
    except ConfigError as exc:
        raise InitError(f"kit pack is invalid: {exc}") from exc


def pack_files(source: Path, pack: Pack) -> Iterator[tuple[str, bytes]]:
    for path in _tree(pack.root, root=pack.root):
        rel_in_pack = path.relative_to(pack.root).as_posix()
        if rel_in_pack == "rules" or rel_in_pack.startswith("rules/"):
            continue
        raw = _read_bytes(path, pack.root)
        data = _rewrite_pack_toml(raw, pack.name) if rel_in_pack == config.PACK_FILE else raw
        yield f"{TARGET_PACKS}/{pack.name}/{rel_in_pack}", data
    for rule in pack.rules:
        dest = f".agents/rules/{Path(rule).name}"
        yield dest, _read_consumer_asset(pack.root / rule, pack.root, dest)
    if not (pack.skills or pack.agents):
        return
    plugin_root = source / "plugin"
    _ensure_safe_source(plugin_root, source, allow_dir=True)
    if not plugin_root.is_dir():
        raise InitError(f"kit source `{source.as_posix()}` has no plugin/ directory")
    for skill in pack.skills:
        skill_root = plugin_root / "skills" / skill
        for path in _tree(skill_root, root=plugin_root):
            relative = path.relative_to(skill_root).as_posix()
            dest = f".agents/skills/{skill}/{relative}"
            yield dest, _read_consumer_asset(path, plugin_root, dest)
    for agent in pack.agents:
        dest = f".agents/agents/{agent}.md"
        yield dest, _read_consumer_asset(plugin_root / "agents" / f"{agent}.md", plugin_root, dest)


def _agent_dir() -> str:
    return Path(PROJECT_TEMPLATES[1][0]).parts[0]


def extra_skill_files(source: Path, skills: Sequence[str]) -> Iterator[tuple[str, bytes]]:
    if not skills:
        return
    plugin_root = source / "plugin"
    _ensure_safe_source(plugin_root, source, allow_dir=True)
    if not plugin_root.is_dir():
        raise InitError(f"kit source `{source.as_posix()}` has no plugin/ directory")
    agent_dir = _agent_dir()
    for skill in skills:
        skill_root = plugin_root / "skills" / skill
        for path in _tree(skill_root, root=plugin_root):
            relative = path.relative_to(skill_root).as_posix()
            dest = f"{agent_dir}/skills/{skill}/{relative}"
            yield dest, _read_consumer_asset(path, plugin_root, dest)


def render_hooks(source: Path, packs: Sequence[Pack]) -> bytes:
    """The hooks template rewritten for `.harness/`, plus the hooks of every pack declaring them."""
    template = _read_bytes(source / TEMPLATES / HOOKS_TEMPLATE)
    try:
        loaded: object = json.loads(template.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InitError(f"{HOOKS_TEMPLATE} template is not valid JSON ({exc})") from exc
    if not isinstance(loaded, dict):
        raise InitError(f"{HOOKS_TEMPLATE} template must be a JSON object")
    data = dialect.rewrite_doc_for_layout(cast(dict[str, object], loaded), TARGET_LAYOUT)
    with_hooks = [pack for pack in packs if pack.hooks]
    if with_hooks:
        try:
            dialect.add_pack_hooks(data, with_hooks, layout=TARGET_LAYOUT)
        except dialect.HooksFileError as exc:
            raise InitError(f"{HOOKS_TEMPLATE} template is invalid ({exc})") from exc
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def project_name(target: Path) -> str:
    name = re.sub(r"[^\w.-]+", "-", target.name).strip("-.")
    return name or "projeto"


def _toml_array(values: Sequence[str]) -> str:
    return "[" + ", ".join(json.dumps(item) for item in values) + "]"


def render_harness_toml(
    source: Path,
    name: str,
    packs: Sequence[str],
    *,
    profile: int | None = None,
    skills: Sequence[str] = (),
) -> bytes:
    """Fill the project name and the enabled packs into the clean harness.toml template."""
    # A CRLF checkout hides the `$`-anchored placeholders from the regex (ADR-0021).
    text = _read_bytes(source / TEMPLATES / HARNESS_TEMPLATE).decode("utf-8-sig")
    text = text.replace("\r\n", "\n")
    if not PROJECT_NAME_PLACEHOLDER.search(text) or not PACKS_PLACEHOLDER.search(text):
        raise InitError(
            f"{HARNESS_TEMPLATE} template lost its `name`/`enabled` placeholders; restore "
            "harness/templates/harness.toml"
        )
    name_block = f"name = {json.dumps(name)}"
    if profile is not None:
        name_block = f"{name_block}\nprofile = {profile}"
    text = PROJECT_NAME_PLACEHOLDER.sub(name_block, text, count=1)
    enabled_block = f"enabled = {_toml_array(packs)}"
    if skills:
        enabled_block = f"{enabled_block}\n\n[skills]\nenabled = {_toml_array(skills)}"
    text = PACKS_PLACEHOLDER.sub(enabled_block, text, count=1)
    try:
        config.parse(tomllib.loads(text))
    except (tomllib.TOMLDecodeError, ConfigError) as exc:
        raise InitError(f"rendered harness.toml is invalid ({exc})") from exc
    return text.encode("utf-8")


_SECTION_HEADER_RE = re.compile(r"^\s*\[\[?([A-Za-z0-9_.-]+)\]?\]\s*(?:#.*)?$")
_SINGLE_SECTION_RE = re.compile(r"^\s*\[([A-Za-z0-9_.-]+)\]\s*(?:#.*)?$")


def _section_bounds(lines: Sequence[str], section: str) -> tuple[int, int] | None:
    start: int | None = None
    for idx, line in enumerate(lines):
        if start is None:
            match = _SINGLE_SECTION_RE.match(line)
            if match is not None and match.group(1) == section:
                start = idx
        elif _SECTION_HEADER_RE.match(line) is not None:
            return start, idx
    return (start, len(lines)) if start is not None else None


def _value_span_end(lines: Sequence[str], start_idx: int) -> int:
    depth = 0
    in_string: str | None = None
    escaped = False
    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        for ch in line:
            if in_string is not None:
                if escaped:
                    escaped = False
                elif ch == "\\" and in_string == '"':
                    escaped = True
                elif ch == in_string:
                    in_string = None
            elif ch in ('"', "'"):
                in_string = ch
            elif ch == "#":
                break
            elif ch == "[":
                depth += 1
            elif ch == "]" and depth > 0:
                depth -= 1
        if depth <= 0 and idx >= start_idx:
            return idx
    return start_idx


def _upsert_section_key(
    lines: list[str],
    section: str,
    key: str,
    assignment: str,
    *,
    after_section: str | None = None,
) -> list[str]:
    bounds = _section_bounds(lines, section)
    key_re = re.compile(rf"^(\s*){re.escape(key)}\s*=")
    if bounds is not None:
        start, end = bounds
        for idx in range(start + 1, end):
            match = key_re.match(lines[idx])
            if match is not None:
                span_end = _value_span_end(lines, idx)
                indent = match.group(1)
                return [*lines[:idx], f"{indent}{assignment}", *lines[span_end + 1 :]]
        insert_at = start + 1
        if section == "project" and key == "profile":
            name_re = re.compile(r"^\s*name\s*=")
            for idx in range(start + 1, end):
                if name_re.match(lines[idx]) is not None:
                    insert_at = idx + 1
                    break
        else:
            for idx in range(end - 1, start, -1):
                stripped = lines[idx].strip()
                if stripped and not stripped.startswith("#"):
                    insert_at = idx + 1
                    break
        return [*lines[:insert_at], assignment, *lines[insert_at:]]

    block = [f"[{section}]", assignment]
    if after_section is not None:
        anchor_bounds = _section_bounds(lines, after_section)
        if anchor_bounds is not None:
            anchor_start, anchor_end = anchor_bounds
            insert_at = anchor_end
            while insert_at > anchor_start + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            return [*lines[:insert_at], "", *block, *lines[insert_at:]]
    if section == "project":
        return [*block, "", *lines] if lines else block
    if lines and lines[-1].strip():
        return [*lines, "", *block]
    return [*lines, *block]


def sync_harness_toml(
    existing_bytes: bytes,
    *,
    profile: int | None,
    packs: Sequence[str],
    skills: Sequence[str],
) -> bytes:
    """Update [project].profile, [packs].enabled and [skills].enabled preserving comments."""
    raw_text = existing_bytes.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in raw_text else "\n"
    normalized = raw_text.replace("\r\n", "\n")
    trailing_newline = normalized.endswith("\n")
    lines = normalized.splitlines()

    if profile is not None:
        lines = _upsert_section_key(lines, "project", "profile", f"profile = {profile}")
    lines = _upsert_section_key(
        lines,
        "packs",
        "enabled",
        f"enabled = {_toml_array(packs)}",
        after_section="project",
    )
    if skills or _section_bounds(lines, "skills") is not None:
        lines = _upsert_section_key(
            lines,
            "skills",
            "enabled",
            f"enabled = {_toml_array(skills)}",
            after_section="packs",
        )

    updated = "\n".join(lines)
    if trailing_newline or updated:
        updated += "\n"
    try:
        config.parse(tomllib.loads(updated))
    except (tomllib.TOMLDecodeError, ConfigError) as exc:
        raise InitError(f"synced harness.toml is invalid ({exc})") from exc
    if newline != "\n":
        updated = updated.replace("\n", newline)
    return updated.encode("utf-8")


_TEMPLATE_RUNTIME_RE = re.compile(r"(?<![.\w/])scripts/harness/")
_TEMPLATE_CORE_RE = re.compile(r"(?<![.\w/])harness/core\.toml\b")
_TEMPLATE_CONFIG_RE = re.compile(r"(?<![.\w/])harness\.toml\b")


def _render_project_template(data: bytes) -> bytes:
    text = data.decode("utf-8-sig")
    text = _TEMPLATE_RUNTIME_RE.sub(f"{TARGET_RUNTIME}/", text)
    text = _TEMPLATE_CORE_RE.sub(TARGET_CORE, text)
    text = _TEMPLATE_CONFIG_RE.sub(TARGET_CONFIG, text)
    return text.encode("utf-8")


def project_files(
    source: Path,
    target: Path,
    packs: Sequence[str],
    *,
    profile: int | None = None,
    skills: Sequence[str] = (),
) -> Iterator[tuple[str, bytes]]:
    for destination, template in PROJECT_TEMPLATES:
        yield destination, _render_project_template(_read_bytes(source / TEMPLATES / template))
    for pack in packs:
        for destination, template in PACK_PROJECT_TEMPLATES.get(pack, ()):
            yield destination, _read_bytes(source / TEMPLATES / template)
    yield (
        TARGET_CONFIG,
        render_harness_toml(source, project_name(target), packs, profile=profile, skills=skills),
    )
    if profile != 1:
        yield ADR_TEMPLATE, _read_bytes(source / ADR_TEMPLATE)


def _has_symlink_component(root: Path, relative: str) -> bool:
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink() or os.path.islink(current):
            return True
    return False


def _safe_target_config(target: Path) -> Path | None:
    resolved_target = target.resolve()
    for candidate_rel in (TARGET_CONFIG, "harness.toml"):
        if _has_symlink_component(target, candidate_rel):
            raise InitError(f"`{candidate_rel}` is a symlink; refusing to read")
        path = target / candidate_rel
        if not _is_within(path.resolve(), resolved_target):
            raise InitError(f"`{candidate_rel}` resolves outside the target; refusing to read")
        if path.is_file():
            return path
    return None


def skip_names(target: Path) -> frozenset[str]:
    """Rule seeds the target asks to skip: only [init] of its config is validated (D15)."""
    path = _safe_target_config(target)
    if path is None:
        return frozenset()
    label = path.relative_to(target).as_posix()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise InitError(f"{label} is not valid TOML ({exc})") from exc
    except OSError as exc:
        raise InitError(f"{label} cannot be read ({exc})") from exc
    table = data.get("init")
    if table is None:
        return frozenset()
    try:
        return frozenset(config.parse_init(table))
    except ConfigError as exc:
        raise InitError(str(exc)) from exc


def _status(target: Path, relative: str, data: bytes, *, kit_owned: bool, force: bool) -> str:
    path = target / relative
    if not _is_within(path.resolve(), target):
        raise InitError(f"`{relative}` resolves outside the target (symlink?); refusing to write")
    if not path.exists():
        return "create"
    if not path.is_file():
        raise InitError(f"`{relative}` exists in the target but is not a file")
    if path.read_bytes() == data:
        return "unchanged"
    if not kit_owned:
        return "kept"
    return "overwrite" if force else "conflict"


def _kit_multiset(doc: dict[str, object]) -> Counter[bytes]:
    return Counter(check_tamper.canonical_bytes(item) for item in dialect.kit_items(doc))


def hooks_action(target: Path, rendered: bytes, force: bool) -> Action:
    """Merge the kit entries into the hooks file, keeping every third-party entry as is."""
    relative = dialect.HOOKS_REL
    status = _status(target, relative, rendered, kit_owned=True, force=force)
    if status in ("create", "unchanged"):
        return Action(relative, status, rendered)
    current = (target / relative).read_bytes()
    try:
        existing = dialect.load(current)
    except dialect.HooksFileError as exc:
        raise InitError(str(exc)) from exc
    try:
        wanted = dialect.load(rendered)
    except dialect.HooksFileError as exc:
        raise InitError(f"{HOOKS_TEMPLATE} template is invalid ({exc})") from exc
    try:
        found, kit = _kit_multiset(existing), _kit_multiset(wanted)
        if found == kit:
            return Action(relative, "unchanged", current)  # D14: same kit entries, keep formatting
        if not force and not found <= kit:
            return Action(relative, "conflict", rendered)
        merged = dialect.dump(dialect.insert_kit(dialect.strip_kit(existing), wanted))
    except dialect.HooksFileError as exc:
        raise InitError(str(exc)) from exc
    return Action(relative, "merge", merged)


def _existing_selection(target: Path) -> tuple[int | None, tuple[str, ...], tuple[str, ...]]:
    path = _safe_target_config(target)
    if path is None:
        return None, (), ()
    label = path.relative_to(target).as_posix()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise InitError(f"{label} is not valid TOML ({exc})") from exc
    except OSError as exc:
        raise InitError(f"{label} cannot be read ({exc})") from exc

    project = data.get("project")
    raw_profile = (
        cast(dict[str, object], project).get("profile") if isinstance(project, dict) else None
    )
    existing_profile = (
        raw_profile
        if not isinstance(raw_profile, bool)
        and isinstance(raw_profile, int)
        and raw_profile in config.VALID_PROFILES
        else None
    )

    packs_tbl = data.get("packs")
    raw_packs = (
        cast(dict[str, object], packs_tbl).get("enabled") if isinstance(packs_tbl, dict) else None
    )
    existing_packs = (
        tuple(
            dict.fromkeys(
                item
                for item in cast(list[object], raw_packs)
                if isinstance(item, str) and item in config.SUPPORTED_PACKS
            )
        )
        if isinstance(raw_packs, list)
        else ()
    )

    skills_tbl = data.get("skills")
    raw_skills = (
        cast(dict[str, object], skills_tbl).get("enabled") if isinstance(skills_tbl, dict) else None
    )
    existing_skills = (
        tuple(
            dict.fromkeys(
                item
                for item in cast(list[object], raw_skills)
                if isinstance(item, str) and config.PACK_ITEM_RE.fullmatch(item) is not None
            )
        )
        if isinstance(raw_skills, list)
        else ()
    )
    return existing_profile, existing_packs, existing_skills


def _load_catalog_optional(source: Path, *, required: bool) -> Catalog | None:
    catalog_path = source / config.CATALOG_RELATIVE
    if not catalog_path.is_file():
        if required:
            raise InitError(f"kit source `{source.as_posix()}` has no harness/catalog.toml")
        return None
    try:
        return config.load_catalog(source)
    except ConfigError as exc:
        raise InitError(f"kit catalog is invalid: {exc}") from exc


def _resolve_selection(source: Path, target: Path, options: Options) -> _ResolvedSelection:
    existing_profile, existing_packs, existing_skills = _existing_selection(target)
    packs_explicit = options.packs_explicit or bool(options.packs)
    profile_explicit = options.profile_explicit or options.profile is not None
    skills_explicit = options.skills_explicit or bool(options.skills)

    effective_packs = options.packs if packs_explicit else existing_packs
    effective_profile = options.profile if profile_explicit else existing_profile
    effective_explicit_skills = options.skills if skills_explicit else existing_skills

    if effective_profile is not None and effective_profile not in config.VALID_PROFILES:
        raise InitError(f"invalid profile `{effective_profile}` (expected 1, 2 or 3)")

    loaded_packs = load_packs(source, effective_packs)
    need_catalog = (
        effective_profile is not None
        or bool(effective_explicit_skills)
        or bool(options.exclude_skills)
    )
    cat = _load_catalog_optional(source, required=need_catalog)

    for skill in effective_explicit_skills:
        if cat is None or skill not in cat.skills:
            raise InitError(f"unknown skill `{skill}` (not declared in harness/catalog.toml)")
        if cat.skills[skill].regime == "meta":
            raise InitError(f"cannot install meta skill `{skill}`")

    exclude_set = frozenset(options.exclude_skills)
    for skill in options.exclude_skills:
        if skill in CORE_SKILLS:
            raise InitError(f"cannot exclude core skill `{skill}`")
        if cat is not None:
            if skill not in cat.skills:
                raise InitError(
                    f"unknown skill `{skill}` in --exclude-skills "
                    "(not declared in harness/catalog.toml)"
                )
            if cat.skills[skill].regime == "meta":
                raise InitError(f"cannot exclude meta skill `{skill}`")

    profile_skills: tuple[str, ...] = ()
    if cat is not None and effective_profile is not None and effective_profile in cat.profiles:
        profile_skills = cat.profiles[effective_profile].skills

    pack_skills = tuple(dict.fromkeys(skill for pack in loaded_packs for skill in pack.skills))
    seeds = (*CORE_SKILLS, *profile_skills, *pack_skills, *effective_explicit_skills)
    active_list = [skill for skill in dict.fromkeys(seeds) if skill not in exclude_set]
    active_set = set(active_list)

    idx = 0
    while idx < len(active_list):
        current = active_list[idx]
        idx += 1
        if cat is None or current not in cat.skills:
            continue
        for req in cat.skills[current].requires_skills:
            if req in exclude_set:
                raise InitError(f"cannot exclude skill `{req}` required by `{current}`")
            if req not in active_set:
                active_set.add(req)
                active_list.append(req)

    core_and_pack = set(CORE_SKILLS) | (set(pack_skills) - exclude_set)
    extra_skills = tuple(skill for skill in active_list if skill not in core_and_pack)
    config_skills = tuple(skill for skill in effective_explicit_skills if skill not in exclude_set)
    return _ResolvedSelection(
        profile=effective_profile,
        packs=effective_packs,
        loaded_packs=loaded_packs,
        config_skills=config_skills,
        extra_skills=extra_skills,
        exclude_set=exclude_set,
    )


def _legacy_kit_allowlist(source: Path) -> set[str]:
    allowed: set[str] = {
        config.SOURCE_LAYOUT.core_rel.as_posix(),
        config.SOURCE_LAYOUT.baseline_rel.as_posix(),
        config.SOURCE_LAYOUT.catalog_rel.as_posix(),
        config.SOURCE_LAYOUT.mcp_catalog_rel.as_posix(),
    }
    for path in (source / KIT_SCRIPTS).glob("*.py"):
        allowed.add((KIT_SCRIPTS / path.name).as_posix())
    for name in EXTRA_LEGACY_RUNTIME_SCRIPTS:
        allowed.add((KIT_SCRIPTS / name).as_posix())
    for pack_name in sorted(config.SUPPORTED_PACKS):
        pack_dir = source / config.SOURCE_LAYOUT.packs_rel / pack_name
        if not pack_dir.is_dir():
            continue
        for path in _tree(pack_dir, root=pack_dir):
            allowed.add(path.relative_to(source).as_posix())
    return allowed


def _validate_legacy_config_if_present(path: Path, rel_label: str) -> None:
    try:
        config.parse(tomllib.loads(path.read_text(encoding="utf-8-sig")), config_label=rel_label)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, ConfigError, OSError) as exc:
        raise InitError(f"{rel_label} is not valid TOML ({exc})") from exc


def _plan_legacy_migration(
    source: Path,
    target: Path,
    actions: list[Action],
    options: Options,
    selection: _ResolvedSelection,
) -> list[Action]:
    resolved_target = target.resolve()
    dotdir_cfg = target / TARGET_CONFIG
    legacy_cfg = target / "harness.toml"
    remove_legacy_cfg = False

    if legacy_cfg.exists() or _has_symlink_component(target, "harness.toml"):
        if _has_symlink_component(target, "harness.toml"):
            raise InitError("`harness.toml` is a symlink; refusing to migrate")
        if not _is_within(legacy_cfg.resolve(), resolved_target):
            raise InitError("`harness.toml` resolves outside the target; refusing to migrate")
        if legacy_cfg.is_file():
            if not dotdir_cfg.exists():
                legacy_bytes = legacy_cfg.read_bytes()
                migrated_bytes = (
                    sync_harness_toml(
                        legacy_bytes,
                        profile=selection.profile,
                        packs=selection.packs,
                        skills=selection.config_skills,
                    )
                    if options.sync_config
                    else legacy_bytes
                )
                actions = [
                    Action(TARGET_CONFIG, "migrate", migrated_bytes)
                    if action.path == TARGET_CONFIG
                    else action
                    for action in actions
                ]
                remove_legacy_cfg = True
            elif dotdir_cfg.is_file():
                _validate_legacy_config_if_present(dotdir_cfg, TARGET_CONFIG)
                remove_legacy_cfg = True

    legacy_pbip = target / LEGACY_PBIP_BASELINE
    dotdir_pbip = target / TARGET_PBIP_BASELINE
    remove_legacy_pbip = False

    if legacy_pbip.exists() or _has_symlink_component(target, LEGACY_PBIP_BASELINE):
        if _has_symlink_component(target, LEGACY_PBIP_BASELINE):
            raise InitError(f"`{LEGACY_PBIP_BASELINE}` is a symlink; refusing to migrate")
        if not _is_within(legacy_pbip.resolve(), resolved_target):
            raise InitError(
                f"`{LEGACY_PBIP_BASELINE}` resolves outside the target; refusing to migrate"
            )
        if legacy_pbip.is_file():
            if _has_symlink_component(target, TARGET_PBIP_BASELINE):
                raise InitError(f"`{TARGET_PBIP_BASELINE}` is a symlink; refusing to migrate")
            if not _is_within(dotdir_pbip.resolve(), resolved_target):
                raise InitError(
                    f"`{TARGET_PBIP_BASELINE}` resolves outside the target; refusing to migrate"
                )
            if not dotdir_pbip.exists():
                actions.append(Action(TARGET_PBIP_BASELINE, "migrate", legacy_pbip.read_bytes()))
                remove_legacy_pbip = True
            elif dotdir_pbip.is_file():
                if dotdir_pbip.read_bytes() == legacy_pbip.read_bytes():
                    remove_legacy_pbip = True
            else:
                raise InitError(f"`{TARGET_PBIP_BASELINE}` exists in the target but is not a file")

    removals: list[Action] = []
    for rel_path in sorted(_legacy_kit_allowlist(source)):
        candidate = target / rel_path
        if _has_symlink_component(target, rel_path):
            if candidate.exists() or candidate.is_symlink() or os.path.islink(candidate):
                raise InitError(f"`{rel_path}` is a symlink; refusing to remove")
            continue
        if not _is_within(candidate.resolve(), resolved_target):
            raise InitError(f"`{rel_path}` resolves outside the target; refusing to remove")
        if candidate.is_file():
            removals.append(Action(rel_path, "remove", b""))
    if remove_legacy_pbip:
        removals.append(Action(LEGACY_PBIP_BASELINE, "remove", b""))
    if remove_legacy_cfg:
        removals.append(Action("harness.toml", "remove", b""))
    return sorted([*actions, *removals], key=lambda item: item.path)


def plan(source: Path, options: Options) -> list[Action]:
    """Every file the projection touches, decided before anything is written."""
    target = check_target(source, options.target)
    names = skip_names(target)
    skipped = {path for path, _ in PROJECT_TEMPLATES if Path(path).stem in names}
    selection = _resolve_selection(source, target, options)
    packs = selection.loaded_packs
    entries: dict[str, tuple[bytes, bool]] = {}
    kit_map: dict[str, bytes] = {}
    raw_kit: list[tuple[str, bytes]] = [*kit_files(source)]
    skill_prefix = f"{_agent_dir()}/skills/"
    for pack in packs:
        for relative, data in pack_files(source, pack):
            if selection.exclude_set and relative.startswith(skill_prefix):
                parts = relative.split("/", 3)
                if len(parts) >= 3 and parts[2] in selection.exclude_set:
                    continue
            raw_kit.append((relative, data))
    raw_kit.extend(extra_skill_files(source, selection.extra_skills))
    if dialect.HOOKS_REL:
        raw_kit.append((dialect.HOOKS_REL, render_hooks(source, packs)))
    for relative, data in raw_kit:
        if relative in kit_map and kit_map[relative] != data:
            raise InitError(f"two kit sources want to write `{relative}` with different content")
        kit_map[relative] = data
    # The hooks digest covers only the kit entries, which a merge copies from the rendered file.
    kit_map[TARGET_BASELINE] = check_tamper.render_baseline(kit_map, layout=TARGET_LAYOUT)
    for relative, data in kit_map.items():
        entries[relative] = (data, True)
    for relative, data in project_files(
        source,
        target,
        selection.packs,
        profile=selection.profile,
        skills=selection.config_skills,
    ):
        if relative in entries:
            raise InitError(f"`{relative}` is both kit-owned and project-owned")
        entries[relative] = (data, False)
    actions = [
        Action(relative, "skipped", b"")
        if relative in skipped
        else hooks_action(target, data, options.force)
        if dialect.HOOKS_REL and relative == dialect.HOOKS_REL
        else Action(
            relative, _status(target, relative, data, kit_owned=owned, force=options.force), data
        )
        for relative, (data, owned) in sorted(entries.items())
    ]
    if options.sync_config and (target / TARGET_CONFIG).is_file():
        current = (target / TARGET_CONFIG).read_bytes()
        synced = sync_harness_toml(
            current,
            profile=selection.profile,
            packs=selection.packs,
            skills=selection.config_skills,
        )
        sync_status = "unchanged" if synced == current else "overwrite"
        actions = [
            Action(TARGET_CONFIG, sync_status, synced) if action.path == TARGET_CONFIG else action
            for action in actions
        ]
    return _plan_legacy_migration(source, target, actions, options, selection)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.replace(temporary, str(path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _validate_target_rel(target: Path, resolved_target: Path, relative: str) -> Path:
    if "\\" in relative or relative.startswith("/"):
        raise InitError(f"`{relative}` is not a valid relative POSIX path")
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise InitError(f"`{relative}` contains an unsafe path segment")
    if _has_symlink_component(target, relative):
        raise InitError(f"`{relative}` is a symlink; refusing to modify")
    path = target / relative
    if not _is_within(path.resolve(), resolved_target):
        raise InitError(f"`{relative}` resolves outside the target; refusing to modify")
    return path


def _is_allowed_legacy_remove(relative: str) -> bool:
    if relative in {
        "harness.toml",
        LEGACY_PBIP_BASELINE,
        config.SOURCE_LAYOUT.core_rel.as_posix(),
        config.SOURCE_LAYOUT.baseline_rel.as_posix(),
        config.SOURCE_LAYOUT.catalog_rel.as_posix(),
        config.SOURCE_LAYOUT.mcp_catalog_rel.as_posix(),
    }:
        return True
    parts = relative.split("/")
    if (
        len(parts) == 3
        and parts[0] == "scripts"
        and parts[1] == "harness"
        and parts[2].endswith(".py")
    ):
        return True
    return (
        len(parts) >= 4
        and parts[0] == "harness"
        and parts[1] == "packs"
        and parts[2] in config.SUPPORTED_PACKS
    )


def _legacy_dir_candidates() -> list[str]:
    dirs = ["scripts/harness", "scripts"]
    pack_dirs: list[str] = []
    for pack_name in sorted(config.SUPPORTED_PACKS):
        base = f"harness/packs/{pack_name}"
        pack_dirs.extend((f"{base}/rules", f"{base}/scripts", base))
    return [*dirs, *pack_dirs, "harness/packs", "harness"]


def apply(target: Path, actions: Sequence[Action]) -> None:
    resolved_target = target.resolve()
    for action in actions:
        if action.status in WRITE_STATUSES:
            dest = _validate_target_rel(target, resolved_target, action.path)
            _atomic_write(dest, action.data)
    removed_any = False
    for action in actions:
        if action.status != "remove":
            continue
        if not _is_allowed_legacy_remove(action.path):
            raise InitError(f"refusing to remove non-allowlisted path `{action.path}`")
        dest = _validate_target_rel(target, resolved_target, action.path)
        if action.path == "harness.toml" and not (target / TARGET_CONFIG).is_file():
            raise InitError(
                f"refusing to remove `harness.toml` before `{TARGET_CONFIG}` exists on disk"
            )
        if action.path == LEGACY_PBIP_BASELINE and not (target / TARGET_PBIP_BASELINE).is_file():
            raise InitError(
                f"refusing to remove `{LEGACY_PBIP_BASELINE}` before "
                f"`{TARGET_PBIP_BASELINE}` exists on disk"
            )
        if dest.is_file():
            dest.unlink()
            removed_any = True
    if removed_any:
        for rel_dir in _legacy_dir_candidates():
            if _has_symlink_component(target, rel_dir):
                continue
            dir_path = target / rel_dir
            if not _is_within(dir_path.resolve(), resolved_target):
                continue
            with contextlib.suppress(FileNotFoundError, OSError):
                os.rmdir(dir_path)


def pack_warnings(
    target: Path,
    actions: Sequence[Action],
    packs: Sequence[str],
    *,
    profile: int | None = None,
    skills: Sequence[str] = (),
) -> list[str]:
    """A kept or migrated config.toml is never edited, so say which requested settings it lacks."""
    cfg_action = next(
        (a for a in actions if a.path == TARGET_CONFIG and a.status in ("kept", "migrate")),
        None,
    )
    if cfg_action is None or (not packs and profile is None and not skills):
        return []
    try:
        raw_text = (
            cfg_action.data.decode("utf-8-sig")
            if cfg_action.status == "migrate"
            else (target / TARGET_CONFIG).read_text(encoding="utf-8-sig")
        )
        data = tomllib.loads(raw_text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return [f"WARNING: the existing {TARGET_CONFIG} could not be read ({exc})"]
    warnings: list[str] = []
    if packs:
        table = data.get("packs")
        raw_enabled = (
            cast(dict[str, object], table).get("enabled") if isinstance(table, dict) else None
        )
        items = cast(list[object], raw_enabled) if isinstance(raw_enabled, list) else []
        enabled = {item for item in items if isinstance(item, str)}
        missing = [pack for pack in packs if pack not in enabled]
        if missing:
            warnings.append(
                f"WARNING: {TARGET_CONFIG} was kept (project-owned); add "
                f"{', '.join(json.dumps(p) for p in missing)} to [packs].enabled to activate "
                "the gates"
            )
    if profile is not None:
        proj_tbl = data.get("project")
        raw_profile = (
            cast(dict[str, object], proj_tbl).get("profile") if isinstance(proj_tbl, dict) else None
        )
        if raw_profile != profile:
            warnings.append(
                f"WARNING: {TARGET_CONFIG} was kept (project-owned); set "
                f"profile = {profile} under [project] (or re-run with --sync-config)"
            )
    if skills:
        skills_tbl = data.get("skills")
        raw_skills = (
            cast(dict[str, object], skills_tbl).get("enabled")
            if isinstance(skills_tbl, dict)
            else None
        )
        skill_items = cast(list[object], raw_skills) if isinstance(raw_skills, list) else []
        enabled_skills = {item for item in skill_items if isinstance(item, str)}
        missing_skills = [skill for skill in skills if skill not in enabled_skills]
        if missing_skills:
            warnings.append(
                f"WARNING: {TARGET_CONFIG} was kept (project-owned); add "
                f"{', '.join(json.dumps(s) for s in missing_skills)} to [skills].enabled "
                "(or re-run with --sync-config)"
            )
    return warnings


def _migration_warnings(target: Path, actions: Sequence[Action]) -> list[str]:
    warnings: list[str] = []
    legacy_pbip = target / LEGACY_PBIP_BASELINE
    dotdir_pbip = target / TARGET_PBIP_BASELINE
    if (
        not _has_symlink_component(target, LEGACY_PBIP_BASELINE)
        and not _has_symlink_component(target, TARGET_PBIP_BASELINE)
        and _is_within(legacy_pbip.resolve(), target.resolve())
        and _is_within(dotdir_pbip.resolve(), target.resolve())
        and legacy_pbip.is_file()
        and dotdir_pbip.is_file()
    ):
        try:
            diverges = legacy_pbip.read_bytes() != dotdir_pbip.read_bytes()
        except OSError:
            diverges = False
        if diverges:
            warnings.append(
                f"WARNING: both {LEGACY_PBIP_BASELINE} and {TARGET_PBIP_BASELINE} exist with "
                "different content; both were kept unchanged (merge manually)"
            )
    return warnings


def render_report(target: Path, actions: Sequence[Action], options: Options) -> str:
    mode = " (dry-run, nothing written)" if options.dry_run else ""
    lines = [f"HARNESS INIT{mode}: {target.as_posix()}"]
    lines.extend(f"  {action.status}: {action.path}" for action in actions)
    counts = {status: 0 for status in REPORT_STATUSES}
    for action in actions:
        counts[action.status] += 1
    lines.append("Summary: " + ", ".join(f"{count} {name}" for name, count in counts.items()))
    lines.extend(
        pack_warnings(
            target,
            actions,
            options.packs,
            profile=options.profile,
            skills=options.skills,
        )
    )
    lines.extend(_migration_warnings(target, actions))
    return "\n".join(lines)


NEXT_STEPS = (
    "Next steps: run `python .harness/runtime/verify.py` in the target, review "
    "`.github/workflows/harness-verify.yml`, fill `.agents/rules/{product,tech,structure}.md` "
    "with the `harness-setup` skill and review `git diff --stat` before committing."
)


def main(
    argv: Sequence[str] | None = None,
    source: Path = SOURCE_ROOT,
    cwd: Path | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    try:
        options = parse_args(args, Path.cwd() if cwd is None else cwd)
        if options.show_catalog:
            print(catalog.render_catalog(source, as_json=options.as_json), end="")
            return 0
        if options.recommend:
            rec = catalog.inspect_target(source, options.target)
            print(catalog.render_recommendation(rec, as_json=options.as_json), end="")
            return 0
        actions = plan(source, options)
    except (InitError, catalog.CatalogError, ConfigError) as exc:
        print(f"HARNESS INIT FAILED: {exc}")
        print(USAGE)
        return 1
    target = options.target.resolve()
    print(render_report(target, actions, options))
    conflicts = [action.path for action in actions if action.status == "conflict"]
    if conflicts:
        print(
            f"HARNESS INIT FAILED: {len(conflicts)} kit-owned file(s) differ from the kit; nothing "
            "was written. Re-run with `--force` to overwrite them (project-owned files are never "
            "overwritten)."
        )
        if options.dry_run:
            print(
                "Dry-run found conflict(s) in kit-owned files; re-run with --force to upgrade kit "
                "files (project-owned files are kept)."
            )
        return 1
    if options.dry_run:
        return 0
    try:
        apply(target, actions)
    except OSError as exc:
        print(f"HARNESS INIT FAILED: could not write the target ({exc})")
        return 1
    written = sum(1 for action in actions if action.status in WRITE_STATUSES)
    print(f"HARNESS INIT DONE: {written} file(s) written")
    print(NEXT_STEPS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
