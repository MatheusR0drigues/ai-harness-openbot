"""Deterministic stdlib-only CLI for multi-repository ecosystem audit and delivery.

Provides four subcommands:
- `gh-issues`: read-only GitHub issue/label collection with per-user in-memory token isolation,
  secret redaction, untrusted-data framing, and anti-EchoLeak neutralization.
- `git-parity`: read-only local/remote Git parity inspection across repositories.
- `batch-plan`: deterministic Code/IaC batch partitioning, single-writer hotspot serialization,
  worktree path planning, and topological rollout ordering from `audit-candidates.json` v1.0.
- `cleanup-worktrees`: safe worktree removal defaulting to `--dry-run`, validated against
  `git worktree list --porcelain` and using only `git worktree remove`, `git branch -d`, and prune.
"""

from __future__ import annotations

import argparse
import heapq
import json
import os
import re

# Bandit B404: only fixed-argv `git` and `gh` invocations without shell=True.
import subprocess  # nosec B404
import sys
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol, TypedDict, cast

MAX_MANIFEST_BYTES = 262_144
DEFAULT_GH_LIMIT = 100
MAX_GH_LIMIT = 500
DEFAULT_GH_TIMEOUT = 30
DEFAULT_GIT_TIMEOUT = 20
DEFAULT_CLEANUP_TIMEOUT = 30

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_GH_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
_FORGED_DELIM_RE = re.compile(r"\[(/?)UNTRUSTED-GITHUB-DATA\]", re.IGNORECASE)
_REMOTE_MD_IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\(\s*<?(?:https?:)?//[^)\s>]+(?:\s+[^)]*)?>?\s*\)", re.IGNORECASE
)
_ACTIVE_HTML_TAG_RE = re.compile(r"<(iframe|script|img)\b", re.IGNORECASE)

