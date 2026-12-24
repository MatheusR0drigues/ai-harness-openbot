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
import concurrent.futures
import fnmatch
import inspect
import os
import shutil

# Bandit B404: the harness runs the gate tools declared in its config (argv lists, no shell).
import subprocess  # nosec B404
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

import check_secrets
import config
from config import ConfigError, Gate

REPO_ROOT = config.REPO_ROOT
MAX_LINES = 40
_MAX_DEFAULT_JOBS = 4
JOBS_ENV = "HARNESS_VERIFY_JOBS"
_INVENTORY_SCANNERS = frozenset({"check_secrets.py", "check_untrusted.py", "check_code_risks.py"})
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


class _ExtraEnvRunner(Protocol):
    def __call__(
        self,
        command: Sequence[str],
        timeout: int,
        *,
        extra_env: Mapping[str, str] | None = None,
    ) -> RunResult: ...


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


def _resolve_uv_venv_command(command: Sequence[str], cwd: Path) -> list[str] | None:
    if len(command) < 3 or command[0] != "uv" or command[1] != "run":
        return None
    tool = command[2]
    if tool.startswith("-"):
        return None
    venv_bin = _venv_tool_path(cwd, tool)
    if venv_bin.is_file():
        return [str(venv_bin), *command[3:]]
    return None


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


def _run_subprocess(
    command: Sequence[str],
    timeout: int,
    cwd: Path,
    *,
    extra_env: Mapping[str, str] | None = None,
) -> RunResult:
    env = dict(os.environ)
    env.pop(check_secrets.INVENTORY_ENV, None)
    env["PYTHONUTF8"] = "1"
    if extra_env:
        env.update(extra_env)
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


def subprocess_runner(
    command: Sequence[str],
    timeout: int,
    *,
    cwd: Path = REPO_ROOT,
    extra_env: Mapping[str, str] | None = None,
) -> RunResult:
    effective_command = _resolve_uv_venv_command(command, cwd) or command
    try:
        return _run_subprocess(effective_command, timeout, cwd, extra_env=extra_env)
    except subprocess.TimeoutExpired:
        return RunResult(TIMEOUT_EXIT, f"command timed out after {timeout}s")
    except (FileNotFoundError, PermissionError) as exc:
        fallback = _fallback_uv_command(command, cwd)
        if fallback is not None:
            try:
                return _run_subprocess(fallback, timeout, cwd, extra_env=extra_env)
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
        cmd_name = effective_command[0] if effective_command else ""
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


def default_jobs() -> int:
    return min(_MAX_DEFAULT_JOBS, os.cpu_count() or 1)


def resolve_jobs(cli_jobs: int | None = None) -> int:
    if cli_jobs is not None:
        if cli_jobs < 1:
            raise ValueError(f"--jobs must be a positive integer, got {cli_jobs}")
        return cli_jobs
    raw = os.environ.get(JOBS_ENV)
    if raw is None or raw == "":
        return default_jobs()
    try:
        parsed = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{JOBS_ENV} must be a positive integer, got {raw!r}") from exc
    if parsed < 1:
        raise ValueError(f"{JOBS_ENV} must be a positive integer, got {parsed}")
    return parsed


def _uses_inventory_scanner(command: Sequence[str]) -> bool:
    return any(Path(token).name in _INVENTORY_SCANNERS for token in command)


