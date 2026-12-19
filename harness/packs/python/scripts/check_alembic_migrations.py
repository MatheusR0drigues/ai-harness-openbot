"""Gate: static AST validation for Alembic migration revisions and single-head graph.

Inspects `**/migrations/versions/*.py` (excluding `__init__.py`) without importing or executing
any project code. Rules:
  - `revision` must be a non-empty string literal of at most 32 characters (VARCHAR(32))
  - `revision` values must be unique across all migrations
  - every `down_revision` reference must resolve to an existing `revision`
  - the migration graph must have exactly 1 head (no concurrent heads, no cycles)

Usage:
  python harness/packs/python/scripts/check_alembic_migrations.py [PATH ...]

Exit code: 0 when clean or no migrations exist, 1 when violations exist,
2 on syntax/IO/usage errors. Stdlib only.
"""

from __future__ import annotations

import argparse
import ast
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

EXCLUDED_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__"})
MAX_REVISION_LENGTH = 32


@dataclass(frozen=True, slots=True)
class Migration:
    path: Path
    line: int
    revision: str | None
    down_revision: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ParsedFile:
    migration: Migration
    rel: str
    down_line: int
    violations: tuple[str, ...]


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _is_migration_file(path: Path) -> bool:
    return (
        path.suffix == ".py"
        and path.name != "__init__.py"
        and path.parent.name == "versions"
        and path.parent.parent.name == "migrations"
    )


def _walk_migrations(directory: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(directory):
        base = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if d not in EXCLUDED_DIRS and not (base / d / ".git").exists()
        )
        for name in sorted(filenames):
            candidate = base / name
            if _is_migration_file(candidate):
                found.append(candidate)
    return found


def discover_migrations(raw_paths: Sequence[str], cwd: Path) -> tuple[list[Path], list[str]]:
    """Collect migration files from `raw_paths` or `cwd`, returning `(paths, fatal_errors)`."""
    if not raw_paths:
        return _walk_migrations(cwd), []

    collected: list[Path] = []
    errors: list[str] = []
    for raw in raw_paths:
        target = Path(raw)
        target = target if target.is_absolute() else cwd / target
        if not target.exists():
            errors.append(f"ERROR: path does not exist: {raw}")
            continue
        if target.is_file():
            if target.suffix == ".py" and target.name != "__init__.py":
                collected.append(target)
        else:
            collected.extend(_walk_migrations(target))

    unique = list(dict.fromkeys(path.resolve() for path in collected))
    return sorted(unique), errors


