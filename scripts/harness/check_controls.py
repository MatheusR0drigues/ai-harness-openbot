"""Stdlib-only sensor that detects weakened harness controls (computational sensor).

"A disabled gate, a removed hook or a widened permission without an ADR is a security finding"
is turned into a gate here. The sensor compares the controls the repository refuses to lose
(`[controls]` in harness/core.toml, extended by harness.toml) with the controls that actually
run: the configured gates and the guards in `guards.ALL`. A core-required gate must stay in the
`core` group and keep `fast = true`, because those sensors run on every turn. Exception markers
are counted and printed even on success, so weakening by piling up allowlist entries stays
visible.

`hook.py` calls `check(cfg, guard_names)` at SessionStart to warn the agent early.

Usage: python scripts/harness/check_controls.py
Exit code: 0 when the baseline holds, 1 otherwise.
"""

from __future__ import annotations

# Bandit B404: fixed-argv `git grep` only, never a shell.
import subprocess  # nosec B404
import sys
from collections.abc import Sequence
from pathlib import Path

import check_code_risks
import check_secrets
import check_tamper
import check_untrusted
import config
import guards
from config import ConfigError, HarnessConfig

REPO_ROOT = config.REPO_ROOT
REQUIRED_GROUP = "core"
MARKERS = (
    check_secrets.ALLOW_MARKER,
    check_untrusted.ALLOW_MARKER,
    check_code_risks.ALLOW_MARKER,
)
HINT = (
    "Restore the control, or justify its removal: an intentional change to a gate, a guard or a "
    "hook needs an ADR in docs/adr/ and the matching update of `[controls]` in harness/core.toml, "
    "in the same change set. Never edit this sensor to make it pass."
)


def _hint(layout: config.Layout) -> str:
    if layout == config.SOURCE_LAYOUT:
        return HINT
    return (
        "Restore the control, or justify its removal: an intentional change to a gate, a guard "
        "or a hook needs an ADR in docs/adr/ and the matching update of `[controls]` in "
        f"{layout.core_rel.as_posix()}, in the same change set. Never edit this sensor to make "
        "it pass."
    )


def check(
    cfg: HarnessConfig,
    guard_names: Sequence[str],
    *,
    layout: config.Layout | None = None,
) -> list[str]:
    active_layout = config.detect_layout(REPO_ROOT) if layout is None else layout
    problems: list[str] = []
    gates = {gate.name: gate for gate in cfg.gates}
    for name in cfg.controls.required_gates:
        gate = gates.get(name)
        if gate is None:
            problems.append(
                f"gate `{name}` is required by [controls] but is not declared in "
                f"{active_layout.core_rel.as_posix()} or {active_layout.config_rel.as_posix()}; "
                "restore it or record its removal in docs/adr/"
            )
            continue
        # Core-required gates stay in core; a gate a project requires itself may be a stack gate.
        core_required = name in cfg.core_required_gates or not cfg.core_required_gates
        if core_required and gate.group != REQUIRED_GROUP:
            problems.append(
                f"gate `{name}` moved to group `{gate.group}`; a required control stays in "
                f"`{REQUIRED_GROUP}` so that it runs in every project"
            )
        if not gate.fast:
            problems.append(
                f"gate `{name}` lost `fast = true`; a required control runs on every turn, not "
                "only in the full verify"
            )
    available = set(guard_names)
    problems.extend(
        f"guard `{name}` is required by [controls] but is not in guards.ALL; restore it or "
        "record its removal in docs/adr/"
        for name in cfg.controls.required_guards
        if name not in available
    )
    return problems


def _git_marker_candidates(root: Path) -> list[Path] | None:
    """Use `git grep` to list only files containing any exception marker; None if unavailable."""
    if not (root / ".git").exists():
        return None
    cmd = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-C",
        str(root),
        "grep",
        "-l",
        "-z",
        "-F",
        "-I",
        "--untracked",
    ]
    for marker in MARKERS:
        cmd.extend(["-e", marker])
    try:
        # Bandit B603, B607: fixed argv without a shell; `git` is the user's own tool on PATH.
        completed = subprocess.run(  # nosec B603 B607
            cmd,
            capture_output=True,
            timeout=check_secrets.GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode == 1:
        return []
    if completed.returncode != 0:
        return None
    paths: list[Path] = []
    for entry in completed.stdout.decode("utf-8", errors="replace").split("\0"):
        if not entry:
            continue
        if ".claude/worktrees/" in entry.replace("\\", "/"):
            continue
        paths.append(root / entry)
    return paths


def count_markers(root: Path, exempt: Sequence[str] = ()) -> dict[str, int]:
    """How many exception markers each file carries, so silent weakening is visible."""
    counts: dict[str, int] = {}
    candidates = _git_marker_candidates(root)
    paths = check_secrets.expand_targets([], root) if candidates is None else candidates
    for path in paths:
        rel = check_secrets.relative(path, root)
        if check_secrets.is_excluded(rel, path.name, exempt):
            continue
        if check_secrets.is_sensitive_file(path.name) or not path.is_file():
            continue
        text = check_secrets.read_text_file(path)
        if text is None:
            continue
        total = sum(line.count(marker) for line in text.splitlines() for marker in MARKERS)
        if total:
            counts[rel] = total
    return counts


def main(
    argv: Sequence[str] | None = None,
    root: Path = REPO_ROOT,
    config_path: Path | None = None,
) -> int:
    _ = list(sys.argv[1:] if argv is None else argv)
    target = config.resolve_config_path(root, config_path)
    active_layout = (
        config.DOTDIR_LAYOUT
        if (target.parent.name == ".harness" and target.name == "config.toml")
        else config.detect_layout(root)
    )
    try:
        cfg = config.load(target)
    except ConfigError as exc:
        print(f"HARNESS CONFIG INVALID: {exc}")
        return 1
    if not (cfg.controls.required_gates or cfg.controls.required_guards):
        print(
            "WARNING: no controls baseline configured "
            f"(see [controls] in {active_layout.core_rel.as_posix()})"
        )
        return 0
    problems = check(
        cfg, [guard.__name__ for guard in (*guards.ALL, *guards.CONFIRM)], layout=active_layout
    )
    if check_tamper.should_enforce_in_repo(root):
        problems.extend(check_tamper.verify(root))
    if problems:
        print(f"CONTROLS WEAKENED: {len(problems)} problem(s)")
        for problem in problems:
            print(f"  {problem}")
        print("--- fix hint ---")
        print(_hint(active_layout))
        return 1
    markers = count_markers(root, cfg.untrusted.exempt_paths)
    gate_count = len(cfg.controls.required_gates)
    guard_count = len(cfg.controls.required_guards)
    print(f"CONTROLS INTACT ({gate_count} gate(s), {guard_count} guard(s))")
    for section, prefix in exempt_scopes(cfg):
        print(f"  exempt path [{section}]: {prefix}")
    for pattern in cfg.safe_value_patterns:
        print(f"  safe value pattern [secrets]: {pattern.pattern}")
    for rel, total in sorted(markers.items()):
        print(f"  exception markers: {rel} ({total})")
    return 0


def exempt_scopes(cfg: HarnessConfig) -> list[tuple[str, str]]:
    """Every path a scanner skips: widening an exemption weakens a gate, so it stays visible."""
    sections = (
        ("secrets", cfg.exempt_paths),
        ("untrusted", cfg.untrusted.exempt_paths),
        ("code_risks", cfg.code_risks.exempt_paths),
    )
    return [(name, prefix) for name, paths in sections for prefix in paths]


if __name__ == "__main__":
    sys.exit(main())