_BIDI_AND_ZERO_WIDTH = frozenset(
    {
        "\ufeff",
        "\u200b",
        "\u200c",
        "\u200d",
        "\u200e",
        "\u200f",
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2060",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    }
)

_REQUIRED_CANDIDATE_FIELDS = (
    "id",
    "repo",
    "issue_number",
    "issue_url",
    "severity",
    "axis",
    "batch",
    "touched_files",
    "cross_repo_deps",
    "rollout_notes",
)


class EcosystemOpsError(RuntimeError):
    """Sanitized operational or validation failure in ecosystem_ops."""


class SubprocessRunner(Protocol):
    """Callable interface for running subprocesses deterministically."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[str]: ...


class CandidateRecord(TypedDict):
    """Validated candidate item from `audit-candidates.json` v1.0."""

    id: str
    repo: str
    issue_number: int
    issue_url: str
    severity: str
    axis: str
    batch: str
    touched_files: list[str]
    cross_repo_deps: list[str]
    rollout_notes: str


class SerializationEdge(TypedDict):
    """Single-writer serialization edge between two candidates."""

    from_id: str
    to_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class WorktreeEntry:
    """Parsed entry from `git worktree list --porcelain`."""

    path: Path
    head: str
    branch: str | None
    is_main: bool


def _default_subprocess_runner(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    # Bandit B603, B607: fixed argv list without shell=True; explicit timeout.
    return subprocess.run(  # nosec B603 B607
        list(argv),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def sanitize_secrets(text: str, secrets: Sequence[str]) -> str:
    """Replace literal and URL-encoded secret occurrences in `text` with `[REDACTED]`."""
    cleaned = text
    for secret in secrets:
        if not secret:
            continue
        encoded = urllib.parse.quote(secret, safe="")
        if encoded and encoded != secret:
            cleaned = cleaned.replace(encoded, "[REDACTED]")
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def sanitize_untrusted_text(text: str) -> str:
    """Strip dangerous control/bidi/BOM/tag chars, escape delimiters, and block EchoLeak."""
    filtered_chars: list[str] = []
    for ch in text:
        if ch in _BIDI_AND_ZERO_WIDTH:
            continue
        code = ord(ch)
        if code < 0x20 and ch not in ("\n", "\t"):
            continue
        if code == 0x7F or 0xE0000 <= code <= 0xE007F:
            continue
        filtered_chars.append(ch)
    cleaned = "".join(filtered_chars)
    cleaned = _FORGED_DELIM_RE.sub(
        lambda m: f"[{m.group(1)}ESCAPED-UNTRUSTED-GITHUB-DATA]",
        cleaned,
    )
    cleaned = _REMOTE_MD_IMAGE_RE.sub("[NEUTRALIZED-REMOTE-IMAGE]", cleaned)
    cleaned = _ACTIVE_HTML_TAG_RE.sub(lambda m: f"&lt;{m.group(1)}", cleaned)
    return cleaned


def wrap_untrusted_github(text: str) -> str:
    """Sanitize external GitHub text and wrap in untrusted data delimiters."""
    return f"[UNTRUSTED-GITHUB-DATA]\n{sanitize_untrusted_text(text)}\n[/UNTRUSTED-GITHUB-DATA]"


def _ambient_secrets() -> tuple[str, ...]:
    secrets: list[str] = []
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(key, "")
        if val:
            secrets.append(val)
    return tuple(dict.fromkeys(secrets))


def _run_cmd(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: int,
    secrets: Sequence[str] = (),
    redact_stdout: bool = True,
    runner: SubprocessRunner = _default_subprocess_runner,
) -> subprocess.CompletedProcess[str]:
    all_secrets = tuple(dict.fromkeys((*secrets, *_ambient_secrets())))
    try:
        proc = runner(argv, cwd=cwd, env=env, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        safe_exc = sanitize_secrets(str(exc), all_secrets)
        raise EcosystemOpsError(f"subprocess failed: {safe_exc}") from None
    raw_stdout = proc.stdout or ""
    safe_stdout = sanitize_secrets(raw_stdout, all_secrets) if redact_stdout else raw_stdout
    return subprocess.CompletedProcess(
        args=proc.args,
        returncode=proc.returncode,
        stdout=safe_stdout,
        stderr=sanitize_secrets(proc.stderr or "", all_secrets),
    )


def _validate_gh_user(gh_user: str | None) -> str | None:
    if gh_user is None:
        return None
    cleaned = gh_user.strip()
    if not cleaned or not _GH_USER_RE.match(cleaned):
        raise EcosystemOpsError(f"invalid --gh-user `{gh_user}`")
    return cleaned


def _resolve_gh_token(
    gh_user: str,
    *,
    timeout: int,
    runner: SubprocessRunner,
) -> str:
    proc = _run_cmd(
        ["gh", "auth", "token", "--user", gh_user],
        timeout=timeout,
        redact_stdout=False,
        runner=runner,
    )
    if proc.returncode != 0:
        safe_stdout = sanitize_secrets(proc.stdout, _ambient_secrets())
        detail = proc.stderr.strip() or safe_stdout.strip() or f"exit {proc.returncode}"
        raise EcosystemOpsError(f"gh auth token failed for `{gh_user}`: {detail}")
    token = proc.stdout.strip()
    if not token:
        raise EcosystemOpsError(f"gh auth token returned empty token for `{gh_user}`")
    return token


def _parse_comma_list(raw: str, flag_name: str) -> list[str]:
    items = [part.strip() for part in raw.split(",")]
    if not raw.strip() or any(not item for item in items):
        raise EcosystemOpsError(f"{flag_name} must be a non-empty comma-separated list")
    return items


def _validate_repo_slug(slug: str) -> None:
    if not _REPO_SLUG_RE.match(slug):
        raise EcosystemOpsError(f"invalid repository slug `{slug}` (expected owner/repo)")
    owner, _, name = slug.partition("/")
    if (
        owner in (".", "..")
        or name in (".", "..")
        or ".." in slug
        or owner.startswith("-")
        or name.startswith("-")
    ):
        raise EcosystemOpsError(f"invalid repository slug `{slug}` (expected owner/repo)")


def _validate_repo_slugs(raw_repos: str) -> list[str]:
    slugs = _parse_comma_list(raw_repos, "--repos")
    for slug in slugs:
        _validate_repo_slug(slug)
    return slugs


def _extract_label_name(label_item: object) -> str:
    if isinstance(label_item, dict):
        label_dict = cast(dict[str, object], label_item)
        name_val = label_dict.get("name", "")
        return str(name_val) if name_val is not None else ""
    if isinstance(label_item, str):
        return label_item
    return ""


def collect_gh_issues(
    *,
    repos: Sequence[str],
    gh_user: str | None = None,
    state: str = "open",
    limit: int = DEFAULT_GH_LIMIT,
    timeout: int = DEFAULT_GH_TIMEOUT,
    runner: SubprocessRunner = _default_subprocess_runner,
) -> dict[str, object]:
    """Collect GitHub issues and labels read-only with token isolation and sanitization."""
    if not repos:
        raise EcosystemOpsError("--repos must contain at least one owner/repo slug")
    for slug in repos:
        _validate_repo_slug(slug)
    if limit < 1 or limit > MAX_GH_LIMIT:
        raise EcosystemOpsError(f"--limit must be between 1 and {MAX_GH_LIMIT}")
    if timeout <= 0:
        raise EcosystemOpsError("--timeout must be a positive integer")
    valid_user = _validate_gh_user(gh_user)

    sub_env: dict[str, str] | None = None
    secrets: tuple[str, ...] = ()
    if valid_user is not None:
        token = _resolve_gh_token(valid_user, timeout=timeout, runner=runner)
        sub_env = {**os.environ, "GH_TOKEN": token}
        sub_env.pop("GITHUB_TOKEN", None)
        secrets = (token,)

    repo_results: list[dict[str, object]] = []
    for slug in repos:
        issue_proc = _run_cmd(
            [
                "gh",
                "issue",
                "list",
                "--repo",
                slug,
                "--state",
                state,
                "--limit",
                str(limit),
                "--json",
                "number,title,body,url,labels,state,updatedAt",
            ],
            env=sub_env,
            timeout=timeout,
            secrets=secrets,
            runner=runner,
        )
        if issue_proc.returncode != 0:
            detail = issue_proc.stderr.strip() or issue_proc.stdout.strip() or "unknown error"
            raise EcosystemOpsError(f"gh issue list failed for `{slug}`: {detail}")

        label_proc = _run_cmd(
            [
                "gh",
                "label",
                "list",
                "--repo",
                slug,
                "--limit",
                "100",
                "--json",
                "name,description",
            ],
            env=sub_env,
            timeout=timeout,
            secrets=secrets,
            runner=runner,
        )
        if label_proc.returncode != 0:
            detail = label_proc.stderr.strip() or label_proc.stdout.strip() or "unknown error"
            raise EcosystemOpsError(f"gh label list failed for `{slug}`: {detail}")

        try:
            raw_issues = json.loads(issue_proc.stdout)
            raw_labels = json.loads(label_proc.stdout)
        except json.JSONDecodeError as exc:
            raise EcosystemOpsError(f"invalid JSON from gh CLI for `{slug}`: {exc.msg}") from None

        if not isinstance(raw_issues, list) or not isinstance(raw_labels, list):
            raise EcosystemOpsError(f"unexpected non-list JSON from gh CLI for `{slug}`")

        issues_out: list[dict[str, object]] = []
        for item_obj in cast(list[object], raw_issues):
            if not isinstance(item_obj, dict):
                continue
            item = cast(dict[str, object], item_obj)
            raw_item_labels = item.get("labels", [])
            label_list = (
                cast(list[object], raw_item_labels) if isinstance(raw_item_labels, list) else []
            )
            num_obj = item.get("number", 0)
            number = num_obj if isinstance(num_obj, int) and not isinstance(num_obj, bool) else 0
            issues_out.append(
                {
                    "number": number,
                    "url": str(item.get("url") or ""),
                    "state": str(item.get("state") or ""),
                    "updated_at": str(item.get("updatedAt") or item.get("updated_at") or ""),
                    "title": wrap_untrusted_github(str(item.get("title") or "")),
                    "body": wrap_untrusted_github(str(item.get("body") or "")),
                    "labels": [wrap_untrusted_github(_extract_label_name(lb)) for lb in label_list],
                }
            )

        labels_out: list[dict[str, object]] = []
        for lbl_obj in cast(list[object], raw_labels):
            if not isinstance(lbl_obj, dict):
                continue
            lbl = cast(dict[str, object], lbl_obj)
            labels_out.append(
                {
                    "name": wrap_untrusted_github(str(lbl.get("name") or "")),
                    "description": wrap_untrusted_github(str(lbl.get("description") or "")),
                }
            )

        repo_results.append({"repo": slug, "issues": issues_out, "labels": labels_out})

    return {"command": "gh-issues", "repos": repo_results}


def _validate_safe_dir(raw_dir: str, label: str) -> Path:
    raw_path = Path(raw_dir)
    if raw_path.is_symlink():
        raise EcosystemOpsError(f"{label} `{raw_dir}` must not be a symlink")
    if not raw_path.exists() or not raw_path.is_dir():
        raise EcosystemOpsError(f"{label} `{raw_dir}` does not exist or is not a directory")
    resolved = raw_path.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise EcosystemOpsError(f"{label} `{raw_dir}` resolved path is invalid")
    return resolved


def _git_cmd(
    repo_dir: Path,
    args: Sequence[str],
    *,
    timeout: int,
    env: Mapping[str, str] | None = None,
    secrets: Sequence[str] = (),
    runner: SubprocessRunner = _default_subprocess_runner,
) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.fsmonitor=false", "-C", str(repo_dir), *args]
    return _run_cmd(cmd, env=env, timeout=timeout, secrets=secrets, runner=runner)


def _parse_worktree_porcelain(stdout: str, repo_resolved: Path) -> list[WorktreeEntry]:
    entries: list[WorktreeEntry] = []
    current_path: Path | None = None
    current_head = ""
    current_branch: str | None = None

    def _flush() -> None:
        nonlocal current_path, current_head, current_branch
        if current_path is None:
            return
        resolved = current_path.resolve()
        is_main = len(entries) == 0 or resolved == repo_resolved
        entries.append(
            WorktreeEntry(
                path=resolved,
                head=current_head,
                branch=current_branch,
                is_main=is_main,
            )
        )
        current_path = None
        current_head = ""
        current_branch = None

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            _flush()
            continue
        if line.startswith("worktree "):
            _flush()
            current_path = Path(line[len("worktree ") :].strip())
        elif line.startswith("HEAD "):
            current_head = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            current_branch = line[len("branch ") :].strip()

    _flush()
    return entries


def check_git_parity(
    *,
    repo_dirs: Sequence[str],
    gh_user: str | None = None,
    remote_check: bool = False,
    timeout: int = DEFAULT_GIT_TIMEOUT,
    runner: SubprocessRunner = _default_subprocess_runner,
) -> dict[str, object]:
    """Inspect local and optional remote Git parity read-only without mutating refs."""
    if not repo_dirs:
        raise EcosystemOpsError("--repos must contain at least one directory path")
    if timeout <= 0:
        raise EcosystemOpsError("--timeout must be a positive integer")
    valid_user = _validate_gh_user(gh_user)

    resolved_dirs = [_validate_safe_dir(raw_dir, "repository directory") for raw_dir in repo_dirs]

    sub_env: dict[str, str] | None = None
    secrets: tuple[str, ...] = ()
    if remote_check and valid_user is not None:
        token = _resolve_gh_token(valid_user, timeout=timeout, runner=runner)
        sub_env = {**os.environ, "GH_TOKEN": token, "GIT_TERMINAL_PROMPT": "0"}
        sub_env.pop("GITHUB_TOKEN", None)
        secrets = (token,)
    elif remote_check:
        sub_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

    results: list[dict[str, object]] = []
    for repo_dir in resolved_dirs:
        branch_proc = _git_cmd(
            repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=timeout, runner=runner
        )
        if branch_proc.returncode != 0:
            raise EcosystemOpsError(
                f"git rev-parse branch failed in `{repo_dir}`: {branch_proc.stderr.strip()}"
            )
        branch = branch_proc.stdout.strip()

        head_proc = _git_cmd(repo_dir, ["rev-parse", "HEAD"], timeout=timeout, runner=runner)
        if head_proc.returncode != 0:
            raise EcosystemOpsError(
                f"git rev-parse HEAD failed in `{repo_dir}`: {head_proc.stderr.strip()}"
            )
        head_sha = head_proc.stdout.strip()

        origin_proc = _git_cmd(
            repo_dir, ["rev-parse", "--verify", "origin/main"], timeout=timeout, runner=runner
        )
        origin_main_sha: str | None = (
            origin_proc.stdout.strip() if origin_proc.returncode == 0 else None
        )

        behind = 0
        ahead = 0
        if origin_main_sha is not None:
            counts_proc = _git_cmd(
                repo_dir,
                ["rev-list", "--left-right", "--count", "origin/main...HEAD"],
                timeout=timeout,
                runner=runner,
            )
            if counts_proc.returncode != 0:
                raise EcosystemOpsError(
                    f"git rev-list failed in `{repo_dir}`: {counts_proc.stderr.strip()}"
                )
            parts = counts_proc.stdout.strip().split()
            if len(parts) != 2:
                raise EcosystemOpsError(f"unexpected rev-list output in `{repo_dir}`")
            behind = int(parts[0])
            ahead = int(parts[1])

        status_proc = _git_cmd(repo_dir, ["status", "--short"], timeout=timeout, runner=runner)
        if status_proc.returncode != 0:
            raise EcosystemOpsError(
                f"git status failed in `{repo_dir}`: {status_proc.stderr.strip()}"
            )
        dirty_files = [line for line in status_proc.stdout.splitlines() if line.strip()]
        dirty = bool(dirty_files)

        wt_proc = _git_cmd(
            repo_dir, ["worktree", "list", "--porcelain"], timeout=timeout, runner=runner
        )
        if wt_proc.returncode != 0:
            raise EcosystemOpsError(
                f"git worktree list failed in `{repo_dir}`: {wt_proc.stderr.strip()}"
            )
        worktrees = [
            {
                "path": str(entry.path),
                "head": entry.head,
                "branch": entry.branch,
                "is_main": entry.is_main,
            }
            for entry in _parse_worktree_porcelain(wt_proc.stdout, repo_dir)
        ]

        remote_main_sha: str | None = None
        if remote_check:
            ls_proc = _git_cmd(
                repo_dir,
                ["ls-remote", "origin", "refs/heads/main"],
                timeout=timeout,
                env=sub_env,
                secrets=secrets,
                runner=runner,
            )
            if ls_proc.returncode != 0:
                detail = ls_proc.stderr.strip() or ls_proc.stdout.strip() or "unknown error"
                raise EcosystemOpsError(f"git ls-remote failed in `{repo_dir}`: {detail}")
            first_line = ls_proc.stdout.strip().splitlines()[0] if ls_proc.stdout.strip() else ""
            remote_main_sha = first_line.split()[0] if first_line else None

        parity_ok = branch == "main" and not dirty and ahead == 0 and behind == 0
        if remote_check:
            parity_ok = parity_ok and remote_main_sha == head_sha

        results.append(
            {
                "path": str(repo_dir),
                "branch": branch,
                "head_sha": head_sha,
                "origin_main_sha": origin_main_sha,
                "remote_main_sha": remote_main_sha,
                "ahead": ahead,
                "behind": behind,
                "dirty": dirty,
                "dirty_files": dirty_files,
                "worktrees": worktrees,
                "parity_ok": parity_ok,
            }
        )

    return {"command": "git-parity", "repos": results}


def _validate_relative_touched_file(raw_path: object, candidate_id: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise EcosystemOpsError(f"candidate `{candidate_id}` has empty touched_files entry")
    if "\\" in raw_path:
        raise EcosystemOpsError(
            f"candidate `{candidate_id}` touched_files `{raw_path}` must not contain backslashes"
        )
    if raw_path.startswith("/") or (
        len(raw_path) >= 2 and raw_path[1] == ":" and raw_path[0].isalpha()
    ):
        raise EcosystemOpsError(
            f"candidate `{candidate_id}` touched_files `{raw_path}` must be relative"
        )
    posix = PurePosixPath(raw_path)
    normalized = posix.as_posix()
    if posix.is_absolute() or ".." in posix.parts or normalized == ".":
        raise EcosystemOpsError(
            f"candidate `{candidate_id}` touched_files `{raw_path}` contains forbidden traversal"
        )
    return normalized


def _validate_candidate(raw_obj: object, index: int) -> CandidateRecord:
    if not isinstance(raw_obj, dict):
        raise EcosystemOpsError(f"candidate at index {index} must be a JSON object")
    cand = cast(dict[str, object], raw_obj)
    for field in _REQUIRED_CANDIDATE_FIELDS:
        if field not in cand:
            raise EcosystemOpsError(f"candidate at index {index} missing required field `{field}`")

    cand_id = cand["id"]
    if not isinstance(cand_id, str) or not cand_id.strip():
        raise EcosystemOpsError(f"candidate at index {index} has invalid `id`")

    repo = cand["repo"]
    if not isinstance(repo, str):
        raise EcosystemOpsError(f"candidate `{cand_id}` has invalid `repo` slug")
    _validate_repo_slug(repo)

    issue_number = cand["issue_number"]
    if not isinstance(issue_number, int) or isinstance(issue_number, bool) or issue_number < 0:
        raise EcosystemOpsError(f"candidate `{cand_id}` has invalid `issue_number`")

    issue_url = cand["issue_url"]
    if not isinstance(issue_url, str) or not issue_url.strip():
        raise EcosystemOpsError(f"candidate `{cand_id}` has invalid `issue_url`")

    severity = cand["severity"]
    if not isinstance(severity, str) or not severity.strip():
        raise EcosystemOpsError(f"candidate `{cand_id}` has invalid `severity`")

    axis = cand["axis"]
    if not isinstance(axis, str) or not axis.strip():
        raise EcosystemOpsError(f"candidate `{cand_id}` has invalid `axis`")

    batch = cand["batch"]
    if batch not in ("code", "iac"):
        raise EcosystemOpsError(f"candidate `{cand_id}` has invalid `batch` (expected code|iac)")

    raw_touched = cand["touched_files"]
    if not isinstance(raw_touched, list):
        raise EcosystemOpsError(f"candidate `{cand_id}` `touched_files` must be a list")
    touched_files = [
        _validate_relative_touched_file(item, cand_id) for item in cast(list[object], raw_touched)
    ]

    raw_deps = cand["cross_repo_deps"]
    if not isinstance(raw_deps, list):
        raise EcosystemOpsError(f"candidate `{cand_id}` `cross_repo_deps` must be a list")
    deps: list[str] = []
    for dep_obj in cast(list[object], raw_deps):
        if not isinstance(dep_obj, str) or not dep_obj.strip():
            raise EcosystemOpsError(f"candidate `{cand_id}` has invalid entry in `cross_repo_deps`")
        deps.append(dep_obj.strip())

    rollout_notes = cand["rollout_notes"]
    if not isinstance(rollout_notes, str):
        raise EcosystemOpsError(f"candidate `{cand_id}` `rollout_notes` must be a string")

    return CandidateRecord(
        id=cand_id.strip(),
        repo=repo,
        issue_number=issue_number,
        issue_url=issue_url.strip(),
        severity=severity.strip(),
        axis=axis.strip(),
        batch=batch,
        touched_files=touched_files,
        cross_repo_deps=deps,
        rollout_notes=rollout_notes,
    )


def _normalize_slug(raw: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug or fallback


def _detect_hotspots(candidates: Sequence[CandidateRecord]) -> list[dict[str, object]]:
    by_repo_file: dict[tuple[str, str], list[CandidateRecord]] = {}
    for cand in candidates:
        for file_path in cand["touched_files"]:
            by_repo_file.setdefault((cand["repo"], file_path), []).append(cand)

    hotspots: list[dict[str, object]] = []
    for (repo, file_path), group in sorted(by_repo_file.items()):
        unique_by_id = {c["id"]: c for c in group}
        if len(unique_by_id) < 2:
            continue
        ordered = sorted(
            unique_by_id.values(),
            key=lambda c: (0 if c["batch"] == "code" else 1, c["id"]),
        )
        cross_batch = len({c["batch"] for c in ordered}) > 1
        edges: list[dict[str, str]] = []
        for idx in range(len(ordered) - 1):
            src = ordered[idx]
            dst = ordered[idx + 1]
            reason = (
                "cross_batch_single_writer"
                if src["batch"] != dst["batch"]
                else "intra_batch_single_writer"
            )
            edges.append({"from": src["id"], "to": dst["id"], "reason": reason})
        hotspots.append(
            {
                "repo": repo,
                "file": file_path,
                "candidates": [c["id"] for c in ordered],
                "cross_batch": cross_batch,
                "serialization_edges": edges,
            }
        )
    return hotspots


def _topological_rollout_order(candidates: Sequence[CandidateRecord]) -> list[str]:
    by_id: dict[str, CandidateRecord] = {c["id"]: c for c in candidates}
    by_repo: dict[str, list[str]] = {}
    for c in candidates:
        by_repo.setdefault(c["repo"], []).append(c["id"])

    adj: dict[str, set[str]] = {c["id"]: set() for c in candidates}
    in_degree: dict[str, int] = {c["id"]: 0 for c in candidates}

    for cand in candidates:
        cid = cand["id"]
        for dep in cand["cross_repo_deps"]:
            if dep in by_id:
                dep_ids = [dep]
            elif dep in by_repo:
                dep_ids = by_repo[dep]
            else:
                raise EcosystemOpsError(
                    f"unknown dependency `{dep}` referenced by candidate `{cid}`"
                )
            for src_id in dep_ids:
                if cid not in adj[src_id]:
                    adj[src_id].add(cid)
                    in_degree[cid] += 1

    heap: list[str] = [cid for cid, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    order: list[str] = []

    while heap:
        current = heapq.heappop(heap)
        order.append(current)
        for nxt in sorted(adj[current]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(heap, nxt)

    if len(order) != len(candidates):
        cycle_nodes = sorted(cid for cid, deg in in_degree.items() if deg > 0)
        raise EcosystemOpsError(
            f"dependency cycle detected in cross_repo_deps involving: {', '.join(cycle_nodes)}"
        )
    return order


def plan_batches(
    *,
    manifest_path: Path,
    worktree_parent: str = "..",
) -> dict[str, object]:
    """Validate `audit-candidates.json` v1.0 and build deterministic Code/IaC execution plan."""
    if manifest_path.is_symlink():
        raise EcosystemOpsError(f"manifest `{manifest_path}` must not be a symlink")
    if not manifest_path.exists() or not manifest_path.is_file():
        raise EcosystemOpsError(f"manifest `{manifest_path}` does not exist or is not a file")
    size = manifest_path.stat().st_size
    if size > MAX_MANIFEST_BYTES:
        raise EcosystemOpsError(
            f"manifest `{manifest_path}` exceeds MAX_MANIFEST_BYTES ({MAX_MANIFEST_BYTES})"
        )
    raw_bytes = manifest_path.read_bytes()
    if len(raw_bytes) > MAX_MANIFEST_BYTES:
        raise EcosystemOpsError(
            f"manifest `{manifest_path}` exceeds MAX_MANIFEST_BYTES ({MAX_MANIFEST_BYTES})"
        )

    try:
        parsed_obj = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EcosystemOpsError(f"invalid manifest JSON: {exc}") from None

    if not isinstance(parsed_obj, dict):
        raise EcosystemOpsError("manifest root must be a JSON object")
    data = cast(dict[str, object], parsed_obj)

    if data.get("schema_version") != "1.0":
        raise EcosystemOpsError("manifest `schema_version` must equal `1.0`")

    raw_candidates = data.get("candidates")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise EcosystemOpsError("manifest `candidates` must be a non-empty list")

    candidates: list[CandidateRecord] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(cast(list[object], raw_candidates)):
        validated = _validate_candidate(item, idx)
        if validated["id"] in seen_ids:
            raise EcosystemOpsError(f"duplicate candidate id `{validated['id']}`")
        seen_ids.add(validated["id"])
        candidates.append(validated)

    hotspots = _detect_hotspots(candidates)
    rollout_order = _topological_rollout_order(candidates)

    batch_1_code = sorted(
        (c for c in candidates if c["batch"] == "code"),
        key=lambda c: (c["repo"], c["id"]),
    )
    batch_2_iac = sorted(
        (c for c in candidates if c["batch"] == "iac"),
        key=lambda c: (c["repo"], c["id"]),
    )

    eco_raw = str(data.get("ecosystem") or "delivery")
    batch_slug = _normalize_slug(eco_raw, "delivery")
    parent_clean = worktree_parent.replace("\\", "/").rstrip("/") or "."

    seen_wt_keys: set[tuple[str, str]] = set()
    worktrees: list[dict[str, str]] = []
    for batch_name, group in (("code", batch_1_code), ("iac", batch_2_iac)):
        for cand in group:
            key = (cand["repo"], batch_name)
            if key in seen_wt_keys:
                continue
            seen_wt_keys.add(key)
            repo_slug = _normalize_slug(cand["repo"].replace("/", "-"), "repo")
            wt_name = f"wt-{repo_slug}-{batch_slug}-{batch_name}"
            worktrees.append(
                {
                    "repo": cand["repo"],
                    "batch": batch_name,
                    "path": f"{parent_clean}/{wt_name}",
                    "branch": f"feat/{batch_slug}-{batch_name}",
                }
            )

    return {
        "command": "batch-plan",
        "schema_version": "1.0",
        "execution_policy": {"max_executors_per_repo": 1, "single_writer": True},
        "batch_1_code": batch_1_code,
        "batch_2_iac": batch_2_iac,
        "hotspots": hotspots,
        "worktrees": worktrees,
        "rollout_order": rollout_order,
    }


def cleanup_worktrees(
    *,
    repo_dir: str,
    target_paths: Sequence[str],
    delete_branches: bool = False,
    apply: bool = False,
    timeout: int = DEFAULT_CLEANUP_TIMEOUT,
    runner: SubprocessRunner = _default_subprocess_runner,
) -> dict[str, object]:
    """Remove secondary worktrees validated against `git worktree list --porcelain`."""
    if timeout <= 0:
        raise EcosystemOpsError("--timeout must be a positive integer")
    if not target_paths:
        raise EcosystemOpsError("--paths must contain at least one worktree path")

    repo_resolved = _validate_safe_dir(repo_dir, "--repo")

    wt_proc = _git_cmd(
        repo_resolved, ["worktree", "list", "--porcelain"], timeout=timeout, runner=runner
    )
    if wt_proc.returncode != 0:
        raise EcosystemOpsError(
            f"git worktree list failed in `{repo_resolved}`: {wt_proc.stderr.strip()}"
        )

    entries = _parse_worktree_porcelain(wt_proc.stdout, repo_resolved)
    if not entries:
        raise EcosystemOpsError(f"no worktrees reported by git for `{repo_resolved}`")

    main_paths = {entry.path for entry in entries if entry.is_main} | {repo_resolved}
    secondary_by_path = {entry.path: entry for entry in entries if not entry.is_main}

    validated_entries: list[WorktreeEntry] = []
    seen_targets: set[Path] = set()
    for raw_target_str in target_paths:
        raw_target = Path(raw_target_str)
        if ".." in raw_target.parts:
            raise EcosystemOpsError(f"target path `{raw_target_str}` contains forbidden `..`")
        if raw_target.is_symlink():
            raise EcosystemOpsError(f"target path `{raw_target_str}` must not be a symlink")
        resolved_target = raw_target.resolve()
        if resolved_target in main_paths:
            raise EcosystemOpsError(f"refusing to remove main worktree `{resolved_target}`")
        if resolved_target not in secondary_by_path:
            raise EcosystemOpsError(
                f"target `{raw_target_str}` is not a registered secondary worktree"
            )
        if resolved_target not in seen_targets:
            seen_targets.add(resolved_target)
            validated_entries.append(secondary_by_path[resolved_target])

    dry_run = not apply
    target_results: list[dict[str, object]] = []
    for entry in validated_entries:
        branch_short: str | None = None
        if entry.branch and entry.branch.startswith("refs/heads/"):
            branch_short = entry.branch.removeprefix("refs/heads/")

        removed = False
        branch_deleted = False
        if not dry_run:
            rm_proc = _git_cmd(
                repo_resolved,
                ["worktree", "remove", "--", str(entry.path)],
                timeout=timeout,
                runner=runner,
            )
            if rm_proc.returncode != 0:
                detail = rm_proc.stderr.strip() or rm_proc.stdout.strip() or "unknown error"
                raise EcosystemOpsError(f"git worktree remove failed for `{entry.path}`: {detail}")
            removed = True

            if delete_branches and branch_short and branch_short not in ("main", "master"):
                br_proc = _git_cmd(
                    repo_resolved,
                    ["branch", "-d", "--", branch_short],
                    timeout=timeout,
                    runner=runner,
                )
                if br_proc.returncode != 0:
                    detail = br_proc.stderr.strip() or br_proc.stdout.strip() or "unknown error"
                    raise EcosystemOpsError(f"git branch -d `{branch_short}` failed: {detail}")
                branch_deleted = True

        target_results.append(
            {
                "path": str(entry.path),
                "branch": branch_short,
                "removed": removed,
                "branch_deleted": branch_deleted,
            }
        )

    pruned = False
    if not dry_run:
        prune_proc = _git_cmd(repo_resolved, ["worktree", "prune"], timeout=timeout, runner=runner)
        if prune_proc.returncode != 0:
            detail = prune_proc.stderr.strip() or prune_proc.stdout.strip() or "unknown error"
            raise EcosystemOpsError(f"git worktree prune failed: {detail}")
        pruned = True

    return {
        "command": "cleanup-worktrees",
        "repo": str(repo_resolved),
        "dry_run": dry_run,
        "targets": target_results,
        "pruned": pruned,
    }


def _format_text_output(payload: dict[str, object]) -> str:
    cmd = payload.get("command")
    if cmd == "gh-issues":
        lines: list[str] = []
        for repo_obj in cast(list[dict[str, object]], payload["repos"]):
            lines.append(f"=== {repo_obj['repo']} ===")
            for issue in cast(list[dict[str, object]], repo_obj["issues"]):
                lines.append(f"#{issue['number']} [{issue['state']}] {issue['url']}")
                lines.append(str(issue["title"]))
                lines.append(str(issue["body"]))
        return "\n".join(lines)
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic operations for multi-repo ecosystem audit and delivery."
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    gh_p = subparsers.add_parser("gh-issues", help="Collect GitHub issues and labels read-only")
    gh_p.add_argument("--repos", required=True, help="Comma-separated owner/repo slugs")
    gh_p.add_argument("--gh-user", default=None, help="Optional gh CLI user for token isolation")
    gh_p.add_argument(
        "--state", default="open", choices=["open", "closed", "all"], help="Issue state filter"
    )
    gh_p.add_argument("--limit", type=int, default=DEFAULT_GH_LIMIT, help="Max issues (1..500)")
    gh_p.add_argument(
        "--timeout", type=int, default=DEFAULT_GH_TIMEOUT, help="Subprocess timeout seconds"
    )
    gh_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    git_p = subparsers.add_parser("git-parity", help="Check local/remote Git parity read-only")
    git_p.add_argument("--repos", required=True, help="Comma-separated local repository paths")
    git_p.add_argument("--gh-user", default=None, help="Optional gh CLI user for --remote-check")
    git_p.add_argument(
        "--remote-check", action="store_true", help="Compare against origin refs/heads/main"
    )
    git_p.add_argument(
        "--timeout", type=int, default=DEFAULT_GIT_TIMEOUT, help="Git command timeout seconds"
    )
    git_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    plan_p = subparsers.add_parser("batch-plan", help="Plan Code/IaC batches from manifest")
    plan_p.add_argument(
        "--manifest", required=True, type=Path, help="Path to audit-candidates.json"
    )
    plan_p.add_argument(
        "--worktree-parent", default="..", help="Parent directory prefix for planned worktrees"
    )
    plan_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    clean_p = subparsers.add_parser("cleanup-worktrees", help="Safely remove secondary worktrees")
    clean_p.add_argument("--repo", required=True, help="Path to main git repository")
    clean_p.add_argument("--paths", required=True, help="Comma-separated worktree paths")
    clean_p.add_argument(
        "--delete-branches",
        action="store_true",
        help="Delete merged local branches via `git branch -d` after worktree removal",
    )
    clean_p.add_argument("--apply", action="store_true", help="Apply removals (default is dry-run)")
    clean_p.add_argument(
        "--timeout", type=int, default=DEFAULT_CLEANUP_TIMEOUT, help="Git command timeout seconds"
    )
    clean_p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: SubprocessRunner = _default_subprocess_runner,
) -> int:
    """CLI entrypoint returning 0 on success, 1 on operational error, 2 on CLI usage error."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2

    try:
        if args.subcommand == "gh-issues":
            slugs = _validate_repo_slugs(args.repos)
            payload = collect_gh_issues(
                repos=slugs,
                gh_user=args.gh_user,
                state=args.state,
                limit=args.limit,
                timeout=args.timeout,
                runner=runner,
            )
        elif args.subcommand == "git-parity":
            dirs = _parse_comma_list(args.repos, "--repos")
            payload = check_git_parity(
                repo_dirs=dirs,
                gh_user=args.gh_user,
                remote_check=args.remote_check,
                timeout=args.timeout,
                runner=runner,
            )
        elif args.subcommand == "batch-plan":
            payload = plan_batches(
                manifest_path=args.manifest,
                worktree_parent=args.worktree_parent,
            )
        elif args.subcommand == "cleanup-worktrees":
            targets = _parse_comma_list(args.paths, "--paths")
            payload = cleanup_worktrees(
                repo_dir=args.repo,
                target_paths=targets,
                delete_branches=args.delete_branches,
                apply=args.apply,
                timeout=args.timeout,
                runner=runner,
            )
        else:  # pragma: no cover - argparse enforces valid subcommands
            raise EcosystemOpsError(f"unsupported subcommand `{args.subcommand}`")
    except EcosystemOpsError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(_format_text_output(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
