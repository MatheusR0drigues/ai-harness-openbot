"""Deterministic catalog listing and read-only target recommendation (stdlib only).

Reads `harness/catalog.toml` to list profiles, packs and skills, and inspects a target
repository's structure and bounded manifest files (without executing target code, following
symlinks or accessing the network) to recommend a starting profile, packs and standalone skills.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import config
import mcp_catalog
from config import Catalog, ConfigError

SOURCE_ROOT = config.REPO_ROOT
MAX_MANIFEST_BYTES = 262_144
USAGE = "usage: catalog.py list [--json] | recommend [--target PATH] [--json]"

IGNORED_DIRS = frozenset(
    {
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".tox",
        "dist",
        "build",
    }
)

ROOT_MANIFEST_FILES = (
    "pyproject.toml",
    "requirements.txt",
    "package.json",
    "tsconfig.json",
    "databricks.yml",
    "mkdocs.yml",
    "docs/links.txt",
)

MANIFEST_BASENAMES = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "package.json",
        "tsconfig.json",
        "databricks.yml",
        "mkdocs.yml",
    }
)

PACK_EVAL_ORDER = (
    "python",
    "node",
    "web-ui",
    "web-bff",
    "terraform",
    "azure-cloud",
    "research-guard",
    "data-engineering",
    "data-contracts",
    "api-contracts",
    "bi-pbip",
    "ai-engineering",
    "chatbot-agents",
    "github",
    "release-craft",
)

PLATFORM_PACKS = frozenset(
    {"data-engineering", "bi-pbip", "chatbot-agents", "terraform", "web-bff"}
)
AUXILIARY_PACKS = frozenset({"github", "research-guard", "release-craft"})

WEB_UI_DEPS = ("react", "next", "vue", "svelte", "astro", "tailwindcss", "vite")
STRONG_BFF_DEPS = ("next-auth", "@auth/", "authlib", "cookie-parser", "jose")
SERVER_WEB_DEPS = ("fastapi", "express", "fastify", "nestjs", "@nestjs/")
AZURE_WORDS = ("azurerm", "azuread", "azapi", "fabric", "azure/login")
DATA_ENG_DEPS = (
    "pyspark",
    "delta-spark",
    "databricks",
    "databricks-sdk",
    "databricks-connect",
    "dbt-databricks",
)
DATA_CONTRACT_DEPS = ("datacontract", "datacontract-cli", "odcs")
CHATBOT_DEPS = (
    "langgraph",
    "autogen",
    "pyautogen",
    "crewai",
    "ag-ui",
    "openai-agents",
    "semantic-kernel",
)
AI_ENG_DEPS = (
    "anthropic",
    "mcp",
    "fastmcp",
    "@modelcontextprotocol/sdk",
    "pgvector",
    "qdrant",
    "qdrant-client",
    "chromadb",
    "llama-index",
)

PEP508_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")
JSON_KEY_RE = re.compile(r'"(@?[A-Za-z0-9_./-]+)"\s*:')
QUOTED_STR_RE = re.compile(r"""["']([^"'\r\n]{1,128})["']""")


class CatalogError(ValueError):
    """Catalog discovery or read-only target inspection failed."""


def _default_trifecta_audit() -> dict[str, object]:
    return {
        "reads_private_data": False,
        "ingests_untrusted_content": False,
        "external_egress_or_write": False,
        "lethal_trifecta": False,
        "contributors": {
            "reads_private_data": [],
            "ingests_untrusted_content": [],
            "external_egress_or_write": [],
        },
    }


@dataclass(frozen=True, slots=True)
class CatalogRecommendation:
    """Deterministic recommendation produced by inspecting a target repository."""

    profile: int
    packs: tuple[str, ...]
    skills: tuple[str, ...]
    reasons: dict[str, str]
    suggested_command: str
    recommended_mcps: tuple[dict[str, object], ...] = ()
    trifecta_audit: dict[str, object] = field(default_factory=_default_trifecta_audit)


@dataclass(frozen=True, slots=True)
class _TargetSignals:
    rel_files: frozenset[str]
    rel_dirs: frozenset[str]
    basenames: frozenset[str]
    dependencies: frozenset[str]
    manifest_texts: dict[str, str]
    src_multi_module: bool


def _load_catalog(source: Path) -> Catalog:
    try:
        return config.load_catalog(source)
    except ConfigError as exc:
        raise CatalogError(str(exc)) from exc


def _is_manifest_rel(rel: str) -> bool:
    name = Path(rel).name
    if name in MANIFEST_BASENAMES or rel == "docs/links.txt":
        return True
    if rel.startswith(".github/workflows/") and name.lower().endswith((".yml", ".yaml")):
        return True
    return name.lower().endswith(".tf")


def _read_bounded_manifest(path: Path, rel: str, target_root: Path) -> str:
    if path.is_symlink() or os.path.islink(path):
        raise CatalogError(f"refusing to read symlinked manifest `{rel}`")
    resolved_target = target_root.resolve()
    try:
        path.resolve().relative_to(resolved_target)
    except ValueError as exc:
        raise CatalogError(f"refusing to read manifest `{rel}` outside target") from exc
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_MANIFEST_BYTES)
    except OSError as exc:
        raise CatalogError(f"cannot read manifest `{rel}`: {exc}") from exc
    return raw.decode("utf-8", errors="replace")


def _add_dep_token(deps: set[str], raw_name: str) -> None:
    cleaned = raw_name.strip().lower()
    if not cleaned:
        return
    deps.add(cleaned)
    if not cleaned.startswith("@"):
        deps.add(cleaned.replace("_", "-"))


def _extract_pep508_deps(items: object, deps: set[str]) -> None:
    if not isinstance(items, list):
        return
    for entry in cast(list[object], items):
        if not isinstance(entry, str):
            continue
        match = PEP508_NAME_RE.match(entry)
        if match is not None:
            _add_dep_token(deps, match.group(1))


def _extract_pyproject_deps(text: str, deps: set[str]) -> None:
    try:
        parsed = cast(dict[str, object], tomllib.loads(text))
    except tomllib.TOMLDecodeError:
        stripped = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
        for candidate in QUOTED_STR_RE.findall(stripped):
            match = PEP508_NAME_RE.match(candidate)
            if match is not None:
                _add_dep_token(deps, match.group(1))
        return

    project = parsed.get("project")
    if isinstance(project, dict):
        proj_tbl = cast(dict[str, object], project)
        _extract_pep508_deps(proj_tbl.get("dependencies"), deps)
        opt = proj_tbl.get("optional-dependencies")
        if isinstance(opt, dict):
            for group_items in cast(dict[str, object], opt).values():
                _extract_pep508_deps(group_items, deps)

    dep_groups = parsed.get("dependency-groups")
    if isinstance(dep_groups, dict):
        for group_items in cast(dict[str, object], dep_groups).values():
            _extract_pep508_deps(group_items, deps)

    tool = parsed.get("tool")
    if isinstance(tool, dict):
        poetry = cast(dict[str, object], tool).get("poetry")
        if isinstance(poetry, dict):
            poetry_tbl = cast(dict[str, object], poetry)
            for key in ("dependencies", "dev-dependencies"):
                section = poetry_tbl.get(key)
                if isinstance(section, dict):
                    for pkg in cast(dict[str, object], section):
                        _add_dep_token(deps, pkg)
            groups = poetry_tbl.get("group")
            if isinstance(groups, dict):
                for grp in cast(dict[str, object], groups).values():
                    if isinstance(grp, dict):
                        grp_deps = cast(dict[str, object], grp).get("dependencies")
                        if isinstance(grp_deps, dict):
                            for pkg in cast(dict[str, object], grp_deps):
                                _add_dep_token(deps, pkg)


def _extract_requirements_deps(text: str, deps: set[str]) -> None:
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "--")):
            continue
        pkg = re.split(r"[<>=!~;\[\s@]", line, maxsplit=1)[0].strip()
        if pkg:
            _add_dep_token(deps, pkg)


def _extract_package_json_deps(text: str, deps: set[str]) -> None:
    try:
        loaded = cast(object, json.loads(text))
    except json.JSONDecodeError:
        for key in JSON_KEY_RE.findall(text):
            _add_dep_token(deps, key)
        return
    if not isinstance(loaded, dict):
        return
    pkg = cast(dict[str, object], loaded)
    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        raw_section = pkg.get(section)
        if isinstance(raw_section, dict):
            for name in cast(dict[str, object], raw_section):
                _add_dep_token(deps, name)


def _collect_signals(target: Path) -> _TargetSignals:
    if not target.exists():
        raise CatalogError(f"target directory does not exist: {target.as_posix()}")
    if not target.is_dir():
        raise CatalogError(f"target is not a directory: {target.as_posix()}")

    manifest_texts: dict[str, str] = {}
    for rel in ROOT_MANIFEST_FILES:
        candidate = target / rel
        parent = candidate.parent
        if parent != target and (parent.is_symlink() or os.path.islink(parent)):
            raise CatalogError(f"refusing to read symlinked manifest `{rel}`")
        if candidate.is_symlink() or os.path.islink(candidate):
            raise CatalogError(f"refusing to read symlinked manifest `{rel}`")
        if candidate.is_file():
            manifest_texts[rel] = _read_bounded_manifest(candidate, rel, target)

    rel_files: set[str] = set()
    rel_dirs: set[str] = set()
    basenames: set[str] = set()
    src_subdirs: set[str] = set()
    src_code_files = 0

    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        current_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in IGNORED_DIRS:
                continue
            subdir_path = current_dir / dname
            if subdir_path.is_symlink() or os.path.islink(subdir_path):
                continue
            kept_dirs.append(dname)
            rel_dir = subdir_path.relative_to(target).as_posix()
            rel_dirs.add(rel_dir)
            if rel_dir.startswith("src/") and "/" not in rel_dir[4:]:
                src_subdirs.add(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            file_path = current_dir / fname
            rel_file = file_path.relative_to(target).as_posix()
            if _is_manifest_rel(rel_file):
                if file_path.is_symlink() or os.path.islink(file_path):
                    raise CatalogError(f"refusing to read symlinked manifest `{rel_file}`")
                if rel_file not in manifest_texts:
                    manifest_texts[rel_file] = _read_bounded_manifest(file_path, rel_file, target)
            elif file_path.is_symlink() or os.path.islink(file_path):
                continue

            rel_files.add(rel_file)
            basenames.add(fname)
            if rel_file.startswith("src/") and fname.lower().endswith(
                (".py", ".ts", ".tsx", ".js", ".jsx")
            ):
                src_code_files += 1

    deps: set[str] = set()
    for rel_file, text in manifest_texts.items():
        name = Path(rel_file).name.lower()
        if name == "pyproject.toml":
            _extract_pyproject_deps(text, deps)
        elif name == "requirements.txt":
            _extract_requirements_deps(text, deps)
        elif name == "package.json":
            _extract_package_json_deps(text, deps)

    src_multi_module = "src" in rel_dirs and (len(src_subdirs) >= 2 or src_code_files >= 3)
    return _TargetSignals(
        rel_files=frozenset(rel_files),
        rel_dirs=frozenset(rel_dirs),
        basenames=frozenset(basenames),
        dependencies=frozenset(deps),
        manifest_texts=manifest_texts,
        src_multi_module=src_multi_module,
    )


def _has_dep(signals: _TargetSignals, tokens: tuple[str, ...]) -> str | None:
    for token in tokens:
        if token.endswith("/"):
            for dep in signals.dependencies:
                if dep.startswith(token):
                    return dep
        elif token in signals.dependencies:
            return token
    return None


def _text_has_token(text: str, tokens: tuple[str, ...]) -> str | None:
    lower = text.lower()
    for token in tokens:
        pattern = rf"(?<![a-z0-9_-]){re.escape(token)}(?![a-z0-9_-])"
        if re.search(pattern, lower) is not None:
            return token
    return None


def _detect_packs(signals: _TargetSignals) -> dict[str, str]:
    detected: dict[str, str] = {}

    if "pyproject.toml" in signals.basenames:
        detected["python"] = "Detected pyproject.toml"
    elif "requirements.txt" in signals.basenames:
        detected["python"] = "Detected requirements.txt"
    elif any(f.lower().endswith(".py") for f in signals.rel_files):
        detected["python"] = "Detected Python source files (*.py)"

    if "package.json" in signals.basenames:
        detected["node"] = "Detected package.json"
    elif "tsconfig.json" in signals.basenames:
        detected["node"] = "Detected tsconfig.json"

    ui_dep = _has_dep(signals, WEB_UI_DEPS)
    if ui_dep is not None:
        detected["web-ui"] = f"Detected front-end dependency `{ui_dep}`"
    elif any(
        f.startswith(("src/", "app/")) and f.lower().endswith((".tsx", ".vue", ".css"))
        for f in signals.rel_files
    ):
        detected["web-ui"] = "Detected UI source files under src/ or app/"

    strong_bff = _has_dep(signals, STRONG_BFF_DEPS)
    server_web = _has_dep(signals, SERVER_WEB_DEPS)
    has_bff_routes = any(
        d == "bff" or d.startswith("bff/") or d.startswith("app/api") or d == "routes"
        for d in signals.rel_dirs
    )
    has_front = "web-ui" in detected
    if strong_bff is not None and (has_front or server_web is not None or has_bff_routes):
        detected["web-bff"] = f"Detected web BFF/OAuth signal `{strong_bff}`"
    elif server_web is not None and has_front:
        detected["web-bff"] = f"Detected server framework `{server_web}` paired with front-end"

    tf_files = sorted(f for f in signals.rel_files if f.lower().endswith(".tf"))
    if tf_files:
        detected["terraform"] = f"Detected Terraform files ({tf_files[0]})"

    for rel_file, text in sorted(signals.manifest_texts.items()):
        azure_tok = _text_has_token(text, AZURE_WORDS)
        if azure_tok is not None:
            detected["azure-cloud"] = f"Detected Azure/Fabric signal `{azure_tok}` in `{rel_file}`"
            break

    if "docs/links.txt" in signals.rel_files:
        detected["research-guard"] = "Detected docs/links.txt"

    data_dep = _has_dep(signals, DATA_ENG_DEPS)
    if data_dep is not None:
        detected["data-engineering"] = f"Detected data engineering dependency `{data_dep}`"
    elif "databricks.yml" in signals.basenames:
        detected["data-engineering"] = "Detected databricks.yml"

    contract_files = sorted(
        f
        for f in signals.rel_files
        if (f.startswith("contracts/") or f.startswith("schemas/"))
        and f.lower().endswith((".yaml", ".yml"))
        and Path(f).name.lower() not in ("openapi.yaml", "openapi.yml")
    )
    contract_dep = _has_dep(signals, DATA_CONTRACT_DEPS)
    if contract_files:
        detected["data-contracts"] = f"Detected schema/contract files ({contract_files[0]})"
    elif contract_dep is not None:
        detected["data-contracts"] = f"Detected data contract dependency `{contract_dep}`"
    else:
        for rel_file, text in sorted(signals.manifest_texts.items()):
            tok = _text_has_token(text, ("datacontract", "odcs"))
            if tok is not None:
                detected["data-contracts"] = f"Detected `{tok}` in `{rel_file}`"
                break

    api_contract_files = sorted(
        f
        for f in signals.rel_files
        if (f.startswith("contracts/") and f.lower().endswith((".sha256", ".schema.json")))
        or f.lower()
        in (
            "openapi.json",
            "openapi.yaml",
            "contracts/openapi.json",
            "contracts/openapi.yaml",
            "api/openapi.json",
            "api/openapi.yaml",
        )
    )
    if api_contract_files:
        detected["api-contracts"] = f"Detected API contract files ({api_contract_files[0]})"
    elif "openapi-typescript" in signals.dependencies:
        detected["api-contracts"] = "Detected dependency `openapi-typescript`"

    pbip_files = sorted(
        f for f in signals.rel_files if f.lower().endswith((".pbip", ".pbir", ".tmdl"))
    )
    if pbip_files:
        detected["bi-pbip"] = f"Detected Power BI project files ({pbip_files[0]})"

    ai_dep = _has_dep(signals, AI_ENG_DEPS)
    if ai_dep is not None:
        detected["ai-engineering"] = f"Detected AI/MCP/RAG dependency `{ai_dep}`"

    chatbot_dep = _has_dep(signals, CHATBOT_DEPS)
    if chatbot_dep is not None:
        detected["chatbot-agents"] = f"Detected conversational agent dependency `{chatbot_dep}`"

    workflow_files = sorted(
        f
        for f in signals.rel_files
        if f.startswith(".github/workflows/") and f.lower().endswith((".yml", ".yaml"))
    )
    if workflow_files:
        detected["github"] = f"Detected GitHub workflow `{workflow_files[0]}`"

    if "CHANGELOG.md" in signals.basenames:
        detected["release-craft"] = "Detected CHANGELOG.md"

    return detected


def _pack_included_skills(source: Path, packs: Sequence[str]) -> set[str]:
    included: set[str] = set()
    for pack_name in packs:
        manifest = source / config.PACKS_RELATIVE / pack_name / config.PACK_FILE
        if not manifest.is_file():
            continue
        try:
            data = cast(dict[str, object], tomllib.loads(manifest.read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        pack_tbl = data.get("pack")
        if not isinstance(pack_tbl, dict):
            continue
        raw_skills = cast(dict[str, object], pack_tbl).get("skills")
        if isinstance(raw_skills, list):
            for item in cast(list[object], raw_skills):
                if isinstance(item, str) and item:
                    included.add(item)
    return included


def _match_skill_hint(hint: str, signals: _TargetSignals) -> str | None:
    if hint == ".git":
        return None
    if hint.endswith("/"):
        prefix = hint.rstrip("/")
        if prefix in signals.rel_dirs or any(f.startswith(f"{prefix}/") for f in signals.rel_files):
            return f"Detected directory `{hint}`"
        return None
    if ("." in hint and not hint.startswith("@")) or hint in {"AGENTS.md", "Dockerfile"}:
        if hint in signals.basenames or hint in signals.rel_files or hint in signals.rel_dirs:
            return f"Detected `{hint}`"
        return None
    norm = hint.lower().replace("_", "-")
    if hint.lower() in signals.dependencies or norm in signals.dependencies:
        return f"Detected dependency `{hint}`"
    return None


def _compute_profile(raw_packs: Sequence[str], signals: _TargetSignals) -> int:
    domain_or_stack = [p for p in raw_packs if p not in AUXILIARY_PACKS]
    arch_signals = 0
    if len(domain_or_stack) >= 2 or signals.src_multi_module:
        arch_signals += 1
    if "contracts" in signals.rel_dirs or "schemas" in signals.rel_dirs:
        arch_signals += 1
    if "docs/context" in signals.rel_dirs or "docs/adr" in signals.rel_dirs:
        arch_signals += 1
    if any(p in PLATFORM_PACKS for p in raw_packs):
        arch_signals += 1

    if arch_signals == 0:
        return 1
    if arch_signals <= 2:
        return 2
    return 3


def _pack_recommended_mcps(source: Path, packs: Sequence[str]) -> dict[str, tuple[str, ...]]:
    pack_mcps: dict[str, tuple[str, ...]] = {}
    for pack_name in packs:
        if pack_name not in config.SUPPORTED_PACKS:
            continue
        manifest = source / config.PACKS_RELATIVE / pack_name / config.PACK_FILE
        if not manifest.is_file():
            continue
        try:
            loaded = config.load_pack(source, pack_name)
        except ConfigError as exc:
            raise CatalogError(str(exc)) from exc
        if loaded.recommended_mcps:
            pack_mcps[pack_name] = loaded.recommended_mcps
    return pack_mcps


def inspect_target(source: Path, target: Path) -> CatalogRecommendation:
    """Inspect `target` in read-only mode and return deterministic recommendations."""
    cat = _load_catalog(source)
    signals = _collect_signals(target)
    detected_packs = _detect_packs(signals)

    ordered_raw_packs = [p for p in PACK_EVAL_ORDER if p in detected_packs]
    packs = tuple(p for p in ordered_raw_packs if p in cat.packs)

    reasons: dict[str, str] = {p: detected_packs[p] for p in packs}
    pack_skills = _pack_included_skills(source, packs)

    skills_list: list[str] = []
    for slug, entry in cat.skills.items():
        if entry.regime != "standalone":
            continue
        if slug in pack_skills or slug in skills_list:
            continue
        for hint in entry.detect_hints:
            matched_reason = _match_skill_hint(hint, signals)
            if matched_reason is not None:
                skills_list.append(slug)
                reasons[slug] = matched_reason
                break

    skills = tuple(skills_list)
    profile = _compute_profile(ordered_raw_packs, signals)

    cmd_parts = ["python", "scripts/harness/cli.py", "init", "--profile", str(profile)]
    if packs:
        cmd_parts.extend(["--packs", ",".join(packs)])
    if skills:
        cmd_parts.extend(["--skills", ",".join(skills)])
    suggested_command = " ".join(cmd_parts)

    recommended_mcps: tuple[dict[str, object], ...] = ()
    trifecta_audit = _default_trifecta_audit()
    source_layout = config.detect_layout(source)
    if (source / source_layout.mcp_catalog_rel).is_file():
        try:
            mcp_cat = mcp_catalog.load_mcp_catalog(source, layout=source_layout)
            pack_mcps = _pack_recommended_mcps(source, packs)
            recommended_mcps, trifecta = mcp_catalog.recommend_mcps(
                mcp_cat, pack_mcps, include_core=True
            )
            trifecta_audit = trifecta.to_dict()
        except mcp_catalog.McpCatalogError as exc:
            raise CatalogError(str(exc)) from exc

    return CatalogRecommendation(
        profile=profile,
        packs=packs,
        skills=skills,
        reasons=reasons,
        suggested_command=suggested_command,
        recommended_mcps=recommended_mcps,
        trifecta_audit=trifecta_audit,
    )


def render_catalog(source: Path = SOURCE_ROOT, *, as_json: bool = False) -> str:
    """Render profiles, packs and skills from `harness/catalog.toml` as text or JSON."""
    cat = _load_catalog(source)
    if as_json:
        payload = {
            "profiles": {
                str(level): {
                    "name": entry.name,
                    "description": entry.description,
                    "skills": list(entry.skills),
                }
                for level, entry in sorted(cat.profiles.items())
            },
            "packs": {name: {"category": entry.category} for name, entry in cat.packs.items()},
            "skills": {
                slug: {
                    "regime": entry.regime,
                    "min_profile": entry.min_profile,
                    "group": entry.group,
                    "requires_skills": list(entry.requires_skills),
                    "composes_with": list(entry.composes_with),
                    "tags": list(entry.tags),
                    "detect_hints": list(entry.detect_hints),
                    "external_requirements": list(entry.external_requirements),
                }
                for slug, entry in cat.skills.items()
            },
        }
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    lines = ["Profiles:"]
    for level, entry in sorted(cat.profiles.items()):
        skills_text = ", ".join(entry.skills) if entry.skills else "none"
        lines.append(f"  {level}  {entry.name:<10} - {entry.description} (skills: {skills_text})")

    lines.append("")
    lines.append("Packs:")
    for name, entry in cat.packs.items():
        lines.append(f"  {name:<18} [{entry.category}]")

    lines.append("")
    lines.append("Skills:")
    for slug, entry in cat.skills.items():
        group_part = f", group={entry.group}" if entry.group else ""
        req_part = (
            f", req={', '.join(entry.external_requirements)}" if entry.external_requirements else ""
        )
        lines.append(
            f"  {slug:<30} [{entry.regime}, min_profile={entry.min_profile}{group_part}{req_part}]"
        )

    return "\n".join(lines) + "\n"


def render_recommendation(rec: CatalogRecommendation, *, as_json: bool = False) -> str:
    """Render a `CatalogRecommendation` as human-readable text or JSON."""
    if as_json:
        payload = {
            "profile": rec.profile,
            "packs": list(rec.packs),
            "skills": list(rec.skills),
            "reasons": rec.reasons,
            "suggested_command": rec.suggested_command,
            "recommended_mcps": list(rec.recommended_mcps),
            "trifecta_audit": rec.trifecta_audit,
        }
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    packs_text = ", ".join(rec.packs) if rec.packs else "none"
    skills_text = ", ".join(rec.skills) if rec.skills else "none"
    lines = [
        f"Profile: {rec.profile}",
        f"Packs: {packs_text}",
        f"Skills: {skills_text}",
        "Reasons:",
    ]
    if rec.reasons:
        for item, reason in rec.reasons.items():
            lines.append(f"  - {item}: {reason}")
    else:
        lines.append("  - none")
    lines.append("Suggested command:")
    lines.append(f"  {rec.suggested_command}")
    lines.append("Recommended MCPs:")
    if rec.recommended_mcps:
        for item in rec.recommended_mcps:
            mcp_id = item.get("id", "")
            src = item.get("source", "")
            transport = item.get("transport", "")
            scope = item.get("recommended_scope", "")
            ro = item.get("read_only_enforced", False)
            lines.append(f"  - {mcp_id} ({src}, {transport}, scope={scope}, ro={ro})")
    else:
        lines.append("  - none")
    audit = rec.trifecta_audit
    lines.append(
        "Trifecta: "
        f"lethal={audit.get('lethal_trifecta', False)}, "
        f"private={audit.get('reads_private_data', False)}, "
        f"untrusted={audit.get('ingests_untrusted_content', False)}, "
        f"egress={audit.get('external_egress_or_write', False)}"
    )
    lines.append(
        "Note: MCP recommendations are opt-in only; no MCP config files are created or edited."
    )
    return "\n".join(lines) + "\n"


def _parse_args(argv: Sequence[str], cwd: Path) -> tuple[str, Path | None, bool]:
    args = list(argv)
    if not args:
        raise CatalogError("missing subcommand (`list` or `recommend`)")

    subcommand = args[0]
    if subcommand not in ("list", "recommend"):
        raise CatalogError(f"unknown subcommand `{subcommand}` (expected `list` or `recommend`)")

    target: Path | None = None
    as_json = False
    index = 1
    while index < len(args):
        arg = args[index]
        if arg == "--json":
            as_json = True
            index += 1
        elif arg == "--target":
            if subcommand != "recommend":
                raise CatalogError("`--target` is only valid with `recommend`")
            if index + 1 >= len(args) or args[index + 1].startswith("--"):
                raise CatalogError("--target needs a path value")
            raw_target = Path(args[index + 1])
            target = raw_target if raw_target.is_absolute() else cwd / raw_target
            index += 2
        else:
            raise CatalogError(f"unknown argument `{arg}`")

    if subcommand == "recommend" and target is None:
        raise CatalogError("`recommend` requires `--target PATH`")

    return subcommand, target, as_json


def main(
    argv: Sequence[str] | None = None,
    source: Path = SOURCE_ROOT,
    cwd: Path | None = None,
) -> int:
    """CLI entrypoint for `list` and `recommend`."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        print(USAGE)
        return 0

    try:
        subcommand, target, as_json = _parse_args(args, Path.cwd() if cwd is None else cwd)
        if subcommand == "list":
            print(render_catalog(source, as_json=as_json), end="")
        else:
            if target is None:
                raise CatalogError("`recommend` requires `--target PATH`")
            rec = inspect_target(source, target)
            print(render_recommendation(rec, as_json=as_json), end="")
    except CatalogError as exc:
        print(f"HARNESS CATALOG FAILED: {exc}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