def _supports_extra_env(runner: Runner) -> bool:
    try:
        params = inspect.signature(runner).parameters
    except (TypeError, ValueError):
        return False
    return "extra_env" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _format_gate_failure(
    fail_idx: int,
    fail_gate: Gate,
    fail_result: RunResult,
    eligible: Sequence[tuple[int, Gate, list[str]]],
    skipped_entries: Sequence[tuple[int, str]],
    max_lines: int,
    layout: config.Layout,
) -> str:
    passed = [g.name for idx, g, _ in eligible if idx < fail_idx]
    skipped = [msg for idx, msg in skipped_entries if idx < fail_idx]
    header = f"Passed: {', '.join(passed)}" if passed else "Passed: (none)"
    report = [
        header,
        *skipped,
        format_failure(fail_gate, fail_result, max_lines, layout=layout),
    ]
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
    max_workers: int = 1,
) -> tuple[bool, str]:
    """Run gates in order; conditional gates without matching files are skipped, not failed."""
    active_layout = _layout_for_config(root, config_path) if layout is None else layout
    cache: dict[str, bool] = {}
    skipped_entries: list[tuple[int, str]] = []
    eligible: list[tuple[int, Gate, list[str]]] = []
    for idx, gate in enumerate(gates):
        reason = skip_reason(gate, root, cache)
        if reason is not None:
            skipped_entries.append((idx, f"SKIPPED: {gate.name} ({reason})"))
            continue
        cmd = resolve_command(
            gate.command,
            repo_root=root,
            harness_root=harness_root,
            config_path=config_path,
        )
        eligible.append((idx, gate, cmd))

    inventory_indices = {idx for idx, _, cmd in eligible if _uses_inventory_scanner(cmd)}
    inv_path: Path | None = None
    if len(inventory_indices) >= 2 and _supports_extra_env(runner):
        inv_path = check_secrets.write_inventory_file(root)

    def _invoke(gate_idx: int, gate: Gate, cmd: Sequence[str]) -> RunResult:
        if inv_path is not None and gate_idx in inventory_indices:
            extra = {check_secrets.INVENTORY_ENV: str(inv_path)}
            return cast(_ExtraEnvRunner, runner)(cmd, gate.timeout, extra_env=extra)
        return runner(cmd, gate.timeout)

    try:
        if max_workers <= 1 or len(eligible) < 2:
            for idx, gate, cmd in eligible:
                result = _invoke(idx, gate, cmd)
                if result.returncode != 0:
                    return False, _format_gate_failure(
                        idx, gate, result, eligible, skipped_entries, max_lines, active_layout
                    )
        else:
            workers = min(max_workers, len(eligible))
            results: dict[int, RunResult] = {}
            earliest_fail_pos: int | None = None
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                futures_by_pos = [
                    executor.submit(_invoke, idx, gate, cmd) for idx, gate, cmd in eligible
                ]
                future_to_pos = {fut: pos for pos, fut in enumerate(futures_by_pos)}
                for fut in concurrent.futures.as_completed(futures_by_pos):
                    if fut.cancelled():
                        continue
                    pos = future_to_pos[fut]
                    try:
                        res = fut.result()
                    except concurrent.futures.CancelledError:
                        continue
                    results[pos] = res
                    if res.returncode != 0 and (
                        earliest_fail_pos is None or pos < earliest_fail_pos
                    ):
                        earliest_fail_pos = pos
                        for later_pos in range(earliest_fail_pos + 1, len(futures_by_pos)):
                            futures_by_pos[later_pos].cancel()
                    if earliest_fail_pos is not None and all(
                        prior_pos in results for prior_pos in range(earliest_fail_pos)
                    ):
                        break
            if earliest_fail_pos is not None:
                fail_idx, fail_gate, _ = eligible[earliest_fail_pos]
                return False, _format_gate_failure(
                    fail_idx,
                    fail_gate,
                    results[earliest_fail_pos],
                    eligible,
                    skipped_entries,
                    max_lines,
                    active_layout,
                )
    finally:
        if inv_path is not None:
            inv_path.unlink(missing_ok=True)

    passed = [gate.name for _, gate, _ in eligible]
    skipped = [msg for _, msg in skipped_entries]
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
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help=f"parallel gate workers (default: min({_MAX_DEFAULT_JOBS}, cpu) or {JOBS_ENV})",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        configured_jobs = resolve_jobs(args.jobs)
    except ValueError as exc:
        print(f"HARNESS VERIFY INVALID: {exc}")
        return 1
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

    def _effective_runner(
        command: Sequence[str],
        timeout: int,
        *,
        extra_env: Mapping[str, str] | None = None,
    ) -> RunResult:
        if extra_env is not None and _supports_extra_env(subprocess_runner):
            return subprocess_runner(command, timeout, cwd=effective_root, extra_env=extra_env)
        return subprocess_runner(command, timeout, cwd=effective_root)

    active_runner = (
        _effective_runner
        if runner is subprocess_runner and effective_root.resolve() != REPO_ROOT.resolve()
        else runner
    )
    effective_workers = (
        1 if (args.jobs is None and runner is not subprocess_runner) else configured_jobs
    )
    ok, report = run_gates(
        selected,
        active_runner,
        root=effective_root,
        harness_root=REPO_ROOT,
        config_path=effective_config,
        layout=active_layout,
        max_workers=effective_workers,
    )
    print(report)
    # The `harness` group is the stack of a harness source repository (its own tests and lint).
    if not any(g.group in ("stack", "harness") for g in cfg.gates):
        print(_no_stack_warning(active_layout))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
