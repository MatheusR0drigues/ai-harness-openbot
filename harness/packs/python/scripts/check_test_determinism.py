"""Gate: unit tests must not read the real clock, sleep for real, or probe real processes.

The scan uses the AST, so string literals and comments never match. Rules:
  clock    datetime.now/utcnow/today, date.today, time.time, time.time_ns
  sleep    time.sleep
  process  importing psutil

Usage:
  python harness/packs/python/scripts/check_test_determinism.py [PATH ...]
      [--exclude GLOB] [--clock-hint TEXT] [--sleep-hint TEXT] [--process-hint TEXT]

Without PATH it reads `[determinism]` (`include`, `exempt_paths`) from `harness.toml` under the
repository root (the closest folder above the cwd holding harness.toml or .git), falling back to
`tests/` when `include` is empty. Explicit PATH arguments skip `include` but still honour
`exempt_paths` and `--exclude`. The hints are the replacement each project recommends (for
example, its own fake clock fixture). A line carrying `determinism: allow` (in a comment)
accepts one proven exception.

Exit code: 0 when clean, 1 when violations exist, 2 on usage or configuration errors. Stdlib only.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import os
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

ROOT_MARKERS = (".harness/config.toml", "harness.toml", ".git")
DOTDIR_CONFIG_FILE = ".harness/config.toml"
CONFIG_FILE = "harness.toml"
DETERMINISM_KEYS = frozenset({"include", "exempt_paths"})
DEFAULT_TARGET = "tests"
ALLOW_MARKER = "determinism: allow"
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)
_WILDCARD_CHARS = frozenset("*?[")

CLOCK_CALLS = frozenset(
    {
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "datetime.now",
        "datetime.utcnow",
        "datetime.today",
        "time.time",
        "time.time_ns",
    }
)
SLEEP_CALLS = frozenset({"time.sleep"})
PROCESS_MODULES = frozenset({"psutil"})

DEFAULT_HINTS: dict[str, str] = {
    "clock": "inject a clock the test controls (a fixture returning a fixed instant)",
    "sleep": "unit tests never wait for real: inject the clock or scheduler and advance it",
    "process": "inject a fake process probe instead of querying the real system",
}


@dataclass(frozen=True, slots=True)
class Violation:
    path: str
    line: int
    rule: str
    detail: str

    def render(self, hints: dict[str, str]) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.detail}: {hints[self.rule]}"


def find_root(start: Path | None = None) -> Path:
    """Closest folder at or above `start` (default: cwd) holding harness.toml or .git."""
    origin = (Path.cwd() if start is None else start).resolve()
    for candidate in (origin, *origin.parents):
        if any((candidate / marker).exists() for marker in ROOT_MARKERS):
            return candidate
    return origin


def _dotted(node: ast.expr) -> str:
    """`a.b.c` for a chain of attributes over a name; empty for anything else."""
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return ""
    parts.append(current.id)
    return ".".join(reversed(parts))


class DeterminismVisitor(ast.NodeVisitor):
    """Collect forbidden clock, sleep and process calls, resolving import aliases."""

    def __init__(self, path: str, allowed_lines: frozenset[int]) -> None:
        self.path = path
        self.allowed_lines = allowed_lines
        self.aliases: dict[str, str] = {}
        self.violations: list[Violation] = []

    def _add(self, line: int, rule: str, detail: str) -> None:
        if line not in self.allowed_lines:
            self.violations.append(Violation(self.path, line, rule, detail))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name.split(".")[0] in PROCESS_MODULES:
                self._add(node.lineno, "process", f"import {alias.name}")
            local = alias.asname or alias.name.split(".")[0]
            self.aliases[local] = alias.name if alias.asname else local
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level == 0 and module.split(".")[0] in PROCESS_MODULES:
            self._add(node.lineno, "process", f"from {module} import ...")
        for alias in node.names:
            full = f"{module}.{alias.name}" if module else alias.name
            self.aliases[alias.asname or alias.name] = full
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        dotted = _dotted(node.func)
        if dotted:
            head, _, rest = dotted.partition(".")
            resolved = self.aliases.get(head, head) + (f".{rest}" if rest else "")
            if resolved in CLOCK_CALLS:
                self._add(node.lineno, "clock", f"{dotted}()")
            elif resolved in SLEEP_CALLS:
                self._add(node.lineno, "sleep", f"{dotted}()")
        self.generic_visit(node)


def _allowed_lines(source: str) -> frozenset[int]:
    return frozenset(
        number for number, line in enumerate(source.splitlines(), start=1) if ALLOW_MARKER in line
    )


def check_source(source: str, path: str) -> list[Violation]:
    """Violations in one Python source; a syntax error is reported as a violation."""
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [Violation(path, exc.lineno or 0, "syntax", "file cannot be parsed")]
    visitor = DeterminismVisitor(path, _allowed_lines(source))
    visitor.visit(tree)
    return visitor.violations


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def iter_python_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target] if target.suffix == ".py" else []
    collected: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(target):
        base = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if d not in EXCLUDED_DIRS and not (base / d / ".git").exists()
        )
        for name in sorted(filenames):
            if name.endswith(".py"):
                collected.append(base / name)
    return collected


def _discover_test_dirs(repo: Path, max_depth: int = 3) -> list[Path]:
    """Find directories named DEFAULT_TARGET up to `max_depth` levels below `repo`."""
    found: list[Path] = []
    root_resolved = repo.resolve()
    for dirpath, dirnames, _ in os.walk(repo):
        base = Path(dirpath)
        try:
            depth = len(base.resolve().relative_to(root_resolved).parts)
        except ValueError:
            dirnames[:] = []
            continue
        filtered = sorted(
            d for d in dirnames if d not in EXCLUDED_DIRS and not (base / d / ".git").exists()
        )
        if DEFAULT_TARGET in filtered and (base / DEFAULT_TARGET).is_dir():
            found.append(base / DEFAULT_TARGET)
        if depth >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = [d for d in filtered if d != DEFAULT_TARGET]
    return found


class ConfigScopeError(ValueError):
    """harness.toml `[determinism]` cannot be read or does not match the schema."""


def _string_list(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ConfigScopeError(f"{where} must be a list of strings")
    items = cast(list[object], value)
    if not all(isinstance(item, str) and bool(item.strip()) for item in items):
        raise ConfigScopeError(f"{where} must be a list of non-empty strings")
    return tuple(cast(list[str], items))


def _resolve_config_path(root: Path) -> tuple[Path, str]:
    dotdir = root / DOTDIR_CONFIG_FILE
    if dotdir.is_file():
        return dotdir, DOTDIR_CONFIG_FILE
    return root / CONFIG_FILE, CONFIG_FILE


def load_scope(root: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return `(include, exempt_paths)` from `[determinism]` in harness config."""
    path, label = _resolve_config_path(root)
    if not path.is_file():
        return (), ()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigScopeError(f"{label} is not valid TOML: {exc}") from exc
    table = data.get("determinism", {})
    if not isinstance(table, dict):
        raise ConfigScopeError("[determinism] must be a table")
    determinism = cast(dict[str, object], table)
    for key in determinism:
        if key not in DETERMINISM_KEYS:
            raise ConfigScopeError(
                f"[determinism]: unknown key `{key}` (supported: exempt_paths, include)"
            )
    return (
        _string_list(determinism.get("include", []), "determinism.include"),
        _string_list(determinism.get("exempt_paths", []), "determinism.exempt_paths"),
    )


