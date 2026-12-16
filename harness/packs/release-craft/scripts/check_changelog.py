"""Validates CHANGELOG.md, version parity, and SemVer bump rules (stdlib only)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re

# Bandit B404: only `git` commands run, with fixed argv lists and no shell.
import subprocess  # nosec B404
import sys
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

USAGE = (
    "usage: check_changelog.py [--repo-root DIR] "
    "[--check-version-sync] [--require-bump] [--base-ref REF]"
)

_MAX_FILE_BYTES = 1_048_576
GIT_TIMEOUT = 15
_DEFAULT_BASE_REFS = ("origin/main", "main", "origin/master", "master")
_BASE_REF_RE = re.compile(r"^[A-Za-z0-9_./-]+$")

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
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_BRACKET_H2_RE = re.compile(r"^##\s+\[([^\]]+)\](.*)$")
_DATE_SUFFIX_RE = re.compile(
    r"^\s*-\s*(\d{4}-\d{2}-\d{2})(?:\s+\[(?:yanked|retirado)\])?\s*$", re.I
)
_BULLET_RE = re.compile(r"^\s*[-*]\s+\S")

_KIT_VERSION_RE = re.compile(r'^KIT_VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
_README_VER_RE = re.compile(
    r"(?:vers[aã]o|version)\s+\*\*([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?)\*\*",
    re.IGNORECASE,
)
_TEMPLATE_CONST_VER_RE = {
    "ROOT_PLUGIN_JSON": re.compile(r'ROOT_PLUGIN_JSON\s*=.*?"version"\s*:\s*"([^"]+)"', re.DOTALL),
    "PLUGIN_MANIFEST_JSON": re.compile(
        r'PLUGIN_MANIFEST_JSON\s*=.*?"version"\s*:\s*"([^"]+)"', re.DOTALL
    ),
}

_FEAT_HEADER_RE = re.compile(r"^feat(?:\([^)]*\))?(!)?:", re.IGNORECASE)
_BREAKING_HEADER_RE = re.compile(r"^[a-z]+(?:\([^)]*\))?!:", re.IGNORECASE)
_FIX_HEADER_RE = re.compile(r"^fix(?:\([^)]*\))?:", re.IGNORECASE)
_MINOR_ADDED_PREFIXES = ("harness/packs/", "plugin/skills/", "plugin/agents/")
_PRODUCT_SURFACE_PREFIXES = ("scripts/harness/", "harness/packs/", "plugin/", "src/", "app/")

GitRunner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _run_git(args: list[str], repo_root: Path) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.fsmonitor=false", "-C", str(repo_root), *args]
    try:
        # Bandit B603, B607: fixed `git` argv without a shell and with explicit timeout.
        return subprocess.run(  # nosec B603 B607
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def _parse_semver(version: str) -> tuple[int, int, int, int, str] | None:
    match = _SEMVER_RE.match(version.strip())
    if match is None:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre = match.group(4) or ""
    is_stable = 1 if not pre else 0
    return (major, minor, patch, is_stable, pre)


def _extract_top_release_version(text: str) -> tuple[str | None, bool]:
    """Return `(first_released_semver, saw_unreleased)` from CHANGELOG text."""
    in_fence = False
    saw_unreleased = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("## "):
            continue
        match = _BRACKET_H2_RE.match(stripped)
        if match is None:
            continue
        ver = match.group(1).strip()
        if ver.lower() in _UNRELEASED_TOKENS:
            saw_unreleased = True
            continue
        if _SEMVER_RE.match(ver) is not None:
            return ver, saw_unreleased
    return None, saw_unreleased


def _safe_read_text(root_resolved: Path, rel_path: str) -> tuple[str | None, str | None]:
    target = root_resolved / rel_path
    if target.is_symlink() or os.path.islink(target):
        return None, f"`{rel_path}` must not be a symlink"
    if not target.exists():
        return None, None
    try:
        resolved = target.resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return None, f"`{rel_path}` escapes repository root"
    if not resolved.is_file():
        return None, f"`{rel_path}` is not a regular file"
    try:
        size = resolved.stat().st_size
        if size > _MAX_FILE_BYTES:
            return None, f"`{rel_path}` is too large ({size} bytes > {_MAX_FILE_BYTES})"
        return resolved.read_text(encoding="utf-8-sig"), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read `{rel_path}` ({exc})"


def _collect_manifest_versions(root_resolved: Path) -> tuple[dict[str, str], list[str]]:
    versions: dict[str, str] = {}
    errors: list[str] = []

    pyproject_text, err = _safe_read_text(root_resolved, "pyproject.toml")
    if err:
        errors.append(err)
    elif pyproject_text is not None:
        try:
            data = tomllib.loads(pyproject_text)
            proj = data.get("project")
            if isinstance(proj, dict):
                ver = cast(dict[str, object], proj).get("version")
                if isinstance(ver, str) and ver.strip():
                    versions["pyproject.toml"] = ver.strip()
        except tomllib.TOMLDecodeError as exc:
            errors.append(f"cannot parse `pyproject.toml`: {exc}")

    json_candidates = ["package.json", "plugin/plugin.json"]
    for plugin_dir_manifest in sorted(root_resolved.glob("*-plugin/plugin.json")):
        if plugin_dir_manifest.parent.is_symlink() or os.path.islink(plugin_dir_manifest.parent):
            continue
        json_candidates.append(plugin_dir_manifest.relative_to(root_resolved).as_posix())

    for json_rel in json_candidates:
        raw, err = _safe_read_text(root_resolved, json_rel)
        if err:
            errors.append(err)
            continue
        if raw is None:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            errors.append(f"cannot parse `{json_rel}`: {exc}")
            continue
        if isinstance(parsed, dict):
            ver = cast(dict[str, object], parsed).get("version")
            if isinstance(ver, str) and ver.strip():
                versions[json_rel] = ver.strip()

    doctor_text, err = _safe_read_text(root_resolved, "scripts/harness/doctor.py")
    if err:
        errors.append(err)
    elif doctor_text is not None:
        match = _KIT_VERSION_RE.search(doctor_text)
        if match:
            versions["scripts/harness/doctor.py"] = match.group(1).strip()

    readme_text, err = _safe_read_text(root_resolved, "README.md")
    if err:
        errors.append(err)
    elif readme_text is not None:
        match = _README_VER_RE.search(readme_text)
        if match:
            versions["README.md"] = match.group(1).strip()

    claude_tpl_text, err = _safe_read_text(root_resolved, "tools/_claude_templates.py")
    if err:
        errors.append(err)
    elif claude_tpl_text is not None:
        for const_name, pattern in _TEMPLATE_CONST_VER_RE.items():
            match = pattern.search(claude_tpl_text)
            if match:
                versions[f"tools/_claude_templates.py:{const_name}"] = match.group(1).strip()

    openbot_text, err = _safe_read_text(root_resolved, "tools/export_openbot.py")
    if err:
        errors.append(err)
    elif openbot_text is not None:
        match = _TEMPLATE_CONST_VER_RE["PLUGIN_MANIFEST_JSON"].search(openbot_text)
        if match:
            versions["tools/export_openbot.py:PLUGIN_MANIFEST_JSON"] = match.group(1).strip()

    return versions, errors


def _validate_version_sync(root_resolved: Path, changelog_text: str) -> list[str]:
    top_ver, saw_unreleased = _extract_top_release_version(changelog_text)
    versions, errors = _collect_manifest_versions(root_resolved)
    if errors:
        return errors
    if top_ver is None:
        if versions and saw_unreleased:
            return [
                "CHANGELOG.md has only `[Unreleased]` "
                "(no released SemVer section matching manifests)"
            ]
        if versions:
            return ["CHANGELOG.md has no released SemVer section matching manifests"]
        return []

    mismatches = [
        f"{label} declares `{found}`, expected `{top_ver}` from CHANGELOG.md"
        for label, found in sorted(versions.items())
        if found != top_ver
    ]
    return mismatches


def _resolve_base_ref(
    root_resolved: Path, base_ref: str | None, git_runner: GitRunner
) -> str | None:
    candidates: list[str] = []
    if base_ref is not None:
        clean = base_ref.strip()
        if not clean or clean.startswith("-") or ".." in clean or not _BASE_REF_RE.match(clean):
            return None
        candidates.append(clean)
    else:
        gh_base = os.environ.get("GITHUB_BASE_REF", "").strip()
        if (
            gh_base
            and not gh_base.startswith("-")
            and ".." not in gh_base
            and _BASE_REF_RE.match(gh_base)
        ):
            candidates.extend([f"origin/{gh_base}", gh_base])
        candidates.extend(_DEFAULT_BASE_REFS)

    for candidate in candidates:
        proc = git_runner(["rev-parse", "--verify", candidate], root_resolved)
        if proc.returncode == 0 and proc.stdout.strip():
            return candidate
    return None


def _git_lines(args: list[str], root_resolved: Path, git_runner: GitRunner) -> set[str]:
    proc = git_runner(args, root_resolved)
    if proc.returncode != 0:
        return set()
    return {line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()}


def _extract_version_from_blob(rel_path: str, blob_text: str) -> str | None:
    if rel_path == "CHANGELOG.md":
        ver, _ = _extract_top_release_version(blob_text)
        return ver
    if rel_path == "pyproject.toml":
        try:
            data = tomllib.loads(blob_text)
        except tomllib.TOMLDecodeError:
            return None
        proj = data.get("project")
        if isinstance(proj, dict):
            ver = cast(dict[str, object], proj).get("version")
            return ver.strip() if isinstance(ver, str) and ver.strip() else None
        return None
    if rel_path in ("package.json", "plugin/plugin.json"):
        try:
            parsed = json.loads(blob_text)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            ver = cast(dict[str, object], parsed).get("version")
            return ver.strip() if isinstance(ver, str) and ver.strip() else None
        return None
    if rel_path == "scripts/harness/doctor.py":
        match = _KIT_VERSION_RE.search(blob_text)
        return match.group(1).strip() if match else None
    return None


def _read_base_version(merge_base: str, root_resolved: Path, git_runner: GitRunner) -> str | None:
    for rel_path in (
        "CHANGELOG.md",
        "pyproject.toml",
        "package.json",
        "plugin/plugin.json",
        "scripts/harness/doctor.py",
    ):
        proc = git_runner(["show", f"{merge_base}:{rel_path}"], root_resolved)
        if proc.returncode != 0 or not proc.stdout:
            continue
        ver = _extract_version_from_blob(rel_path, proc.stdout)
        if ver and _parse_semver(ver) is not None:
            return ver
    return None


def _read_current_version(root_resolved: Path, changelog_text: str) -> str | None:
    top_ver, _ = _extract_top_release_version(changelog_text)
    if top_ver and _parse_semver(top_ver) is not None:
        return top_ver
    versions, _ = _collect_manifest_versions(root_resolved)
    for key in (
        "pyproject.toml",
        "package.json",
        "plugin/plugin.json",
        "scripts/harness/doctor.py",
    ):
        ver = versions.get(key)
        if ver and _parse_semver(ver) is not None:
            return ver
    return next(iter(versions.values()), None)


def _validate_version_bump(
    root_resolved: Path,
    changelog_text: str,
    *,
    base_ref: str | None,
    git_runner: GitRunner,
) -> list[str]:
    head_proc = git_runner(["rev-parse", "HEAD"], root_resolved)
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return []
    head_sha = head_proc.stdout.strip()

    resolved_ref = _resolve_base_ref(root_resolved, base_ref, git_runner)
    if resolved_ref is None:
        return []

    mb_proc = git_runner(["merge-base", resolved_ref, "HEAD"], root_resolved)
    if mb_proc.returncode != 0 or not mb_proc.stdout.strip():
        return []
    merge_base = mb_proc.stdout.strip()

    unstaged = _git_lines(["diff", "--name-only", "HEAD"], root_resolved, git_runner)
    staged = _git_lines(["diff", "--name-only", "--cached"], root_resolved, git_runner)
    if merge_base == head_sha and not unstaged and not staged:
        return []

    commits_text = ""
    commit_diff: set[str] = set()
    added_files: set[str] = set()
    if merge_base != head_sha:
        log_proc = git_runner(["log", "--format=%s%n%b", f"{merge_base}..HEAD"], root_resolved)
        if log_proc.returncode == 0:
            commits_text = log_proc.stdout
        commit_diff = _git_lines(
            ["diff", "--name-only", f"{merge_base}...HEAD"], root_resolved, git_runner
        )
        added_files = _git_lines(
            ["diff", "--name-only", "--diff-filter=A", f"{merge_base}...HEAD"],
            root_resolved,
            git_runner,
        )

    staged_added = _git_lines(
        ["diff", "--name-only", "--diff-filter=A", "--cached"], root_resolved, git_runner
    )
    all_added = added_files | staged_added
    all_changed = commit_diff | unstaged | staged

    needs_minor = any(path.startswith(_MINOR_ADDED_PREFIXES) for path in all_added)
    has_fix_commit = False
    for raw_line in commits_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if (
            _FEAT_HEADER_RE.match(line)
            or _BREAKING_HEADER_RE.match(line)
            or "BREAKING CHANGE:" in line
        ):
            needs_minor = True
        elif _FIX_HEADER_RE.match(line):
            has_fix_commit = True

    touches_product = any(path.startswith(_PRODUCT_SURFACE_PREFIXES) for path in all_changed)
    needs_patch = ("CHANGELOG.md" in all_changed) or (has_fix_commit and touches_product)

    if not needs_minor and not needs_patch:
        return []

    base_ver = _read_base_version(merge_base, root_resolved, git_runner)
    cur_ver = _read_current_version(root_resolved, changelog_text)
    if base_ver is None or cur_ver is None:
        return []

    base_parsed = _parse_semver(base_ver)
    cur_parsed = _parse_semver(cur_ver)
    if base_parsed is None or cur_parsed is None:
        return []

    base_major, base_minor, _, _, _ = base_parsed
    cur_major, cur_minor, _, _, _ = cur_parsed

    if needs_minor:
        if (cur_major, cur_minor) <= (base_major, base_minor):
            return [
                f"MINOR (or MAJOR) version bump required against `{resolved_ref}` ({base_ver}): "
                f"found `{cur_ver}` after `feat`/breaking/new pack-skill-agent changes; "
                f"bump to at least `{base_major}.{base_minor + 1}.0`."
            ]
        return []

    if cur_parsed <= base_parsed:
        return [
            f"PATCH (or higher) version bump required against `{resolved_ref}` ({base_ver}): "
            f"found `{cur_ver}` after product `fix` or `CHANGELOG.md` update; "
            "increment the SemVer version and update CHANGELOG.md/manifests."
        ]
    return []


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


def check_repo(
    root: Path,
    *,
    check_version_sync: bool = False,
    require_bump: bool = False,
    base_ref: str | None = None,
    git_runner: GitRunner = _run_git,
) -> tuple[int, str]:
    """Validate `root/CHANGELOG.md` plus optional version-sync and bump rules."""
    root_resolved = root.resolve()
    text, err = _safe_read_text(root_resolved, "CHANGELOG.md")
    if err is not None:
        return 1, f"CHANGELOG SANITY FAILED: {err}"
    if text is None:
        return 0, "CHANGELOG SANITY SKIPPED (CHANGELOG.md not present)"

    errors = _validate_changelog_text(text)
    if not errors and check_version_sync:
        errors.extend(_validate_version_sync(root_resolved, text))
    if not errors and require_bump:
        errors.extend(
            _validate_version_bump(root_resolved, text, base_ref=base_ref, git_runner=git_runner)
        )

    if errors:
        body = "\n".join(f"  {item}" for item in errors)
        return 1, f"CHANGELOG SANITY FAILED ({len(errors)} problem(s)):\n{body}"
    return 0, "CHANGELOG SANITY PASSED"


def _parse_args(argv: Sequence[str]) -> argparse.Namespace | None:
    parser = argparse.ArgumentParser(prog="check_changelog.py", add_help=False)
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--check-version-sync", action="store_true")
    parser.add_argument("--require-bump", action="store_true")
    parser.add_argument("--base-ref", default=None)
    try:
        parsed, unknown = parser.parse_known_args(list(argv))
    except SystemExit:
        return None
    if unknown:
        return None
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_args(args)
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return 2
    root = Path.cwd() if parsed.repo_root is None else parsed.repo_root
    code, message = check_repo(
        root,
        check_version_sync=bool(parsed.check_version_sync),
        require_bump=bool(parsed.require_bump),
        base_ref=parsed.base_ref,
    )
    stream = sys.stdout if code == 0 else sys.stderr
    print(message, file=stream)
    return code


if __name__ == "__main__":
    sys.exit(main())
