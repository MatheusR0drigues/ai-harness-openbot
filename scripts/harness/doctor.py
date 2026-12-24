"""Explicit, stdlib-only diagnostics for the harness environment (ADR-0007).

Reports, without changing anything:
- the Python interpreter (>= 3.11 required);
- harness/core.toml + harness.toml load (schema, enabled packs);
- hooks mode is verified via dialect (`hookless OpenBot mode (CI-first)` when `HOOKS_REL` is empty);
- every enabled pack is installed under harness/packs/<name>/pack.toml;
- each gate's top-level executable resolves on PATH (never executed);
- for `harness` group gates run through `uv run`: uv, .venv and bounded `--version` probes of the
  allowlisted tools ruff, pyright and pytest (`uv run --no-sync`).

Usage: python scripts/harness/doctor.py
Exit code: 0 when every check passes, 1 otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

import check_structure
import config
import dialect
import verify

import mcp_catalog  # isort: skip
from config import ConfigError, HarnessConfig
from verify import RunResult

REPO_ROOT = config.REPO_ROOT
KIT_VERSION = "0.20.0"
MIN_PYTHON = (3, 11)
PROBE_TIMEOUT = 10
HARNESS_TOOLS = frozenset({"ruff", "pyright", "pytest"})
HOOKS_FILE = dialect.HOOKS_REL
STALE_SHIM = verify.STALE_SHIM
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
DEFAULT_PROFILE_SKILLS: dict[int, tuple[str, ...]] = {
    1: (),
    2: ("repo-map", "pr-impact-analysis"),
    3: ("repo-map", "pr-impact-analysis", "create-specialist"),
}

Runner = Callable[[Sequence[str], int], RunResult]
Which = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    ok: bool
    detail: str
    hint: str = ""


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "no output")[:240]


def check_version() -> Check:
    return Check("kit-version", True, f"ai-harness {KIT_VERSION} (standalone)")


def _layout_for_config(root: Path, target: Path | None = None) -> config.Layout:
    if target is not None and target.parent.name == ".harness" and target.name == "config.toml":
        return config.DOTDIR_LAYOUT
    return config.detect_layout(root)


def _check_bundle_tree(
    rules_dir: Path,
    agents_dir: Path,
    skills_dir: Path,
    label: str,
    *,
    cli_rel: str = "scripts/harness/cli.py",
) -> Check:
    missing: list[str] = []
    for rule in CORE_RULES:
        if not (rules_dir / rule).is_file():
            missing.append(f"{label}rules/{rule}")
    for agent in CORE_AGENTS:
        if not (agents_dir / f"{agent}.md").is_file():
            missing.append(f"{label}agents/{agent}.md")
    for skill in CORE_SKILLS:
        if not (skills_dir / skill / "SKILL.md").is_file():
            missing.append(f"{label}skills/{skill}/SKILL.md")
    if missing:
        return Check(
            "core-bundle",
            False,
            f"missing {len(missing)} Core Bundle file(s): {', '.join(missing)}",
            f"Run `python {cli_rel} init` (or `--force`) to restore the Core Bundle.",
        )
    return Check(
        "core-bundle",
        True,
        f"{len(CORE_RULES)} rules, {len(CORE_AGENTS)} agents, {len(CORE_SKILLS)} skills present",
    )


def check_core_bundle(root: Path, *, external: bool = False) -> Check:
    if external:
        return Check("core-bundle", True, "external mode (core bundle from harness root)")
    cli_rel = (config.detect_layout(root).runtime_rel / "cli.py").as_posix()
    if (root / "plugin" / "plugin.json").is_file():
        return _check_bundle_tree(
            root / "plugin" / "rules",
            root / "plugin" / "agents",
            root / "plugin" / "skills",
            "plugin/",
            cli_rel=cli_rel,
        )
    return _check_bundle_tree(
        root / ".agents" / "rules",
        root / ".agents" / "agents",
        root / ".agents" / "skills",
        ".agents/",
        cli_rel=cli_rel,
    )


def check_python(version: Sequence[int], executable: str) -> Check:
    supported = tuple(version[:2]) >= MIN_PYTHON
    return Check(
        "python",
        supported,
        f"{version[0]}.{version[1]} at {executable}",
        "" if supported else "Install Python 3.11+ and run the doctor with that interpreter.",
    )


def load_config(
    target: Path, *, harness_root: Path | None = None
) -> tuple[HarnessConfig | None, Check]:
    is_dotdir_cfg = target.parent.name == ".harness" and target.name == "config.toml"
    config_root = target.parent.parent if is_dotdir_cfg else target.parent
    layout = config.DOTDIR_LAYOUT if is_dotdir_cfg else config.detect_layout(config_root)
    core_rel = layout.core_rel.as_posix()
    cfg_rel = layout.config_rel.as_posix()
    runtime_rel = layout.runtime_rel.as_posix()
    try:
        cfg = config.load(target, harness_root=harness_root)
    except ConfigError as exc:
        return None, Check(
            "config",
            False,
            str(exc),
            f"Fix {cfg_rel} / {core_rel} (schema in {runtime_rel}/config.py).",
        )
    packs = ", ".join(cfg.packs) or "none"
    detail = f"{core_rel} + {cfg_rel} loaded ({len(cfg.gates)} gate(s), packs: {packs})"
    return cfg, Check("config", True, detail)


def check_hooks_file(root: Path) -> Check:
    if not HOOKS_FILE:
        return Check("hooks", True, "hookless OpenBot mode (CI-first)")
    layout = config.detect_layout(root)
    cli_rel = (layout.runtime_rel / "cli.py").as_posix()
    structure_rel = (layout.runtime_rel / "check_structure.py").as_posix()
    path = root / HOOKS_FILE
    hint = f"Restore {HOOKS_FILE} (`python {cli_rel} init`), then run `python {structure_rel}`."
    if not path.is_file():
        return Check("hooks", False, f"{HOOKS_FILE} is missing", hint)
    try:
        data: object = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return Check("hooks", False, f"{HOOKS_FILE} does not parse: {exc}", hint)
    if not isinstance(data, dict):
        return Check("hooks", False, f"{HOOKS_FILE} must be a JSON object", hint)
    groups = len(cast(dict[str, object], data))
    return Check("hooks", True, f"{HOOKS_FILE} parses ({groups} group(s))")


def check_local_agents(root: Path) -> Check:
    collisions = check_structure.local_agent_collisions(root)
    if not collisions:
        return Check(
            "local-agents",
            True,
            "no undeclared collisions with global or reserved agents",
        )
    cfg_rel = config.detect_layout(root).config_rel.as_posix()
    detail = f"{len(collisions)} collision(s): {'; '.join(collisions)}"
    hint = (
        f"Declare allowed overrides in {cfg_rel} [agents].allow_override "
        "or rename colliding local agents."
    )
    return Check("local-agents", False, detail, hint)


_SHA256_ENTRY_RE = re.compile(r"^([0-9a-f]{64})[ \t]+(.+)$")
_JCS_DIGEST_RE = re.compile(r"^jcs-sha256-v1:[0-9a-f]{64}$")
_RFC3339_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$")
_LOCK_INTERACTION_CLASSES = frozenset(
    {"api_data", "bidirectional", "semantic_state", "fanout_1_to_n"}
)
_LOCK_SEALED_STAGES = frozenset({"pre_review", "post_merge"})
_MUTABLE_ANCHORS = frozenset({"main", "master", "latest", "head"})
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_IMMUTABLE_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_ABS_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _validate_lock_anchor_ref(anchor_ref: object, edge_name: str) -> str | None:
    if not isinstance(anchor_ref, str) or not anchor_ref or anchor_ref != anchor_ref.strip():
        return f"`.spec-lock.json` edge `{edge_name}` invalid `anchor_ref`"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in anchor_ref) or any(
        ch.isspace() for ch in anchor_ref
    ):
        return f"`.spec-lock.json` edge `{edge_name}` invalid `anchor_ref`"
    if (
        ".." in anchor_ref
        or "\\" in anchor_ref
        or anchor_ref.startswith("/")
        or _ABS_WIN_DRIVE_RE.match(anchor_ref)
    ):
        return f"`.spec-lock.json` edge `{edge_name}` unsafe `anchor_ref`"
    lowered = anchor_ref.lower()
    if lowered in _MUTABLE_ANCHORS or lowered.startswith(("refs/heads/", "origin/")):
        return f"`.spec-lock.json` edge `{edge_name}` uses mutable anchor_ref `{anchor_ref}`"
    if _SHA40_RE.fullmatch(anchor_ref) is not None:
        return None
    if _IMMUTABLE_TAG_RE.fullmatch(anchor_ref) is not None:
        return None
    return f"`.spec-lock.json` edge `{edge_name}` invalid `anchor_ref`"


def _has_symlink_component(root: Path, rel_path: str) -> bool:
    current = root
    for part in Path(rel_path).parts:
        current = current / part
        if current.is_symlink() or os.path.islink(current):
            return True
    return False


def _verify_lf_sha256(
    root: Path, root_resolved: Path, target_rel: str, expected: str
) -> str | None:
    if "\\" in target_rel or target_rel.startswith("/") or re.match(r"^[A-Za-z]:", target_rel):
        return f"invalid target path `{target_rel}`"
    if any(part in ("", ".", "..") for part in target_rel.split("/")):
        return f"unsafe target path `{target_rel}`"
    if _has_symlink_component(root, target_rel):
        return f"symlinked target `{target_rel}`"
    target_path = root / target_rel
    try:
        resolved = target_path.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return f"target `{target_rel}` escapes repository root"
    if not resolved.is_file():
        return f"missing target `{target_rel}`"
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        return f"cannot read `{target_rel}`: {exc}"
    normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    actual = hashlib.sha256(normalized).hexdigest()
    if actual != expected:
        return f"digest mismatch for `{target_rel}` (expected {expected[:12]}, got {actual[:12]})"
    return None


def _verify_sidecar_file(root: Path, root_resolved: Path, sidecar_rel: str) -> str | None:
    if _has_symlink_component(root, sidecar_rel):
        return f"symlinked sidecar `{sidecar_rel}`"
    sidecar_path = root / sidecar_rel
    try:
        resolved = sidecar_path.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return f"sidecar `{sidecar_rel}` escapes repository root"
    if not resolved.is_file():
        return f"missing sidecar `{sidecar_rel}`"
    try:
        text = resolved.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return f"cannot read sidecar `{sidecar_rel}`: {exc}"
    entries = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _SHA256_ENTRY_RE.fullmatch(stripped)
        if match is None:
            return f"invalid entry in `{sidecar_rel}`"
        entries += 1
        err = _verify_lf_sha256(root, root_resolved, match.group(2).strip(), match.group(1))
        if err is not None:
            return f"{sidecar_rel}: {err}"
    if entries == 0:
        return f"empty sidecar `{sidecar_rel}`"
    return None


def _verify_spec_lock_file(root: Path, root_resolved: Path) -> str | None:
    lock_path = root / ".spec-lock.json"
    if lock_path.is_symlink() or os.path.islink(lock_path):
        return "symlinked `.spec-lock.json` is not allowed"
    try:
        resolved = lock_path.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return "`.spec-lock.json` escapes repository root"
    if not resolved.is_file():
        return "`.spec-lock.json` must be a regular file"
    try:
        data: object = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"invalid `.spec-lock.json`: {exc}"
    if not isinstance(data, dict):
        return "`.spec-lock.json` must be a JSON object"
    obj = cast(dict[str, object], data)
    if obj.get("schema_version") != "xrepo-lock-v1":
        return "`.spec-lock.json` schema_version must be `xrepo-lock-v1`"
    raw_edges = obj.get("edges")
    if not isinstance(raw_edges, dict):
        return "`.spec-lock.json` edges must be a JSON object"
    edges = cast(dict[str, object], raw_edges)
    for edge_name, raw_entry in edges.items():
        if not edge_name or config.PACK_ITEM_RE.fullmatch(edge_name) is None:
            return f"`.spec-lock.json` invalid edge key `{edge_name}`"
        if not isinstance(raw_entry, dict):
            return f"`.spec-lock.json` edge `{edge_name}` must be a JSON object"
        entry = cast(dict[str, object], raw_entry)
        owner_repo = entry.get("owner_repo")
        if not isinstance(owner_repo, str) or not owner_repo.strip():
            return f"`.spec-lock.json` edge `{edge_name}` missing valid `owner_repo`"
        interaction_class = entry.get("interaction_class")
        if (
            not isinstance(interaction_class, str)
            or interaction_class not in _LOCK_INTERACTION_CLASSES
        ):
            return f"`.spec-lock.json` edge `{edge_name}` invalid `interaction_class`"
        contract_digest = entry.get("contract_digest")
        if (
            not isinstance(contract_digest, str)
            or _JCS_DIGEST_RE.fullmatch(contract_digest) is None
        ):
            return f"`.spec-lock.json` edge `{edge_name}` invalid `contract_digest`"
        sealed_stage = entry.get("sealed_stage")
        if not isinstance(sealed_stage, str) or sealed_stage not in _LOCK_SEALED_STAGES:
            return f"`.spec-lock.json` edge `{edge_name}` invalid `sealed_stage`"
        updated_at = entry.get("updated_at")
        if not isinstance(updated_at, str) or _RFC3339_UTC_RE.fullmatch(updated_at) is None:
            return f"`.spec-lock.json` edge `{edge_name}` invalid `updated_at`"
        try:
            datetime.fromisoformat(updated_at)
        except ValueError:
            return f"`.spec-lock.json` edge `{edge_name}` invalid `updated_at`"
        anchor_ref = entry.get("anchor_ref")
        if anchor_ref is not None:
            anchor_err = _validate_lock_anchor_ref(anchor_ref, edge_name)
            if anchor_err is not None:
                return anchor_err
        elif sealed_stage == "post_merge":
            return f"`.spec-lock.json` edge `{edge_name}` missing `anchor_ref` for post_merge"
    return None


def check_ecosystem(root: Path, cfg: HarnessConfig) -> Check:
    """Verify [ecosystem] contracts exist without symlinks and match .sha256 sidecars."""
    eco = cfg.ecosystem
    root_resolved = root.resolve()
    hint = "Sync declared [ecosystem].contracts and their .sha256 sidecars."
    for rel_contract in eco.contracts:
        if _has_symlink_component(root, rel_contract):
            return Check("ecosystem", False, f"symlinked contract path `{rel_contract}`", hint)
        contract_path = root / rel_contract
        try:
            resolved = contract_path.resolve()
            resolved.relative_to(root_resolved)
        except (OSError, ValueError):
            return Check("ecosystem", False, f"contract `{rel_contract}` escapes root", hint)
        if not resolved.is_file():
            return Check("ecosystem", False, f"missing contract `{rel_contract}`", hint)
        if rel_contract.endswith(".sha256"):
            err = _verify_sidecar_file(root, root_resolved, rel_contract)
            if err is not None:
                return Check("ecosystem", False, err, hint)
        elif rel_contract.endswith((".json", ".yaml", ".yml")):
            sidecar_rel = Path(rel_contract).with_suffix(".sha256").as_posix()
            if (root / sidecar_rel).exists() or _has_symlink_component(root, sidecar_rel):
                err = _verify_sidecar_file(root, root_resolved, sidecar_rel)
                if err is not None:
                    return Check("ecosystem", False, err, hint)
    lock_path = root / ".spec-lock.json"
    if lock_path.exists() or lock_path.is_symlink():
        err = _verify_spec_lock_file(root, root_resolved)
        if err is not None:
            return Check("ecosystem", False, err, hint)
    return Check(
        "ecosystem",
        True,
        f"role={eco.role}, peers={len(eco.peers)}, contracts={len(eco.contracts)} verified",
    )


def enabled_packs(target: Path) -> tuple[str, ...]:
    """`[packs].enabled` read leniently, so pack checks still run when the full config fails."""
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return ()
    packs = data.get("packs")
    enabled = cast(dict[str, object], packs).get("enabled") if isinstance(packs, dict) else None
    if not isinstance(enabled, list):
        return ()
    return tuple(item for item in cast(list[object], enabled) if isinstance(item, str))


def check_packs(
    root: Path,
    packs: Sequence[str],
    *,
    harness_root: Path | None = None,
    external: bool = False,
) -> list[Check]:
    checks: list[Check] = []
    layout = config.detect_layout(root)
    cli_rel = (layout.runtime_rel / "cli.py").as_posix()
    packs_rel = layout.packs_rel
    cfg_rel = layout.config_rel.as_posix()
    harness_layout = config.detect_layout(harness_root) if harness_root is not None else None
    is_canonical = (root / "plugin" / "plugin.json").is_file()
    for name in packs:
        manifest = root / packs_rel / name / config.PACK_FILE
        hint = f"Run `python {cli_rel} init --packs {name}`."
        if manifest.is_file():
            installed = True
            detail = manifest.relative_to(root).as_posix()
            if not external and not is_canonical:
                try:
                    pack = config.load_pack(root, name, layout=layout)
                except ConfigError as exc:
                    installed = False
                    detail = str(exc)
                else:
                    missing: list[str] = []
                    for skill in pack.skills:
                        if not (root / ".agents" / "skills" / skill / "SKILL.md").is_file():
                            missing.append(f".agents/skills/{skill}/SKILL.md")
                    for agent in pack.agents:
                        if not (root / ".agents" / "agents" / f"{agent}.md").is_file():
                            missing.append(f".agents/agents/{agent}.md")
                    if missing:
                        installed = False
                        detail = f"missing pack item(s): {', '.join(missing)}"
        elif (
            harness_root is not None
            and harness_layout is not None
            and (harness_root / harness_layout.packs_rel / name / config.PACK_FILE).is_file()
        ):
            installed = True
            detail = f"external:{harness_layout.packs_rel.as_posix()}/{name}/{config.PACK_FILE}"
        else:
            installed = False
            detail = (
                f"enabled in {cfg_rel} but "
                f"{packs_rel.as_posix()}/{name}/{config.PACK_FILE} is missing"
            )
        checks.append(
            Check(
                f"pack:{name}",
                installed,
                detail,
                "" if installed else hint,
            )
        )
    return checks


def _lenient_profile_and_skills(target: Path) -> tuple[int | None, tuple[str, ...]]:
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None, ()
    project = data.get("project")
    raw_profile = (
        cast(dict[str, object], project).get("profile") if isinstance(project, dict) else None
    )
    profile = (
        raw_profile
        if not isinstance(raw_profile, bool)
        and isinstance(raw_profile, int)
        and raw_profile in config.VALID_PROFILES
        else None
    )
    skills_tbl = data.get("skills")
    raw_skills = (
        cast(dict[str, object], skills_tbl).get("enabled") if isinstance(skills_tbl, dict) else None
    )
    if not isinstance(raw_skills, list):
        return profile, ()
    skills = tuple(
        dict.fromkeys(
            item
            for item in cast(list[object], raw_skills)
            if isinstance(item, str) and config.PACK_ITEM_RE.fullmatch(item) is not None
        )
    )
    return profile, skills


def check_selected_skills(
    root: Path,
    cfg: HarnessConfig | None,
    target: Path,
    *,
    external: bool = False,
) -> Check:
    """Verify skills declared by [project].profile and [skills].enabled (with requires_skills)."""
    if external:
        return Check("selected-skills", True, "external mode (selected skills from harness root)")
    if (root / "plugin" / "plugin.json").is_file():
        return Check("selected-skills", True, "canonical plugin repository")
    profile, skills = (
        (cfg.profile, cfg.skills) if cfg is not None else _lenient_profile_and_skills(target)
    )
    if profile is None and not skills:
        return Check("selected-skills", True, "no profile or extra skills configured")

    layout = config.detect_layout(root)
    cli_rel = (layout.runtime_rel / "cli.py").as_posix()
    catalog_rel = layout.catalog_rel.as_posix()
    catalog_path = root / layout.catalog_rel
    if catalog_path.is_file():
        try:
            cat = config.load_catalog(root, layout=layout)
        except ConfigError as exc:
            return Check(
                "selected-skills",
                False,
                str(exc),
                f"Restore {catalog_rel} (`python {cli_rel} init --force`).",
            )
        seed_skills = (
            list(cat.profiles[profile].skills)
            if (profile is not None and profile in cat.profiles)
            else []
        )
        seed_skills.extend(skills)
        expected = list(dict.fromkeys(seed_skills))
        seen = set(expected)
        idx = 0
        while idx < len(expected):
            slug = expected[idx]
            idx += 1
            entry = cat.skills.get(slug)
            if entry is None:
                continue
            for req in entry.requires_skills:
                if req not in seen:
                    seen.add(req)
                    expected.append(req)
    else:
        seed_skills = list(DEFAULT_PROFILE_SKILLS.get(profile, ())) if profile is not None else []
        seed_skills.extend(skills)
        expected = list(dict.fromkeys(seed_skills))

    agent_root = ".claude" if HOOKS_FILE.startswith(".claude/") else ".agents"
    missing = [
        f"{agent_root}/skills/{slug}/SKILL.md"
        for slug in expected
        if not (root / agent_root / "skills" / slug / "SKILL.md").is_file()
    ]
    if missing:
        return Check(
            "selected-skills",
            False,
            f"missing selected skill(s): {', '.join(missing)}",
            f"Run `python {cli_rel} init --force` to restore selected skills.",
        )
    return Check("selected-skills", True, f"{len(expected)} selected skill(s) present")


def _probe(name: str, command: Sequence[str], runner: Runner) -> Check:
    result = runner(command, PROBE_TIMEOUT)
    if result.returncode == 0:
        return Check(name, True, _first_line(result.output))
    if STALE_SHIM in result.output.lower():
        return Check(
            name,
            False,
            "stale virtual-environment shim (failed to canonicalize script path)",
            "Run `uv sync --reinstall`, then run the doctor again.",
        )
    return Check(
        name,
        False,
        f"probe failed with exit code {result.returncode}: {_first_line(result.output)}",
        "Repair or reinstall the tool, then run the doctor again.",
    )


def _uv_tool(gate: config.Gate) -> str | None:
    command = gate.command
    if gate.group != "harness" or len(command) < 3 or command[:2] != ("uv", "run"):
        return None
    tool = next((part for part in command[2:] if not part.startswith("-")), "")
    return tool if tool in HARNESS_TOOLS else None


def diagnose(
    cfg: HarnessConfig,
    *,
    runner: Runner = verify.subprocess_runner,
    which: Which = shutil.which,
    root: Path = REPO_ROOT,
) -> tuple[Check, ...]:
    """Gate executables on PATH, plus uv/.venv/tool probes for `harness` gates run via uv."""
    checks: list[Check] = []
    executables = sorted({gate.command[0] for gate in cfg.gates if gate.command[0] != "python"})
    resolved = {name: which(name) for name in executables}
    for name in executables:
        path = resolved[name]
        checks.append(
            Check(
                f"executable:{name}",
                path is not None,
                path or "not found on PATH",
                f"Install `{name}` or fix the gate command." if path is None else "",
            )
        )

    tools = sorted({tool for gate in cfg.gates if (tool := _uv_tool(gate))})
    if not tools or resolved.get("uv") is None:
        return tuple(checks)

    checks.append(_probe("uv", ("uv", "--version"), runner))
    venv_exists = (root / ".venv").is_dir()
    checks.append(
        Check(
            "venv",
            venv_exists,
            str(root / ".venv") if venv_exists else ".venv is missing",
            "" if venv_exists else "Run `uv sync` to create the harness development environment.",
        )
    )
    if venv_exists:
        for tool in tools:
            checks.append(_probe(tool, ("uv", "run", "--no-sync", tool, "--version"), runner))
    return tuple(checks)


def check_mcp_configs(
    root: Path,
    *,
    include_user: bool = False,
    home_dir: Path | None = None,
) -> tuple[Check, ...]:
    """Passive, offline, read-only audit of existing MCP configs (never writes disk)."""
    if not mcp_catalog.has_mcp_configs(root, include_user=include_user, home_dir=home_dir):
        return ()

    layout = config.detect_layout(root)
    repo_layout = config.detect_layout(REPO_ROOT)
    if (root / layout.mcp_catalog_rel).is_file():
        catalog_root, catalog_layout = root, layout
    elif (REPO_ROOT / repo_layout.mcp_catalog_rel).is_file():
        catalog_root, catalog_layout = REPO_ROOT, repo_layout
    else:
        catalog_root, catalog_layout = root, layout
    try:
        catalog = mcp_catalog.load_mcp_catalog(catalog_root, layout=catalog_layout)
    except mcp_catalog.McpCatalogError as exc:
        cli_rel = (layout.runtime_rel / "cli.py").as_posix()
        return (
            Check(
                "mcp-audit:catalog",
                False,
                str(exc),
                f"Restore or fix {layout.mcp_catalog_rel.as_posix()} (`python {cli_rel} init`).",
            ),
        )

    findings = mcp_catalog.audit_mcp_configs(
        root,
        catalog,
        include_user=include_user,
        home_dir=home_dir,
    )
    if not findings:
        return (
            Check(
                "mcp-audit",
                True,
                "MCP config(s) audited passively with no policy violations",
            ),
        )
    return tuple(
        Check(
            f"mcp-audit:{finding.category}",
            finding.ok,
            f"{finding.path}: {finding.message}",
            finding.fix,
        )
        for finding in findings
    )


def run_checks(
    *,
    runner: Runner = verify.subprocess_runner,
    which: Which = shutil.which,
    root: Path = REPO_ROOT,
    config_path: Path | None = None,
    version: Sequence[int] = (sys.version_info.major, sys.version_info.minor),
    executable: str = sys.executable,
    external: bool = False,
    include_user_mcp: bool = False,
    home_dir: Path | None = None,
) -> tuple[Check, ...]:
    target = config.resolve_config_path(root) if config_path is None else config_path
    harness_fallback = REPO_ROOT if external else None
    cfg, config_check = load_config(target, harness_root=harness_fallback)
    hooks_check = (
        Check("hooks", True, "external mode (no local hooks required)")
        if external
        else check_hooks_file(root)
    )
    checks = [
        check_version(),
        check_python(version, executable),
        config_check,
        hooks_check,
        check_core_bundle(root, external=external),
        check_local_agents(root),
    ]
    checks += check_packs(
        root,
        cfg.packs if cfg is not None else enabled_packs(target),
        harness_root=harness_fallback,
        external=external,
    )
    profile, selected_skills = (
        (cfg.profile, cfg.skills) if cfg is not None else _lenient_profile_and_skills(target)
    )
    if (
        not external
        and not (root / "plugin" / "plugin.json").is_file()
        and (profile is not None or selected_skills)
    ):
        checks.append(check_selected_skills(root, cfg, target, external=external))
    if cfg is not None:
        if cfg.ecosystem.role:
            checks.append(check_ecosystem(root, cfg))
        checks += diagnose(cfg, runner=runner, which=which, root=root)
    checks.extend(check_mcp_configs(root, include_user=include_user_mcp, home_dir=home_dir))
    return tuple(checks)


def render(checks: Sequence[Check]) -> str:
    lines: list[str] = []
    for check in checks:
        lines.append(f"[{'PASS' if check.ok else 'FAIL'}] {check.name}: {check.detail}")
        if check.hint:
            lines.append(f"  Fix: {check.hint}")
    lines.append("DOCTOR PASSED" if all(check.ok for check in checks) else "DOCTOR FAILED")
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = verify.subprocess_runner,
    which: Which = shutil.which,
    root: Path = REPO_ROOT,
    config_path: Path | None = None,
    *,
    home_dir: Path | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="doctor.py", add_help=False)
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--include-user-mcp", action="store_true")
    try:
        parsed, unknown = parser.parse_known_args(args)
    except SystemExit:
        print("usage: doctor.py [--repo-root DIR] [--config PATH] [--include-user-mcp]")
        return 1
    if unknown:
        print("usage: doctor.py [--repo-root DIR] [--config PATH] [--include-user-mcp]")
        return 1
    effective_root = root if parsed.repo_root is None else parsed.repo_root
    effective_config = config_path if parsed.config is None else parsed.config
    if effective_config is None and parsed.repo_root is not None:
        effective_config = config.resolve_config_path(effective_root)
    effective_layout = _layout_for_config(effective_root, effective_config)
    external = (parsed.repo_root is not None or parsed.config is not None) and (
        effective_root.resolve() != REPO_ROOT.resolve()
        or not (effective_root / effective_layout.core_rel).is_file()
    )
    checks = run_checks(
        runner=runner,
        which=which,
        root=effective_root,
        config_path=effective_config,
        external=external,
        include_user_mcp=bool(parsed.include_user_mcp),
        home_dir=home_dir,
    )
    print(render(checks))
    return 0 if all(check.ok for check in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