def _glob_variants(pattern: str) -> frozenset[str]:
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


def _matches_pattern(rel: str, pattern: str) -> bool:
    norm = pattern.replace("\\", "/")
    prefix = norm.rstrip("/")
    if prefix and (rel == prefix or rel.startswith(f"{prefix}/")):
        return True
    return any(fnmatch.fnmatch(rel, variant) for variant in _glob_variants(norm))


def _is_exempt(rel: str, exempt_paths: Sequence[str]) -> bool:
    return any(_matches_pattern(rel, pattern) for pattern in exempt_paths)


def _is_included(rel: str, include: Sequence[str]) -> bool:
    return any(_matches_pattern(rel, pattern) for pattern in include)


def _static_roots(repo: Path, include: Sequence[str]) -> list[Path] | None:
    """Return deduplicated existing roots for static include prefixes, or None to walk `repo`."""
    repo_resolved = repo.resolve()
    candidates: list[Path] = []
    for pattern in include:
        norm = pattern.replace("\\", "/").strip("/")
        if not norm:
            return None
        static_parts: list[str] = []
        for segment in norm.split("/"):
            if not segment or any(ch in _WILDCARD_CHARS for ch in segment):
                break
            static_parts.append(segment)
        if not static_parts:
            return None
        candidate = repo.joinpath(*static_parts)
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(repo_resolved):
            return None
        if candidate.exists():
            candidates.append(resolved)
    deduped: list[Path] = []
    for resolved in sorted(set(candidates), key=lambda p: (len(p.parts), p.as_posix())):
        if any(resolved == kept or resolved.is_relative_to(kept) for kept in deduped):
            continue
        deduped.append(resolved)
    return deduped


