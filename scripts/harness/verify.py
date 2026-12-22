"""Unified computational sensor: runs the configured gates and stops at the first failure.

Gates come from harness/core.toml + harness.toml + the enabled packs (`config.load`). Output is
written for an LLM consumer: which gate failed, the relevant lines, and a fix hint.
Exit code: 0 when every selected gate passes, 1 otherwise.

A gate with `requires_glob` runs only when at least one repository file matches the pattern;
otherwise it is reported as `SKIPPED: <gate> (...)` and never counts as a failure. The filter
lives in `run_gates` so both entry points honor it: `main` (CLI) and `hook.fast_verify` (Stop
hook), which calls `run_gates(select_gates(cfg.gates, fast=True), subprocess_runner)`.

Usage:
  python scripts/harness/verify.py                 # every gate
  python scripts/harness/verify.py --fast          # only gates with `fast = true` (between tasks)
  python scripts/harness/verify.py --group core    # only one group (core | harness | stack)
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import shutil

# Bandit B404: the harness runs the gate tools declared in its config (argv lists, no shell).
import subprocess  # nosec B404
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import check_secrets
import config
from config import ConfigError, Gate

sys.dont_write_bytecode = True

REPO_ROOT = config.REPO_ROOT
MAX_LINES = 40
SUCCESS_BANNER = "ALL GATES PASSED"
NO_STACK_WARNING = (
    "WARNING: no stack gates configured (see harness.toml and the harness-setup skill)"
)
TIMEOUT_EXIT = 124
NOT_FOUND_EXIT = 127
RERUN = "Re-run `python scripts/harness/verify.py` (add `--fast` between tasks)."
STALE_SHIM = "failed to canonicalize script path"
STALE_SHIM_HINT = (
    "The virtual-environment shim is stale. Run `python scripts/harness/doctor.py`, then "
    "`uv sync --reinstall`."
)
TERRAFORM_INIT_HINT = (
    "Worktree Terraform plugins/modules are not initialized. "
    "Run `terraform -chdir=<dir> init -backend=false`."
)
NODE_MODULES_HINT = (
    "Worktree Node dependencies are missing. "
    "Run `npm ci` (or `pnpm install --frozen-lockfile`) in the frontend directory."
)
_PYTHON_TOOLS = frozenset({"python", "python3"})
_PYTHON_MODULE_TOOLS = frozenset({"pytest", "ruff", "pyright"})


@dataclass(frozen=True, slots=True)
class RunResult:
    returncode: int
    output: str


Runner = Callable[[Sequence[str], int], RunResult]


def _layout_for_config(root: Path, config_path: Path | None = None) -> config.Layout:
    if (
        config_path is not None
        and config_path.parent.name == ".harness"
        and config_path.name == "config.toml"
    ):
        return config.DOTDIR_LAYOUT
    return config.detect_layout(root)


def _no_stack_warning(layout: config.Layout) -> str:
    if layout == config.SOURCE_LAYOUT:
        return NO_STACK_WARNING
    return (
        f"WARNING: no stack gates configured (see {layout.config_rel.as_posix()} and the "
        "harness-setup skill)"
    )


def _rerun_hint(layout: config.Layout) -> str:
    if layout == config.SOURCE_LAYOUT:
        return RERUN
    return (
        f"Re-run `python {layout.runtime_rel.as_posix()}/verify.py` (add `--fast` between tasks)."
    )


def _stale_shim_hint(layout: config.Layout) -> str:
    if layout == config.SOURCE_LAYOUT:
        return STALE_SHIM_HINT
    return (
        "The virtual-environment shim is stale. Run "
        f"`python {layout.runtime_rel.as_posix()}/doctor.py`, then `uv sync --reinstall`."
    )


def _resolve_external_token(
    norm: str, repo_root: Path, harness_root: Path, harness_layout: config.Layout
) -> str | None:
    prefix_groups = (
        (("scripts/harness/", ".harness/runtime/"), harness_layout.runtime_rel.as_posix() + "/"),
        (("harness/packs/", ".harness/packs/"), harness_layout.packs_rel.as_posix() + "/"),
    )
    for prefixes, target_prefix in prefix_groups:
        matched = next((prefix for prefix in prefixes if norm.startswith(prefix)), None)
        if matched is None:
            continue
        if (repo_root / norm).exists():
            return None
        if (harness_root / norm).exists():
            return str(harness_root / norm)
        mapped_rel = target_prefix + norm[len(matched) :]
        if (harness_root / mapped_rel).exists():
            return str(harness_root / mapped_rel)
        return None
    return None


def resolve_command(
    command: Sequence[str],
    *,
    repo_root: Path = REPO_ROOT,
    harness_root: Path = REPO_ROOT,
    config_path: Path | None = None,
) -> list[str]:
    """A leading `python` means "the interpreter running the harness", so gates use its venv.

    In external mode (`repo_root != harness_root`), harness-owned script paths that do not exist
    under `repo_root` resolve against `harness_root`, and `check_secrets.py` receives
    `--repo-root` (and `--config`) so it scans the target repository.
    """
    resolved = list(command)
    if resolved and resolved[0] == "python":
        resolved[0] = sys.executable
    if repo_root.resolve() != harness_root.resolve():
        harness_layout = config.detect_layout(harness_root)
        for idx in range(1, len(resolved)):
            norm = resolved[idx].replace("\\", "/")
            rewritten = _resolve_external_token(norm, repo_root, harness_root, harness_layout)
            if rewritten is not None:
                resolved[idx] = rewritten
        if any(Path(token).name == "check_secrets.py" for token in resolved):
            if "--repo-root" not in resolved:
                resolved.extend(["--repo-root", str(repo_root)])
            if config_path is not None and "--config" not in resolved:
                resolved.extend(["--config", str(config_path)])
    return resolved


def _venv_tool_path(cwd: Path, tool: str) -> Path:
    if os.name == "nt":
        return cwd / ".venv" / "Scripts" / f"{tool}.exe"
    return cwd / ".venv" / "bin" / tool


def _fallback_uv_command(command: Sequence[str], cwd: Path) -> list[str] | None:
    if len(command) < 3 or command[0] != "uv" or command[1] != "run":
        return None
    idx = 2
    while idx < len(command) and command[idx].startswith("-"):
        idx += 1
    if idx >= len(command):
        return None
    tool = command[idx]
    tail = list(command[idx + 1 :])
    if tool in _PYTHON_TOOLS:
        return [sys.executable, *tail]
    venv_bin = _venv_tool_path(cwd, tool)
    if venv_bin.is_file():
        return [str(venv_bin), *tail]
    if tool in _PYTHON_MODULE_TOOLS:
        return [sys.executable, "-m", tool, *tail]
    resolved = shutil.which(tool)
    if resolved is not None:
        return [resolved, *tail]
    return None


def _run_subprocess(command: Sequence[str], timeout: int, cwd: Path) -> RunResult:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    # Bandit B603: argv list from harness/core.toml, harness.toml or a pack, never a shell.
    completed = subprocess.run(  # nosec B603
        list(command),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    return RunResult(completed.returncode, completed.stdout + completed.stderr)


def subprocess_runner(command: Sequence[str], timeout: int, *, cwd: Path = REPO_ROOT) -> RunResult:
    try:
        return _run_subprocess(command, timeout, cwd)
    except subprocess.TimeoutExpired:
        return RunResult(TIMEOUT_EXIT, f"command timed out after {timeout}s")
    except (FileNotFoundError, PermissionError) as exc:
        fallback = _fallback_uv_command(command, cwd)
        if fallback is not None:
            try:
                return _run_subprocess(fallback, timeout, cwd)
            except subprocess.TimeoutExpired:
                return RunResult(TIMEOUT_EXIT, f"command timed out after {timeout}s")
            except FileNotFoundError:
                return RunResult(
                    NOT_FOUND_EXIT,
                    f"executable `{fallback[0]}` not found; install it or fix the gate command",
                )
            except PermissionError as fb_exc:
                return RunResult(
                    NOT_FOUND_EXIT,
                    f"permission denied executing `{fallback[0]}`: {fb_exc}",
                )
        cmd_name = command[0] if command else ""
        if isinstance(exc, FileNotFoundError):
            return RunResult(
                NOT_FOUND_EXIT,
                f"executable `{cmd_name}` not found; install it or fix the gate command",
            )
        return RunResult(
            NOT_FOUND_EXIT,
            f"permission denied executing `{cmd_name}`: {exc}",
        )


def select_gates(gates: Sequence[Gate], fast: bool, group: str = "") -> tuple[Gate, ...]:
    return tuple(g for g in gates if (g.fast or not fast) and (not group or g.group == group))


def glob_variants(pattern: str) -> frozenset[str]:
    """fnmatch patterns equivalent to `pattern` where `**/` may also match zero directories."""
    found = {pattern}
    pending = [pattern]
    while pending:
        current = pending.pop()
        candidates: list[str] = []
        if current.startswith("**/"):
            candidates.append(current[3:])
        if "/**/" in current:
            candidates.append(current.replace("/**/", "/", 1))
        for candidate in candidates:
            if candidate not in found:
                found.add(candidate)
                pending.append(candidate)
    return frozenset(found)


def has_matching_file(root: Path, pattern: str) -> bool:
    """True when a file under `root` (excluded dirs pruned) matches `pattern` (POSIX relative)."""
    variants = glob_variants(pattern)
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not check_secrets.should_prune_dir(base, d)]
        for name in filenames:
            rel = (base / name).relative_to(root).as_posix()
            if any(fnmatch.fnmatchcase(rel, variant) for variant in variants):
                return True
    return False


def skip_reason(gate: Gate, root: Path, cache: dict[str, bool] | None = None) -> str | None:
    """Why a conditional gate does not run in `root`, or None when it must run."""
    if not gate.requires_glob:
        return None
    memo: dict[str, bool] = {} if cache is None else cache
    if gate.requires_glob not in memo:
        memo[gate.requires_glob] = has_matching_file(root, gate.requires_glob)
    if memo[gate.requires_glob]:
        return None
    return f"requires_glob {gate.requires_glob} matched no file"


def format_failure(
    gate: Gate,
    result: RunResult,
    max_lines: int = MAX_LINES,
    *,
    layout: config.Layout | None = None,
) -> str:
    active_layout = config.detect_layout(REPO_ROOT) if layout is None else layout
    lines = [line for line in result.output.splitlines() if line.strip()]
    report = [
        f"GATE FAILED: {gate.name} (exit code {result.returncode})",
        f"Command: {' '.join(gate.command)}",
        "--- output ---",
        *lines[:max_lines],
    ]
    if len(lines) > max_lines:
        report.append(f"... ({len(lines) - max_lines} more lines truncated)")
    lowered = result.output.lower()
    diagnoses: list[str] = []
    if STALE_SHIM in lowered:
        diagnoses.append(_stale_shim_hint(active_layout))
    if (
        "module not installed" in lowered
        or "missing or corrupted provider plugins" in lowered
        or 'run "terraform init"' in lowered
    ):
        diagnoses.append(TERRAFORM_INIT_HINT)
    if "cannot find module" in lowered and "node_modules" in lowered:
        diagnoses.append(NODE_MODULES_HINT)
    if diagnoses:
        report += ["--- environment diagnosis ---", *diagnoses]
    report += ["--- fix hint ---", gate.hint, _rerun_hint(active_layout)]
    return "\n".join(report)


def run_gates(
    gates: Sequence[Gate],
    runner: Runner,
    max_lines: int = MAX_LINES,
    root: Path = REPO_ROOT,
    harness_root: Path = REPO_ROOT,
    config_path: Path | None = None,
    *,
    layout: config.Layout | None = None,
) -> tuple[bool, str]:
    """Run gates in order; conditional gates without matching files are skipped, not failed."""
    active_layout = _layout_for_config(root, config_path) if layout is None else layout
    passed: list[str] = []
    skipped: list[str] = []
    cache: dict[str, bool] = {}
    for gate in gates:
        reason = skip_reason(gate, root, cache)
        if reason is not None:
            skipped.append(f"SKIPPED: {gate.name} ({reason})")
            continue
        cmd = resolve_command(
            gate.command,
            repo_root=root,
            harness_root=harness_root,
            config_path=config_path,
        )
        result = runner(cmd, gate.timeout)
        if result.returncode != 0:
            header = f"Passed: {', '.join(passed)}" if passed else "Passed: (none)"
            report = [
                header,
                *skipped,
                format_failure(gate, result, max_lines, layout=active_layout),
            ]
            return False, "\n".join(report)
        passed.append(gate.name)
    banner = f"{SUCCESS_BANNER} ({', '.join(passed) or 'none'})"
    return True, "\n".join([banner, *skipped])


def _escape_unencodable_output() -> None:
    """Gate output may hold characters a legacy Windows code page cannot encode: escape them.

    Only the error handler changes; the console encoding stays. Called from `main` so that
    `cli.py verify` (ADR-0009) gets the same behavior as running this file directly.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(errors="backslashreplace")


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = subprocess_runner,
    config_path: Path | None = None,
    root: Path | None = None,
) -> int:
    _escape_unencodable_output()
    parser = argparse.ArgumentParser(description="Run the harness gates.")
    parser.add_argument("--fast", action="store_true", help="only gates marked fast = true")
    parser.add_argument(
        "--group", choices=config.GROUPS, default="", help="only gates of this group (CI: core)"
    )
    parser.add_argument("--repo-root", type=Path, default=None, help="external target repo root")
    parser.add_argument("--config", type=Path, default=None, help="external harness.toml path")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    effective_root = (
        (REPO_ROOT if root is None else root) if args.repo_root is None else args.repo_root
    )
    effective_config = config_path if args.config is None else args.config
    if effective_config is None and (args.repo_root is not None or root is not None):
        effective_config = config.resolve_config_path(effective_root)
    active_layout = _layout_for_config(effective_root, effective_config)
    external_mode = args.repo_root is not None or args.config is not None
    try:
        cfg = config.load(
            effective_config,
            harness_root=REPO_ROOT if external_mode else None,
        )
    except ConfigError as exc:
        print(f"HARNESS CONFIG INVALID: {exc}")
        print(
            f"--- fix hint ---\nFix {active_layout.config_rel.as_posix()} or "
            f"{active_layout.core_rel.as_posix()}; the schema is documented "
            f"in {active_layout.runtime_rel.as_posix()}/config.py."
        )
        return 1
    selected = select_gates(cfg.gates, args.fast, args.group)
    if args.group and not selected:
        print(f"HARNESS CONFIG INVALID: no gates in group `{args.group}`")
        return 1

    def _effective_runner(command: Sequence[str], timeout: int) -> RunResult:
        return subprocess_runner(command, timeout, cwd=effective_root)

    active_runner = (
        _effective_runner
        if runner is subprocess_runner and effective_root.resolve() != REPO_ROOT.resolve()
        else runner
    )
    ok, report = run_gates(
        selected,
        active_runner,
        root=effective_root,
        harness_root=REPO_ROOT,
        config_path=effective_config,
        layout=active_layout,
    )
    print(report)
    # The `harness` group is the stack of a harness source repository (its own tests and lint).
    if not any(g.group in ("stack", "harness") for g in cfg.gates):
        print(_no_stack_warning(active_layout))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
