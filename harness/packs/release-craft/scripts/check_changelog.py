"""Validates CHANGELOG.md against Keep a Changelog (EN/PT-BR) and SemVer 2.0.0 (stdlib only)."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

USAGE = "usage: check_changelog.py [--repo-root DIR]"

_ALLOWED_SUBSECTIONS = frozenset(
    {
        "added",
        "changed",
        "deprecated",
        "removed",
        "fixed",
        "security",
        "adicionado",
        "alterado",
        "descontinuado",
        "obsoleto",
        "removido",
        "corrigido",
        "segurança",
        "seguranca",
    }
)

_UNRELEASED_TOKENS = frozenset({"unreleased", "não lançado", "nao lancado", "não publicado"})
_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_BRACKET_H2_RE = re.compile(r"^##\s+\[([^\]]+)\](.*)$")
_DATE_SUFFIX_RE = re.compile(
    r"^\s*-\s*(\d{4}-\d{2}-\d{2})(?:\s+\[(?:yanked|retirado)\])?\s*$", re.I
)
_BULLET_RE = re.compile(r"^\s*[-*]\s+\S")


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _validate_changelog_text(text: str) -> list[str]:
    errors: list[str] = []
    lines = text.splitlines()

    has_title = False
    in_fence = False
    seen_versions: set[str] = set()
    current_version: str | None = None
    current_is_release = False
    current_has_bullet = False
    current_line = 0

    def _close_section() -> None:
        if current_version is not None and current_is_release and not current_has_bullet:
            errors.append(
                f"CHANGELOG.md:{current_line}: release section `[{current_version}]` is empty"
            )

    for idx, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        if re.match(r"^#\s+changelog\b", stripped, re.IGNORECASE):
            has_title = True
            continue

        if stripped.startswith("## "):
            _close_section()
            current_version = None
            current_is_release = False
            current_has_bullet = False
            current_line = idx

            match = _BRACKET_H2_RE.match(stripped)
            if match is None:
                errors.append(
                    f"CHANGELOG.md:{idx}: invalid version heading `{stripped}`; "
                    "expected `## [X.Y.Z] - YYYY-MM-DD` or `## [Unreleased]`"
                )
                continue

            ver = match.group(1).strip()
            rest = match.group(2).strip()
            ver_key = ver.lower()
            if ver_key in seen_versions:
                errors.append(f"CHANGELOG.md:{idx}: duplicate version section `[{ver}]`")
            seen_versions.add(ver_key)

            if ver_key in _UNRELEASED_TOKENS:
                current_version = ver
                current_is_release = False
                continue

            if _SEMVER_RE.match(ver) is None:
                errors.append(
                    f"CHANGELOG.md:{idx}: invalid SemVer version `[{ver}]` (expected X.Y.Z)"
                )
                continue

            date_match = _DATE_SUFFIX_RE.match(rest)
            if date_match is None:
                errors.append(
                    f"CHANGELOG.md:{idx}: invalid release date for `[{ver}]`; "
                    "expected ` - YYYY-MM-DD`"
                )
                continue

            try:
                dt.date.fromisoformat(date_match.group(1))
            except ValueError:
                date_str = date_match.group(1)
                errors.append(
                    f"CHANGELOG.md:{idx}: invalid calendar date `{date_str}` for `[{ver}]`"
                )
                continue

            current_version = ver
            current_is_release = True
            continue

        if stripped.startswith("### "):
            sub = stripped[4:].strip()
            if sub.lower() not in _ALLOWED_SUBSECTIONS:
                errors.append(
                    f"CHANGELOG.md:{idx}: invalid Keep a Changelog subsection `{sub}` "
                    "(use Added/Changed/Deprecated/Removed/Fixed/Security or PT-BR equivalents)"
                )
            continue

        if current_version is not None and _BULLET_RE.match(raw_line):
            current_has_bullet = True

    _close_section()

    if not has_title:
        errors.insert(0, "CHANGELOG.md:1: missing top-level `# Changelog` heading")

    return errors


def check_repo(root: Path) -> tuple[int, str]:
    """Validate `root/CHANGELOG.md`; return `(exit_code, message)`."""
    root_resolved = root.resolve()
    target = root / "CHANGELOG.md"

    if target.is_symlink() or os.path.islink(target):
        return 1, "CHANGELOG SANITY FAILED: `CHANGELOG.md` must not be a symlink"
    if not target.exists():
        return 0, "CHANGELOG SANITY SKIPPED (CHANGELOG.md not present)"
    try:
        resolved = target.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return 1, "CHANGELOG SANITY FAILED: `CHANGELOG.md` escapes repository root"
    if not resolved.is_file():
        return 1, "CHANGELOG SANITY FAILED: `CHANGELOG.md` is not a regular file"

    try:
        text = resolved.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return 1, f"CHANGELOG SANITY FAILED: cannot read `CHANGELOG.md` ({exc})"

    errors = _validate_changelog_text(text)
    if errors:
        body = "\n".join(f"  {err}" for err in errors)
        return 1, f"CHANGELOG SANITY FAILED ({len(errors)} problem(s)):\n{body}"
    return 0, "CHANGELOG SANITY PASSED"


def _parse_args(argv: Sequence[str]) -> Path | None:
    parser = argparse.ArgumentParser(prog="check_changelog.py", add_help=False)
    parser.add_argument("--repo-root", type=Path, default=None)
    try:
        parsed, unknown = parser.parse_known_args(list(argv))
    except SystemExit:
        return None
    if unknown:
        return None
    return Path.cwd() if parsed.repo_root is None else parsed.repo_root


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    root = _parse_args(args)
    if root is None:
        print(USAGE, file=sys.stderr)
        return 2
    code, message = check_repo(root)
    stream = sys.stdout if code == 0 else sys.stderr
    print(message, file=stream)
    return code


if __name__ == "__main__":
    sys.exit(main())