def _scan_files(files: Sequence[tuple[Path, str]]) -> list[Violation]:
    violations: list[Violation] = []
    for path, rel in files:
        source = path.read_text(encoding="utf-8-sig", errors="replace")
        violations.extend(check_source(source, rel))
    return violations


def check_paths(
    targets: Sequence[Path], root: Path, exclude: Sequence[str] = ()
) -> list[Violation]:
    files: list[tuple[Path, str]] = []
    for target in targets:
        for path in iter_python_files(target):
            rel = _relative(path, root)
            if _is_exempt(rel, exclude):
                continue
            files.append((path, rel))
    return _scan_files(files)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check that tests use no real clock, real sleep or real process probe."
    )
    parser.add_argument("paths", nargs="*", help=f"folders or files (default: {DEFAULT_TARGET})")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="repository-relative glob to skip (repeatable)",
    )
    parser.add_argument("--clock-hint", default=DEFAULT_HINTS["clock"])
    parser.add_argument("--sleep-hint", default=DEFAULT_HINTS["sleep"])
    parser.add_argument("--process-hint", default=DEFAULT_HINTS["process"])
    return parser


def main(argv: Sequence[str] | None = None, root: Path | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    repo = find_root() if root is None else root
    try:
        include, exempt_paths = load_scope(repo)
    except ConfigScopeError as exc:
        print(f"HARNESS CONFIG INVALID: {exc}")
        return 2
    raw_paths: list[str] = list(args.paths)
    combined_exempt = (*exempt_paths, *args.exclude)
    hints = {
        "clock": str(args.clock_hint),
        "sleep": str(args.sleep_hint),
        "process": str(args.process_hint),
        "syntax": "fix the syntax error",
    }
    targets: list[Path] = []
    for raw in raw_paths:
        candidate = Path(raw)
        candidate = candidate if candidate.is_absolute() else repo / candidate
        if not candidate.exists():
            print(f"ERROR: path does not exist: {raw}")
            return 2
        targets.append(candidate)
    files: list[tuple[Path, str]] = []
    if targets:
        for target in targets:
            for path in iter_python_files(target):
                rel = _relative(path, repo)
                if not _is_exempt(rel, combined_exempt):
                    files.append((path, rel))
    elif include:
        roots = _static_roots(repo, include)
        scan_roots = [repo] if roots is None else roots
        for scan_root in scan_roots:
            for path in iter_python_files(scan_root):
                rel = _relative(path, repo)
                if _is_included(rel, include) and not _is_exempt(rel, combined_exempt):
                    files.append((path, rel))
        if not files:
            print("TEST DETERMINISM PASSED: 0 file(s) matched [determinism] include.")
            return 0
    else:
        default = repo / DEFAULT_TARGET
        test_dirs = [default] if default.is_dir() else _discover_test_dirs(repo)
        if not test_dirs:
            print(f"TEST DETERMINISM PASSED: no {DEFAULT_TARGET}/ folder, nothing to check.")
            return 0
        for test_dir in test_dirs:
            for path in iter_python_files(test_dir):
                rel = _relative(path, repo)
                if not _is_exempt(rel, combined_exempt):
                    files.append((path, rel))
    violations = _scan_files(files)
    if not violations:
        print("TEST DETERMINISM PASSED")
        return 0
    print(f"TEST DETERMINISM FAILED: {len(violations)} violation(s)")
    for violation in violations:
        print(f"  {violation.render(hints)}")
    print(f"Proven exception only: append `# {ALLOW_MARKER}` to that line.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