def _extract_str(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return None


def _extract_down_revision(expr: ast.expr | None) -> tuple[str, ...] | None:
    if expr is None:
        return ()
    if isinstance(expr, ast.Constant):
        if expr.value is None:
            return ()
        if isinstance(expr.value, str) and expr.value:
            return (expr.value,)
        return None
    if isinstance(expr, (ast.Tuple, ast.List)):
        items: list[str] = []
        for element in expr.elts:
            value = _extract_str(element)
            if not value:
                return None
            items.append(value)
        return tuple(items)
    return None


def _extract_assignments(
    tree: ast.Module,
) -> tuple[ast.expr | None, int, ast.expr | None, int]:
    revision_expr: ast.expr | None = None
    revision_line = 1
    down_expr: ast.expr | None = None
    down_line = 1

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if target.id == "revision":
                        revision_expr = node.value
                        revision_line = node.lineno
                    elif target.id == "down_revision":
                        down_expr = node.value
                        down_line = node.lineno
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            if node.target.id == "revision":
                revision_expr = node.value
                revision_line = node.lineno
            elif node.target.id == "down_revision":
                down_expr = node.value
                down_line = node.lineno

    return revision_expr, revision_line, down_expr, down_line


def _parse_file(path: Path, rel: str) -> tuple[_ParsedFile | None, str | None]:
    try:
        source = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return None, f"{rel}:1: could not parse file (UnicodeDecodeError)"
    except OSError as exc:
        return None, f"{rel}:1: could not read file ({exc})"

    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return None, f"{rel}:{exc.lineno or 1}: could not parse file (SyntaxError)"
    except RecursionError:
        return None, f"{rel}:1: could not parse file (RecursionError)"

    revision_expr, revision_line, down_expr, down_line = _extract_assignments(tree)
    violations: list[str] = []

    revision_value: str | None = None
    if revision_expr is None:
        violations.append(f"{rel}:1: missing 'revision' assignment")
    else:
        extracted = _extract_str(revision_expr)
        if not extracted:
            violations.append(
                f"{rel}:{revision_line}: 'revision' must be a non-empty string literal"
            )
        else:
            revision_value = extracted
            if len(revision_value) > MAX_REVISION_LENGTH:
                violations.append(
                    f"{rel}:{revision_line}: revision '{revision_value}' has length "
                    f"{len(revision_value)}, exceeding VARCHAR(32) limit ({MAX_REVISION_LENGTH})"
                )

    parsed_down = _extract_down_revision(down_expr)
    if parsed_down is None:
        violations.append(
            f"{rel}:{down_line}: 'down_revision' must be None, a string literal, "
            "or a tuple/list of string literals"
        )
        down_values: tuple[str, ...] = ()
    else:
        down_values = parsed_down

    migration = Migration(
        path=path,
        line=revision_line,
        revision=revision_value,
        down_revision=down_values,
    )
    return _ParsedFile(migration, rel, down_line, tuple(violations)), None


def validate_migrations(files: Sequence[Path], cwd: Path) -> tuple[list[str], list[str]]:
    """Validate Alembic migration files statically. Return `(violations, fatal_errors)`."""
    parsed: list[_ParsedFile] = []
    fatal_errors: list[str] = []

    for path in files:
        rel = _relative(path, cwd)
        item, error = _parse_file(path, rel)
        if error is not None:
            fatal_errors.append(error)
        elif item is not None:
            parsed.append(item)

    if fatal_errors:
        return [], fatal_errors

    violations: list[str] = []
    seen: dict[str, tuple[str, int]] = {}
    valid_revs: dict[str, Migration] = {}

    for item in parsed:
        violations.extend(item.violations)
        rev = item.migration.revision
        if rev is None:
            continue
        if rev in seen:
            first_rel, first_line = seen[rev]
            violations.append(
                f"{item.rel}:{item.migration.line}: duplicate revision '{rev}' "
                f"(also defined at {first_rel}:{first_line})"
            )
        else:
            seen[rev] = (item.rel, item.migration.line)
            valid_revs[rev] = item.migration

    for item in parsed:
        for down_id in item.migration.down_revision:
            if down_id not in seen:
                violations.append(
                    f"{item.rel}:{item.down_line}: down_revision '{down_id}' "
                    "does not match any known revision"
                )

    if valid_revs:
        all_revisions = set(valid_revs)
        referenced = {down_id for mig in valid_revs.values() for down_id in mig.down_revision}
        heads = sorted(all_revisions - referenced)
        if not heads:
            first_rev = sorted(valid_revs)[0]
            first_rel, first_line = seen[first_rev]
            violations.append(
                f"{first_rel}:{first_line}: migration graph has 0 heads "
                f"(cycle detected among: {', '.join(sorted(all_revisions))})"
            )
        elif len(heads) > 1:
            head_details = ", ".join(f"{head} ({seen[head][0]}:{seen[head][1]})" for head in heads)
            first_rel, first_line = seen[heads[0]]
            violations.append(
                f"{first_rel}:{first_line}: expected 1 Alembic head, found {len(heads)}: "
                f"{head_details}"
            )
        else:
            visited: set[str] = set()
            stack = [heads[0]]
            while stack:
                rev = stack.pop()
                if rev in visited or rev not in valid_revs:
                    continue
                visited.add(rev)
                stack.extend(valid_revs[rev].down_revision)
            if len(visited) != len(all_revisions):
                unreachable = sorted(all_revisions - visited)
                first_rel, first_line = seen[unreachable[0]]
                violations.append(
                    f"{first_rel}:{first_line}: migration graph has unreachable/cyclic revisions "
                    f"from head '{heads[0]}': {', '.join(unreachable)}"
                )

    return violations, []


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate Alembic migration revision length and single-head graph via AST."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="migration files or directories to scan (default: cwd migrations/versions/*.py)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2

    raw_paths: list[str] = list(args.paths)
    cwd = Path.cwd()
    files, discovery_errors = discover_migrations(raw_paths, cwd)
    if discovery_errors:
        for err in discovery_errors:
            print(err)
        return 2

    if not files:
        print("ALEMBIC CHECK PASSED: 0 migration file(s) found.")
        return 0

    violations, fatal_errors = validate_migrations(files, cwd)
    if fatal_errors:
        for err in fatal_errors:
            print(err)
        return 2

    if not violations:
        print(f"ALEMBIC CHECK PASSED: {len(files)} migration file(s) checked.")
        return 0

    print(f"ALEMBIC CHECK FAILED: {len(violations)} violation(s)")
    for violation in violations:
        print(f"  {violation}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
