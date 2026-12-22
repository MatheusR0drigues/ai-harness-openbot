"""Gate: static offline lint for GitHub Actions workflows (stdlib-only, no PyYAML).

Inspects `.github/workflows/*.yml` and `.github/workflows/*.yaml` using a linear
indentation-based YAML scanner preserving exact 1-based line numbers.

Security rules (`error`):
  - `no-tab`: tab character in YAML indentation prefix
  - `unpinned-action`: external `uses:` without 40-hex commit SHA (allows `./` and
    `docker://...@sha256:<64 hex>`)
  - `permissions-write-all`: `permissions: write-all` at top level or job level
  - `missing-permissions`: missing explicit `permissions:` at top level and on a job
  - `checkout-persist-credentials`: `actions/checkout@` step without `persist-credentials: false`

FinOps rules (`FINOPS-001`..`FINOPS-010`):
  - `FINOPS-001` (`error`): `push` + `pull_request` without protected `branches` or `tags`
  - `FINOPS-002` (`error`/`warning`): `pull_request` without cancellable `concurrency`
  - `FINOPS-003` (`warning`): `setup-uv`/`setup-node` cache hygiene violation
  - `FINOPS-004` (`error`): deploy/release workflow on `on.push` without path/tag/diff filter
  - `FINOPS-005` (`warning`): `>= 3` micro-jobs (`<= 4` steps) sharing runner and permissions
  - `FINOPS-006` (`error`/`warning`): `upload-artifact` missing/excessive retention or missing `if`
  - `FINOPS-007` (`warning`): top-of-hour `cron` (`0`, `00`, `*/60`) in `on.schedule`
  - `FINOPS-008` (`error`/`warning`): `windows-`/`macos-` (`error`) or `-latest` (`warning`) runner
  - `FINOPS-009` (`warning`, `error` under `--strict-finops`): missing `timeout-minutes`
  - `FINOPS-010` (`warning`, `error` under `--strict-finops`): `on.pull_request.paths` in CI

Supports explicit justified suppressions via:
  `# workflow-lint: allow <rule> - <reason>`

Usage:
  python harness/packs/github/scripts/check_github_workflows.py [--strict-finops] [PATH ...]

Exit code: 0 when clean or only warnings (without `--strict-finops`), 1 when errors exist
(or warnings exist with `--strict-finops`), 2 on IO/encoding/usage errors. Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

WORKFLOW_SUFFIXES = frozenset({".yml", ".yaml"})
BLOCK_SCALAR_RE = re.compile(r"^[|>](?:[+-][1-9]?|[1-9][+-]?)?$")
KEY_VALUE_RE = re.compile(
    r"""^(?:(?P<qkey>"[^"]+"|'[^']+')\s*:\s*(?P<qval>.*)|(?P<key>[A-Za-z0-9_.*-]+)\s*:(?:\s+(?P<val>.*)|\s*))$"""
)
ALLOW_DIRECTIVE_RE = re.compile(
    r"#\s*workflow-lint:\s*allow\s+(?P<rule>[A-Za-z0-9-]+)\s+-\s*(?P<reason>\S.*)"
)
PINNED_SHA40_RE = re.compile(r"^[^\s@]+@[0-9a-fA-F]{40}$")
PINNED_DOCKER_RE = re.compile(r"^docker://\S+@sha256:[0-9a-fA-F]{64}$")
INT_RE = re.compile(r"^[+-]?\d+$")
CI_NAME_RE = re.compile(r"(?:^|[^a-z0-9])(ci|gate|tests?|lint)(?:[^a-z0-9]|$)")
GIT_DIFF_RE = re.compile(r"\bgit\b[^\n;|&]{0,200}\bdiff\b", re.IGNORECASE)

MIN_ALLOW_REASON_LEN = 3
# Built at runtime so this pack script never contains literal double opening braces (LEAK_TERMS).
EXPR_OPEN = "$" + "{" + "{"
EXPR_CLOSE = "}" + "}"
PROTECTED_BRANCHES = frozenset({"main", "master", "release/*", "release/**", "hotfix/*"})
DEPLOY_TOKENS = ("deploy", "release", "cloudrun", "firebase", "terraform-apply")
DIAGNOSTIC_TOKENS = ("playwright", "report", "trace", "log", "screenshot", "coverage")


@dataclass(frozen=True, slots=True)
class Violation:
    rel: str
    line: int
    rule: str
    message: str
    severity: str = "error"

    def format(self) -> str:
        if self.severity == "error":
            return f"{self.rel}:{self.line}: [{self.rule}] {self.message}"
        return f"{self.rel}:{self.line}: [{self.severity}] [{self.rule}] {self.message}"


def _empty_str_set() -> set[str]:
    return set()


def _empty_str_list() -> list[str]:
    return []


def _empty_str_dict() -> dict[str, str]:
    return {}


def _empty_schedule_list() -> list[tuple[int, str]]:
    return []


def _empty_step_list() -> list[_StepState]:
    return []


@dataclass(slots=True)
class _TriggerState:
    events: set[str] = field(default_factory=_empty_str_set)
    on_line: int = 0
    push_line: int = 0
    push_branches: list[str] = field(default_factory=_empty_str_list)
    push_branches_ignore: list[str] = field(default_factory=_empty_str_list)
    has_push_tags: bool = False
    has_push_paths: bool = False
    has_pr_paths: bool = False
    pr_paths_line: int = 0
    schedules: list[tuple[int, str]] = field(default_factory=_empty_schedule_list)


@dataclass(slots=True)
class _StepState:
    start_line: int
    uses: str | None = None
    uses_line: int = 0
    persist_credentials: str | None = None
    step_id: str = ""
    step_name: str = ""
    step_if: str = ""
    working_dir: str = ""
    with_values: dict[str, str] = field(default_factory=_empty_str_dict)
    run_lines: list[str] = field(default_factory=_empty_str_list)
    run_text: str = ""


@dataclass(slots=True)
class _JobState:
    name: str
    line: int
    has_permissions: bool = False
    runs_on_raw: str = ""
    runs_on_line: int = 0
    runs_on_items: list[str] = field(default_factory=_empty_str_list)
    has_timeout_minutes: bool = False
    has_environment: bool = False
    has_matrix: bool = False
    has_services: bool = False
    has_reusable_uses: bool = False
    needs: list[str] = field(default_factory=_empty_str_list)
    concurrency_cancellable: bool | None = None
    concurrency_line: int = 0
    perm_scalar: str = ""
    perm_items: dict[str, str] = field(default_factory=_empty_str_dict)
    default_working_dir: str = ""
    steps: list[_StepState] = field(default_factory=_empty_step_list)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _is_workflow_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in WORKFLOW_SUFFIXES


def discover_workflows(raw_paths: Sequence[str], cwd: Path) -> tuple[list[Path], list[str]]:
    """Collect workflow files from `raw_paths` or `.github/workflows`."""
    if not raw_paths:
        wf_dir = cwd / ".github" / "workflows"
        if not wf_dir.is_dir():
            return [], []
        return sorted(p for p in wf_dir.iterdir() if _is_workflow_file(p)), []

    found: list[Path] = []
    errors: list[str] = []
    seen: set[Path] = set()
    for raw in raw_paths:
        candidate = Path(raw)
        target = candidate if candidate.is_absolute() else cwd / candidate
        if not target.exists():
            errors.append(f"{raw}: path does not exist")
            continue
        if target.is_dir():
            for child in sorted(p for p in target.rglob("*") if _is_workflow_file(p)):
                resolved = child.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(child)
        elif target.is_file():
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(target)
        else:
            errors.append(f"{raw}: unsupported path type")
    return found, errors


def _split_yaml_comment(text: str) -> tuple[str, str]:
    """Split `text` into `(code, comment)` outside single/double quotes."""
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in (" ", "\t")):
            return text[:i].rstrip(), text[i:]
        i += 1
    return text.rstrip(), ""


def _unquote_yaml_scalar(value: str) -> str:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ('"', "'"):
        inner = stripped[1:-1]
        if stripped[0] == "'":
            return inner.replace("''", "'")
        return inner.replace('\\"', '"')
    return stripped


def _parse_key_value(text: str) -> tuple[str, str] | None:
    match = KEY_VALUE_RE.match(text.strip())
    if match is None:
        return None
    qkey = match.group("qkey")
    if qkey is not None:
        key = _unquote_yaml_scalar(qkey)
        val = (match.group("qval") or "").strip()
    else:
        key = _unquote_yaml_scalar(match.group("key"))
        val = (match.group("val") or "").strip()
    return key, val


def _is_yaml_anchor_or_tag_only(value: str) -> bool:
    parts = value.strip().split()
    return bool(parts) and all(part.startswith(("&", "!")) for part in parts)


def _strip_anchor_or_tag_prefix(value: str) -> str:
    cleaned = value.strip()
    while cleaned.startswith(("&", "!")):
        parts = cleaned.split(None, 1)
        if len(parts) != 2:
            break
        cleaned = parts[1].strip()
    return cleaned


def _normalize_yaml_scalar(value: str) -> str:
    """Strip leading YAML anchors/tags, unquote, strip whitespace, and lowercase."""
    return _unquote_yaml_scalar(_strip_anchor_or_tag_prefix(value)).strip().lower()


def _flow_brace_delta(text: str) -> int:
    """Return net `{` minus `}` count outside single/double quotes."""
    delta = 0
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "{":
            delta += 1
        elif ch == "}":
            delta -= 1
        i += 1
    return delta


def _scan_flow_line(text: str, depth: int) -> tuple[str, int]:
    """Strip outer step flow braces and return `(content, new_depth)`."""
    s = text.strip()
    if depth == 0 and s.startswith("{"):
        s = s[1:].lstrip()
        depth = 1
    cur = depth
    quote: str | None = None
    i = 0
    n = len(s)
    end = n
    while i < n:
        ch = s[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and s[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "{":
            cur += 1
        elif ch == "}":
            cur -= 1
            if cur <= 0:
                end = i
                cur = 0
                break
        i += 1
    return s[:end].strip(), cur


def _split_flow_entries(text: str) -> list[str]:
    """Split flow mapping or sequence entries on commas at depth 0 outside quotes."""
    entries: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and text[i + 1] == "'":
                    buf.append(text[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
        elif ch in ("{", "["):
            depth += 1
            buf.append(ch)
        elif ch in ("}", "]"):
            if depth > 0:
                depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            entry = "".join(buf).strip()
            if entry:
                entries.append(entry)
            buf.clear()
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        entries.append(tail)
    return entries


def _parse_flow_list(val: str) -> list[str]:
    stripped = _strip_anchor_or_tag_prefix(val)
    if not stripped.startswith("["):
        return []
    quote: str | None = None
    depth = 0
    end = len(stripped)
    i = 0
    while i < len(stripped):
        ch = stripped[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < len(stripped):
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < len(stripped) and stripped[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth <= 0:
                end = i
                break
        i += 1
    inner = stripped[1:end].strip()
    if not inner:
        return []
    return [_unquote_yaml_scalar(entry).strip() for entry in _split_flow_entries(inner) if entry]


def _parse_flow_mapping(val: str) -> dict[str, str]:
    stripped = _strip_anchor_or_tag_prefix(val)
    if not stripped.startswith("{"):
        return {}
    content, _ = _scan_flow_line(stripped, 0)
    parsed: dict[str, str] = {}
    for raw_entry in _split_flow_entries(content):
        kv = _parse_key_value(raw_entry)
        if kv is None:
            continue
        key, entry_val = kv
        parsed[key] = entry_val
    return parsed


def _is_pinned_uses(value: str) -> bool:
    if not value:
        return False
    if value.startswith("./"):
        return len(value) > 2
    if PINNED_DOCKER_RE.fullmatch(value) is not None:
        return True
    return PINNED_SHA40_RE.fullmatch(value) is not None


def _is_block_scalar_indicator(val: str) -> bool:
    cleaned = _strip_anchor_or_tag_prefix(val).strip()
    return bool(cleaned) and BLOCK_SCALAR_RE.fullmatch(cleaned) is not None


def _is_allowed(allowances: dict[int, set[str]], rule: str, *lines: int) -> bool:
    rule_key = rule.lower()
    return any(line > 0 and rule_key in allowances.get(line, ()) for line in lines)


def _safe_display(value: str, max_len: int = 80) -> str:
    cleaned = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value)
    if len(cleaned) > max_len:
        return cleaned[: max(0, max_len - 3)] + "..."
    return cleaned


def _is_cancellable_value(raw_val: str) -> bool:
    norm = _normalize_yaml_scalar(raw_val)
    if not norm or norm == "false":
        return False
    if norm == "true":
        return True
    if EXPR_OPEN not in norm:
        return False
    start = norm.find(EXPR_OPEN)
    end = norm.find(EXPR_CLOSE, start + len(EXPR_OPEN))
    if end != -1 and start == 0 and end == len(norm) - len(EXPR_CLOSE):
        inner = norm[start + len(EXPR_OPEN) : end].strip()
        if inner == "false":
            return False
    return True


def _is_protected_branch(branch: str) -> bool:
    cleaned = _unquote_yaml_scalar(branch).strip()
    if cleaned in PROTECTED_BRANCHES:
        return True
    return cleaned.startswith(("release/", "hotfix/"))


def _effective_permissions_key(
    job: _JobState,
    has_top_permissions: bool,
    top_perm_scalar: str,
    top_perm_items: dict[str, str],
) -> tuple[str, tuple[tuple[str, str], ...]]:
    if job.has_permissions:
        return (job.perm_scalar, tuple(sorted(job.perm_items.items())))
    if has_top_permissions:
        return (top_perm_scalar, tuple(sorted(top_perm_items.items())))
    return ("", ())


def _job_has_id_token_write(
    job: _JobState,
    has_top_permissions: bool,
    top_perm_scalar: str,
    top_perm_items: dict[str, str],
) -> bool:
    scalar, items = _effective_permissions_key(
        job, has_top_permissions, top_perm_scalar, top_perm_items
    )
    if scalar == "write-all":
        return True
    return dict(items).get("id-token", "") == "write"


def _job_is_publish(job: _JobState) -> bool:
    if "publish" in job.name.lower():
        return True
    for step in job.steps:
        run_low = step.run_text.lower()
        if any(tok in run_low for tok in ("npm publish", "uv publish", "twine upload")):
            return True
        if step.uses is not None and "publish" in step.uses.lower():
            return True
    return False


def _has_independent_triple(group: list[_JobState], all_jobs: list[_JobState]) -> bool:
    if len(group) < 3:
        return False
    needs_map: dict[str, set[str]] = {j.name: set(j.needs) for j in all_jobs}
    ancestors: dict[str, set[str]] = {}
    for job in all_jobs:
        seen: set[str] = set()
        stack = list(needs_map.get(job.name, ()))
        while stack:
            dep = stack.pop()
            if dep in seen:
                continue
            seen.add(dep)
            stack.extend(needs_map.get(dep, ()))
        ancestors[job.name] = seen

    n = len(group)
    for i in range(n):
        a = group[i].name
        for j in range(i + 1, n):
            b = group[j].name
            if a in ancestors.get(b, ()) or b in ancestors.get(a, ()):
                continue
            for k in range(j + 1, n):
                c = group[k].name
                if (
                    a not in ancestors.get(c, ())
                    and c not in ancestors.get(a, ())
                    and b not in ancestors.get(c, ())
                    and c not in ancestors.get(b, ())
                ):
                    return True
    return False


def _evaluate_finops_rules(
    *,
    rel: str,
    strict_finops: bool,
    allowances: dict[int, set[str]],
    workflow_name: str,
    name_line: int,
    triggers: _TriggerState,
    top_concurrency_line: int,
    top_concurrency_cancellable: bool | None,
    has_top_permissions: bool,
    top_perm_scalar: str,
    top_perm_items: dict[str, str],
    jobs_line: int,
    jobs: list[_JobState],
) -> list[Violation]:
    out: list[Violation] = []

    # FINOPS-001: duplicate push + pull_request without protected branches or tags
    if "push" in triggers.events and "pull_request" in triggers.events:
        all_protected = bool(triggers.push_branches) and all(
            _is_protected_branch(b) for b in triggers.push_branches
        )
        if not triggers.has_push_tags and not all_protected:
            line = triggers.push_line or triggers.on_line or 1
            if not _is_allowed(
                allowances,
                "FINOPS-001",
                line,
                line - 1,
                triggers.on_line,
                triggers.on_line - 1,
                1,
            ):
                out.append(
                    Violation(
                        rel=rel,
                        line=line,
                        rule="FINOPS-001",
                        message=(
                            "workflow triggers on both 'push' and 'pull_request' without "
                            "protected 'branches' or 'tags'"
                        ),
                        severity="error",
                    )
                )

    # FINOPS-002: pull_request without cancellable concurrency
    if "pull_request" in triggers.events:
        has_env_job = any(job.has_environment for job in jobs)
        exec_jobs = [job for job in jobs if job.runs_on_items]
        all_exec_cancellable = bool(exec_jobs) and all(
            job.concurrency_cancellable is True for job in exec_jobs
        )
        if not has_env_job and top_concurrency_cancellable is not True and not all_exec_cancellable:
            line = top_concurrency_line or triggers.on_line or 1
            if not _is_allowed(
                allowances,
                "FINOPS-002",
                triggers.on_line,
                triggers.on_line - 1,
                top_concurrency_line,
                top_concurrency_line - 1,
                1,
            ):
                sev = "error" if triggers.events == {"pull_request"} else "warning"
                out.append(
                    Violation(
                        rel=rel,
                        line=line,
                        rule="FINOPS-002",
                        message=(
                            "pull_request workflow must declare 'concurrency' with "
                            "'cancel-in-progress: true' (or ref expression)"
                        ),
                        severity=sev,
                    )
                )

    # FINOPS-003: cache hygiene for setup-uv and setup-node
    for job in jobs:
        is_oidc_publish = _job_has_id_token_write(
            job, has_top_permissions, top_perm_scalar, top_perm_items
        ) and _job_is_publish(job)
        for step in job.steps:
            if step.uses is None:
                continue
            uses_low = step.uses.lower()
            line = step.uses_line or step.start_line
            allow_lines = (
                line,
                line - 1,
                step.start_line,
                step.start_line - 1,
                job.line,
                job.line - 1,
            )
            if uses_low.startswith("astral-sh/setup-uv@"):
                enable_cache = _normalize_yaml_scalar(step.with_values.get("enable-cache", ""))
                prune_cache = _normalize_yaml_scalar(step.with_values.get("prune-cache", ""))
                if is_oidc_publish and enable_cache == "false":
                    continue
                if (enable_cache == "false" or prune_cache != "true") and not _is_allowed(
                    allowances, "FINOPS-003", *allow_lines
                ):
                    out.append(
                        Violation(
                            rel=rel,
                            line=line,
                            rule="FINOPS-003",
                            message=(
                                "astral-sh/setup-uv should enable cache ('auto' or 'true') "
                                "and set 'prune-cache: true'"
                            ),
                            severity="warning",
                        )
                    )
            elif uses_low.startswith("actions/setup-node@"):
                wd = step.working_dir or job.default_working_dir
                norm_wd = _normalize_yaml_scalar(wd)
                non_root_wd = norm_wd not in ("", ".", "./")
                if not non_root_wd:
                    continue
                pkg_mgr_cache = _normalize_yaml_scalar(
                    step.with_values.get("package-manager-cache", "")
                )
                if pkg_mgr_cache == "false" or is_oidc_publish:
                    continue
                cache_val = _normalize_yaml_scalar(step.with_values.get("cache", ""))
                dep_path = _normalize_yaml_scalar(step.with_values.get("cache-dependency-path", ""))
                if (not cache_val or not dep_path) and not _is_allowed(
                    allowances, "FINOPS-003", *allow_lines
                ):
                    out.append(
                        Violation(
                            rel=rel,
                            line=line,
                            rule="FINOPS-003",
                            message=(
                                "actions/setup-node in non-root working-directory must set "
                                "'cache' and 'cache-dependency-path'"
                            ),
                            severity="warning",
                        )
                    )

    # FINOPS-004: unfiltered deploy/release workflow on on.push
    stem_low = Path(rel).stem.lower()
    wf_name_low = workflow_name.lower()
    is_deploy_wf = any(
        tok in stem_low or tok in wf_name_low or any(tok in j.name.lower() for j in jobs)
        for tok in DEPLOY_TOKENS
    )
    if "push" in triggers.events and is_deploy_wf:
        has_diff_step = any(
            step.step_id.lower() in ("changes", "filter")
            or (step.uses is not None and "paths-filter" in step.uses.lower())
            or GIT_DIFF_RE.search(step.run_text) is not None
            for job in jobs
            for step in job.steps
        )
        if not triggers.has_push_tags and not triggers.has_push_paths and not has_diff_step:
            line = triggers.push_line or triggers.on_line or 1
            if not _is_allowed(
                allowances,
                "FINOPS-004",
                triggers.on_line,
                triggers.on_line - 1,
                triggers.push_line,
                triggers.push_line - 1,
                name_line,
                name_line - 1,
                1,
            ):
                out.append(
                    Violation(
                        rel=rel,
                        line=line,
                        rule="FINOPS-004",
                        message=(
                            "deploy/release workflow on 'push' must filter by 'paths', "
                            "'paths-ignore', 'tags', or a path-diff step"
                        ),
                        severity="error",
                    )
                )

    # FINOPS-005: micro-job fragmentation
    groups: dict[
        tuple[tuple[str, ...], tuple[str, tuple[tuple[str, str], ...]]], list[_JobState]
    ] = {}
    for job in jobs:
        if not job.runs_on_items:
            continue
        norm_runners = tuple(_normalize_yaml_scalar(r) for r in job.runs_on_items)
        if norm_runners == ("ubuntu-slim",):
            continue
        if (
            job.has_matrix
            or job.has_services
            or job.has_environment
            or job.has_reusable_uses
            or len(job.steps) > 4
        ):
            continue
        perm_key = _effective_permissions_key(
            job, has_top_permissions, top_perm_scalar, top_perm_items
        )
        groups.setdefault((norm_runners, perm_key), []).append(job)

    for group in groups.values():
        if _has_independent_triple(group, jobs):
            first_job = group[0]
            if not _is_allowed(
                allowances,
                "FINOPS-005",
                jobs_line,
                jobs_line - 1,
                first_job.line,
                first_job.line - 1,
                1,
            ):
                out.append(
                    Violation(
                        rel=rel,
                        line=first_job.line,
                        rule="FINOPS-005",
                        message=(
                            f"found {len(group)} small independent jobs (<= 4 steps) sharing "
                            "runner and permissions; consolidate to avoid ceil(1 min) overhead"
                        ),
                        severity="warning",
                    )
                )

    # FINOPS-006: upload-artifact retention-days & diagnostic if: failure()
    has_download_artifact = any(
        step.uses is not None and step.uses.lower().startswith("actions/download-artifact@")
        for job in jobs
        for step in job.steps
    )
    has_pr = "pull_request" in triggers.events or "pull_request_target" in triggers.events
    is_release_or_tags = ("release" in triggers.events or triggers.has_push_tags) and not has_pr
    if has_download_artifact:
        max_days = 2
    elif is_release_or_tags:
        max_days = 30
    else:
        max_days = 7

    for job in jobs:
        for step in job.steps:
            if step.uses is None or not step.uses.lower().startswith("actions/upload-artifact@"):
                continue
            line = step.uses_line or step.start_line
            allow_lines = (line, line - 1, step.start_line, step.start_line - 1)
            if _is_allowed(allowances, "FINOPS-006", *allow_lines):
                continue
            raw_ret = step.with_values.get("retention-days")
            if raw_ret is None or not raw_ret.strip():
                out.append(
                    Violation(
                        rel=rel,
                        line=line,
                        rule="FINOPS-006",
                        message="actions/upload-artifact must set explicit 'with.retention-days'",
                        severity="error",
                    )
                )
            else:
                norm_ret = _normalize_yaml_scalar(raw_ret)
                if not (norm_ret.startswith(EXPR_OPEN) and norm_ret.endswith(EXPR_CLOSE)):
                    ret_days: int | None = None
                    if INT_RE.fullmatch(norm_ret) is not None and len(norm_ret) <= 9:
                        ret_days = int(norm_ret)
                    if ret_days is None or ret_days <= 0:
                        out.append(
                            Violation(
                                rel=rel,
                                line=line,
                                rule="FINOPS-006",
                                message=(
                                    f"invalid actions/upload-artifact retention-days "
                                    f"'{_safe_display(raw_ret)}'"
                                ),
                                severity="error",
                            )
                        )
                    elif ret_days > max_days:
                        out.append(
                            Violation(
                                rel=rel,
                                line=line,
                                rule="FINOPS-006",
                                message=(
                                    f"actions/upload-artifact retention-days {norm_ret} exceeds "
                                    f"limit of {max_days} day(s)"
                                ),
                                severity="error",
                            )
                        )

            if not has_download_artifact:
                art_name = _normalize_yaml_scalar(step.with_values.get("name", ""))
                art_path = _normalize_yaml_scalar(step.with_values.get("path", ""))
                is_diag = any(tok in art_name or tok in art_path for tok in DIAGNOSTIC_TOKENS)
                if is_diag and "failure()" not in step.step_if.lower():
                    out.append(
                        Violation(
                            rel=rel,
                            line=line,
                            rule="FINOPS-006",
                            message=(
                                "diagnostic upload-artifact without download-artifact should set "
                                "'if: failure()'"
                            ),
                            severity="warning",
                        )
                    )

    # FINOPS-007: top-of-hour cron schedules
    for cron_line, cron_expr in triggers.schedules:
        parts = cron_expr.strip().split()
        if (
            parts
            and parts[0] in ("0", "00", "*/60")
            and not _is_allowed(allowances, "FINOPS-007", cron_line, cron_line - 1)
        ):
            out.append(
                Violation(
                    rel=rel,
                    line=cron_line,
                    rule="FINOPS-007",
                    message=(
                        f"cron '{_safe_display(cron_expr)}' fires at minute "
                        f"'{_safe_display(parts[0])}' (top-of-hour queue "
                        "contention); stagger to an off-minute such as 17 or 23"
                    ),
                    severity="warning",
                )
            )

    # FINOPS-008: expensive or mutable runner SKU
    for job in jobs:
        if not job.runs_on_items:
            continue
        runner_sev: str | None = None
        offending_runner = ""
        for item in job.runs_on_items:
            norm = _normalize_yaml_scalar(item)
            if norm.startswith(EXPR_OPEN):
                continue
            if "windows-" in norm or "macos-" in norm:
                runner_sev = "error"
                offending_runner = item
                break
            if norm.endswith("-latest") and runner_sev is None:
                runner_sev = "warning"
                offending_runner = item
        if runner_sev is not None:
            line = job.runs_on_line or job.line
            if not _is_allowed(allowances, "FINOPS-008", line, line - 1, job.line, job.line - 1):
                out.append(
                    Violation(
                        rel=rel,
                        line=line,
                        rule="FINOPS-008",
                        message=(
                            f"runner '{_safe_display(offending_runner)}' uses expensive OS or "
                            "mutable '-latest' tag; prefer pinned Linux SKU such as "
                            "'ubuntu-24.04' or 'ubuntu-slim'"
                        ),
                        severity=runner_sev,
                    )
                )

    # FINOPS-009: missing timeout-minutes on non-ubuntu-slim executable jobs
    for job in jobs:
        if not job.runs_on_items:
            continue
        norm_runners = tuple(_normalize_yaml_scalar(r) for r in job.runs_on_items)
        if norm_runners == ("ubuntu-slim",):
            continue
        if not job.has_timeout_minutes and not _is_allowed(
            allowances,
            "FINOPS-009",
            job.line,
            job.line - 1,
            job.runs_on_line,
            job.runs_on_line - 1,
        ):
            out.append(
                Violation(
                    rel=rel,
                    line=job.line,
                    rule="FINOPS-009",
                    message=(
                        f"job '{_safe_display(job.name)}' must set explicit 'timeout-minutes:' "
                        "(default GitHub timeout is 360 min)"
                    ),
                    severity="error" if strict_finops else "warning",
                )
            )

    # FINOPS-010: on.pull_request.paths or paths-ignore in CI/gate/test/lint workflows
    is_ci_wf = CI_NAME_RE.search(stem_low) is not None or CI_NAME_RE.search(wf_name_low) is not None
    if is_ci_wf and triggers.has_pr_paths:
        line = triggers.pr_paths_line or triggers.on_line or 1
        if not _is_allowed(
            allowances,
            "FINOPS-010",
            triggers.on_line,
            triggers.on_line - 1,
            triggers.pr_paths_line,
            triggers.pr_paths_line - 1,
            name_line,
            name_line - 1,
            1,
        ):
            out.append(
                Violation(
                    rel=rel,
                    line=line,
                    rule="FINOPS-010",
                    message=(
                        "CI/gate workflow must not use 'on.pull_request.paths' or "
                        "'paths-ignore' (can stall required_checks)"
                    ),
                    severity="error" if strict_finops else "warning",
                )
            )

    return out


def lint_workflow_text(text: str, rel: str, *, strict_finops: bool = False) -> list[Violation]:
    """Scan workflow YAML text and return ordered violations."""
    violations: list[Violation] = []
    allowances: dict[int, set[str]] = {}
    top_missing_perm_allowed = False

    block_parent_indent: int | None = None
    capturing_run_block = False

    top_indent: int | None = None
    workflow_name = ""
    name_line = 0

    triggers = _TriggerState()
    on_indent: int | None = None
    on_event_indent: int | None = None
    current_on_event: str | None = None
    on_sub_indent: int | None = None
    on_sub_list_target: str | None = None

    top_concurrency_indent: int | None = None
    top_concurrency_line = 0
    top_concurrency_cancellable: bool | None = None

    has_top_permissions = False
    top_perm_indent: int | None = None
    top_perm_scalar = ""
    top_perm_items: dict[str, str] = {}
    pending_top_permissions_indent: int | None = None

    jobs_indent: int | None = None
    jobs_line = 0
    job_indent: int | None = None
    job_prop_indent: int | None = None
    pending_job_permissions_indent: int | None = None
    job_perm_indent: int | None = None
    job_runs_on_indent: int | None = None
    job_needs_indent: int | None = None
    job_concurrency_indent: int | None = None
    job_strategy_indent: int | None = None
    job_defaults_indent: int | None = None
    job_defaults_run_indent: int | None = None

    steps_indent: int | None = None
    step_dash_indent: int | None = None
    step_prop_indent: int | None = None
    with_indent: int | None = None
    step_flow_depth = 0
    step_flow_with_depth: int | None = None

    saw_yaml_key = False
    jobs: list[_JobState] = []
    current_job: _JobState | None = None
    current_step: _StepState | None = None

    def finalize_step() -> None:
        nonlocal current_step, step_prop_indent, with_indent, step_flow_depth, step_flow_with_depth
        if current_step is None:
            return
        if current_step.run_lines:
            current_step.run_text = "\n".join(current_step.run_lines)
        if (
            current_step.uses is not None
            and current_step.uses.lower().startswith("actions/checkout@")
            and current_step.persist_credentials != "false"
        ):
            line = current_step.uses_line or current_step.start_line
            if not _is_allowed(
                allowances,
                "checkout-persist-credentials",
                line,
                line - 1,
                current_step.start_line,
                current_step.start_line - 1,
            ):
                violations.append(
                    Violation(
                        rel=rel,
                        line=line,
                        rule="checkout-persist-credentials",
                        message=(
                            "actions/checkout must set `with: { persist-credentials: false }`"
                        ),
                    )
                )
        current_step = None
        step_prop_indent = None
        with_indent = None
        step_flow_depth = 0
        step_flow_with_depth = None

    def check_uses(val: str, line: int) -> None:
        cleaned = _unquote_yaml_scalar(val)
        if not _is_pinned_uses(cleaned) and not _is_allowed(
            allowances, "unpinned-action", line, line - 1
        ):
            violations.append(
                Violation(
                    rel=rel,
                    line=line,
                    rule="unpinned-action",
                    message=(
                        f"action '{_safe_display(cleaned)}' must be pinned to a 40-char "
                        "commit SHA, ./local path, or docker://...@sha256:<64-hex>"
                    ),
                )
            )

    def check_permissions_value(val: str, line: int) -> None:
        cleaned = _normalize_yaml_scalar(val)
        if cleaned == "write-all" and not _is_allowed(
            allowances, "permissions-write-all", line, line - 1
        ):
            violations.append(
                Violation(
                    rel=rel,
                    line=line,
                    rule="permissions-write-all",
                    message="replace 'permissions: write-all' with least-privilege scopes",
                )
            )

    def apply_with_kv(step: _StepState, key: str, val: str) -> None:
        key_low = key.lower()
        step.with_values[key_low] = _unquote_yaml_scalar(val)
        if key == "persist-credentials":
            step.persist_credentials = _normalize_yaml_scalar(val)

    def apply_with_flow(step: _StepState, val: str) -> None:
        for k, v in _parse_flow_mapping(val).items():
            apply_with_kv(step, k, v)

    def process_step_key(
        step: _StepState, key: str, val: str, lineno: int, key_col: int
    ) -> int | None:
        nonlocal with_indent, capturing_run_block
        if key == "uses":
            step.uses = _unquote_yaml_scalar(val)
            step.uses_line = lineno
            check_uses(val, lineno)
        elif key == "with":
            with_indent = key_col
            if val.startswith("{"):
                apply_with_flow(step, val)
        elif key == "id":
            step.step_id = _unquote_yaml_scalar(val)
        elif key == "name":
            step.step_name = _unquote_yaml_scalar(val)
        elif key == "if":
            step.step_if = _unquote_yaml_scalar(val)
        elif key == "working-directory":
            step.working_dir = _unquote_yaml_scalar(val)
        elif key == "run":
            if _is_block_scalar_indicator(val):
                capturing_run_block = True
                return key_col
            step.run_lines.append(val)
        if _is_block_scalar_indicator(val):
            capturing_run_block = False
            return key_col
        return None

    def process_flow_step_line(text_segment: str, line: int) -> None:
        nonlocal step_flow_depth, step_flow_with_depth
        if current_step is None:
            return
        prev_depth = step_flow_depth
        content, new_depth = _scan_flow_line(text_segment, prev_depth)
        step_flow_depth = new_depth

        for raw_entry in _split_flow_entries(content):
            entry = raw_entry.strip()
            if entry.endswith("}") and _flow_brace_delta(entry) < 0:
                entry = entry[:-1].rstrip()
            kv = _parse_key_value(entry)
            if kv is None:
                continue
            key, val = kv
            if step_flow_with_depth is not None and prev_depth > step_flow_with_depth:
                apply_with_kv(current_step, key, val)
            else:
                if key == "uses":
                    current_step.uses = _unquote_yaml_scalar(val)
                    current_step.uses_line = line
                    check_uses(val, line)
                elif key == "with":
                    if val.startswith("{"):
                        apply_with_flow(current_step, val)
                        if new_depth > prev_depth:
                            step_flow_with_depth = prev_depth
                elif key == "id":
                    current_step.step_id = _unquote_yaml_scalar(val)
                elif key == "name":
                    current_step.step_name = _unquote_yaml_scalar(val)
                elif key == "if":
                    current_step.step_if = _unquote_yaml_scalar(val)
                elif key == "working-directory":
                    current_step.working_dir = _unquote_yaml_scalar(val)
                elif key == "run":
                    current_step.run_lines.append(val)

        if step_flow_with_depth is not None and new_depth <= step_flow_with_depth:
            step_flow_with_depth = None

    def apply_on_event_flow(ev: str, val: str, lineno: int) -> None:
        parsed = _parse_flow_mapping(val)
        if not parsed:
            return
        if ev == "push":
            if "branches" in parsed:
                bval = parsed["branches"]
                if bval.startswith("["):
                    triggers.push_branches.extend(_parse_flow_list(bval))
                elif bval:
                    triggers.push_branches.append(_unquote_yaml_scalar(bval))
            if "branches-ignore" in parsed:
                bival = parsed["branches-ignore"]
                if bival.startswith("["):
                    triggers.push_branches_ignore.extend(_parse_flow_list(bival))
                elif bival:
                    triggers.push_branches_ignore.append(_unquote_yaml_scalar(bival))
            if "tags" in parsed:
                triggers.has_push_tags = True
            if "paths" in parsed or "paths-ignore" in parsed:
                triggers.has_push_paths = True
        elif ev == "pull_request" and ("paths" in parsed or "paths-ignore" in parsed):
            triggers.has_pr_paths = True
            triggers.pr_paths_line = lineno

    def reset_job_substates() -> None:
        nonlocal pending_job_permissions_indent, job_perm_indent, job_runs_on_indent
        nonlocal job_needs_indent, job_concurrency_indent, job_strategy_indent
        nonlocal job_defaults_indent, job_defaults_run_indent
        pending_job_permissions_indent = None
        job_perm_indent = None
        job_runs_on_indent = None
        job_needs_indent = None
        job_concurrency_indent = None
        job_strategy_indent = None
        job_defaults_indent = None
        job_defaults_run_indent = None

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue

        leading_ws = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
        indent = len(leading_ws)

        if block_parent_indent is not None:
            if indent > block_parent_indent:
                if capturing_run_block and current_step is not None:
                    current_step.run_lines.append(raw_line)
                continue
            block_parent_indent = None
            capturing_run_block = False

        code_part, comment_part = _split_yaml_comment(raw_line)
        if comment_part:
            allow_match = ALLOW_DIRECTIVE_RE.search(comment_part)
            if (
                allow_match is not None
                and len(allow_match.group("reason").strip()) >= MIN_ALLOW_REASON_LEN
            ):
                rule_key = allow_match.group("rule").lower()
                allowances.setdefault(lineno, set()).add(rule_key)
                if rule_key == "missing-permissions" and jobs_indent is None and indent == 0:
                    top_missing_perm_allowed = True

        stripped = code_part.lstrip(" \t")
        has_dash_tab = False
        if stripped.startswith("-") and len(stripped) > 1 and stripped[1] in (" ", "\t"):
            dash_ws = stripped[1 : len(stripped) - len(stripped[1:].lstrip(" \t"))]
            has_dash_tab = "\t" in dash_ws

        if ("\t" in leading_ws or has_dash_tab) and not _is_allowed(
            allowances, "no-tab", lineno, lineno - 1
        ):
            violations.append(
                Violation(
                    rel=rel,
                    line=lineno,
                    rule="no-tab",
                    message="tab character in YAML indentation; use spaces instead",
                )
            )

        if not stripped or stripped in {"---", "..."}:
            continue

        if step_flow_depth > 0 and current_step is not None:
            process_flow_step_line(stripped, lineno)
            continue

        is_seq_item = stripped == "-" or stripped.startswith(("- ", "-\t"))

        if pending_top_permissions_indent is not None:
            if indent > pending_top_permissions_indent:
                if _parse_key_value(stripped) is None:
                    check_permissions_value(stripped, lineno)
                    top_perm_scalar = _normalize_yaml_scalar(stripped)
                has_top_permissions = True
                pending_top_permissions_indent = None
            else:
                pending_top_permissions_indent = None

        if pending_job_permissions_indent is not None:
            if current_job is not None and indent > pending_job_permissions_indent:
                if _parse_key_value(stripped) is None:
                    check_permissions_value(stripped, lineno)
                    current_job.perm_scalar = _normalize_yaml_scalar(stripped)
                current_job.has_permissions = True
                pending_job_permissions_indent = None
            else:
                pending_job_permissions_indent = None

        if top_indent is None:
            top_indent = indent

        if current_step is not None and (
            steps_indent is None
            or indent < steps_indent
            or (indent == steps_indent and not is_seq_item)
            or (step_dash_indent is not None and indent < step_dash_indent)
        ):
            finalize_step()

        if steps_indent is not None and (
            indent < steps_indent or (indent == steps_indent and not is_seq_item)
        ):
            steps_indent = None
            step_dash_indent = None

        if on_sub_indent is not None and (
            indent < on_sub_indent or (indent == on_sub_indent and not is_seq_item)
        ):
            on_sub_indent = None
            on_sub_list_target = None

        if on_event_indent is not None and (
            indent < on_event_indent or (indent == on_event_indent and not is_seq_item)
        ):
            if indent < on_event_indent:
                on_event_indent = None
            current_on_event = None
            on_sub_indent = None
            on_sub_list_target = None

        if on_indent is not None and (
            indent < on_indent or (indent == on_indent and not is_seq_item)
        ):
            on_indent = None
            on_event_indent = None
            current_on_event = None
            on_sub_indent = None
            on_sub_list_target = None

        if top_concurrency_indent is not None and indent <= top_concurrency_indent:
            top_concurrency_indent = None

        if top_perm_indent is not None and indent <= top_perm_indent:
            top_perm_indent = None

        if current_job is not None and job_indent is not None and indent <= job_indent:
            current_job = None
            job_prop_indent = None
            reset_job_substates()

        if jobs_indent is not None and indent <= jobs_indent:
            jobs_indent = None
            job_indent = None
            job_prop_indent = None
            reset_job_substates()

        if job_perm_indent is not None and indent <= job_perm_indent:
            job_perm_indent = None
        if job_runs_on_indent is not None and (
            indent < job_runs_on_indent or (indent == job_runs_on_indent and not is_seq_item)
        ):
            job_runs_on_indent = None
        if job_needs_indent is not None and (
            indent < job_needs_indent or (indent == job_needs_indent and not is_seq_item)
        ):
            job_needs_indent = None
        if job_concurrency_indent is not None and indent <= job_concurrency_indent:
            job_concurrency_indent = None
        if job_strategy_indent is not None and indent <= job_strategy_indent:
            job_strategy_indent = None
        if job_defaults_run_indent is not None and indent <= job_defaults_run_indent:
            job_defaults_run_indent = None
        if job_defaults_indent is not None and indent <= job_defaults_indent:
            job_defaults_indent = None

        if with_indent is not None and indent <= with_indent:
            with_indent = None

        next_block_indent: int | None = None

        if indent == top_indent and not is_seq_item:
            kv = _parse_key_value(stripped)
            if kv is not None:
                saw_yaml_key = True
                key, val = kv
                if key == "name":
                    workflow_name = _unquote_yaml_scalar(val)
                    name_line = lineno
                elif key == "on":
                    triggers.on_line = lineno
                    if val and not _is_yaml_anchor_or_tag_only(val):
                        stripped_val = _strip_anchor_or_tag_prefix(val)
                        if stripped_val.startswith("["):
                            for ev in _parse_flow_list(stripped_val):
                                ev_low = ev.lower()
                                triggers.events.add(ev_low)
                                if ev_low == "push":
                                    triggers.push_line = lineno
                        elif stripped_val.startswith("{"):
                            for ev, ev_val in _parse_flow_mapping(stripped_val).items():
                                ev_low = ev.lower()
                                triggers.events.add(ev_low)
                                if ev_low == "push":
                                    triggers.push_line = lineno
                                apply_on_event_flow(ev_low, ev_val, lineno)
                        else:
                            ev_low = _normalize_yaml_scalar(val)
                            triggers.events.add(ev_low)
                            if ev_low == "push":
                                triggers.push_line = lineno
                    else:
                        on_indent = indent
                elif key == "concurrency":
                    top_concurrency_line = lineno
                    if val.startswith("{"):
                        cmap = _parse_flow_mapping(val)
                        if "cancel-in-progress" in cmap:
                            top_concurrency_cancellable = _is_cancellable_value(
                                cmap["cancel-in-progress"]
                            )
                    else:
                        top_concurrency_indent = indent
                elif key == "permissions":
                    if val and not _is_yaml_anchor_or_tag_only(val):
                        has_top_permissions = True
                        pending_top_permissions_indent = None
                        check_permissions_value(val, lineno)
                        if val.startswith("{"):
                            top_perm_items.update(
                                {
                                    k.lower(): _normalize_yaml_scalar(v)
                                    for k, v in _parse_flow_mapping(val).items()
                                }
                            )
                        else:
                            top_perm_scalar = _normalize_yaml_scalar(val)
                    else:
                        pending_top_permissions_indent = indent
                        top_perm_indent = indent
                elif key == "jobs":
                    jobs_indent = indent
                    jobs_line = lineno
                    if _is_allowed(allowances, "missing-permissions", lineno, lineno - 1):
                        top_missing_perm_allowed = True
                elif key == "uses":
                    check_uses(val, lineno)
                if _is_block_scalar_indicator(val):
                    capturing_run_block = False
                    next_block_indent = indent
        elif on_indent is not None and (
            indent > on_indent or (indent == on_indent and is_seq_item)
        ):
            if on_event_indent is None and is_seq_item:
                ev_low = _normalize_yaml_scalar(stripped[1:].lstrip(" \t"))
                if ev_low:
                    triggers.events.add(ev_low)
                    if ev_low == "push":
                        triggers.push_line = lineno
            else:
                if on_event_indent is None and not is_seq_item:
                    on_event_indent = indent
                if on_event_indent is not None and indent == on_event_indent and not is_seq_item:
                    kv = _parse_key_value(stripped)
                    if kv is not None:
                        key, val = kv
                        ev_low = key.lower()
                        current_on_event = ev_low
                        triggers.events.add(ev_low)
                        if ev_low == "push":
                            triggers.push_line = lineno
                        if val.startswith("{"):
                            apply_on_event_flow(ev_low, val, lineno)
                        if _is_block_scalar_indicator(val):
                            capturing_run_block = False
                            next_block_indent = indent
                elif current_on_event == "schedule":
                    body = stripped[1:].lstrip(" \t") if is_seq_item else stripped
                    kv = _parse_key_value(body)
                    if kv is not None and kv[0].lower() == "cron":
                        triggers.schedules.append((lineno, _unquote_yaml_scalar(kv[1])))
                elif current_on_event in ("push", "pull_request"):
                    if on_sub_list_target is not None and is_seq_item:
                        item_val = _unquote_yaml_scalar(stripped[1:].lstrip(" \t")).strip()
                        if on_sub_list_target == "push_branches" and item_val:
                            triggers.push_branches.append(item_val)
                        elif on_sub_list_target == "push_branches_ignore" and item_val:
                            triggers.push_branches_ignore.append(item_val)
                    elif not is_seq_item:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            key, val = kv
                            key_low = key.lower()
                            on_sub_indent = indent
                            on_sub_list_target = None
                            if current_on_event == "push":
                                if key_low == "branches":
                                    if val.startswith("["):
                                        triggers.push_branches.extend(_parse_flow_list(val))
                                    elif val:
                                        triggers.push_branches.append(_unquote_yaml_scalar(val))
                                    else:
                                        on_sub_list_target = "push_branches"
                                elif key_low == "branches-ignore":
                                    if val.startswith("["):
                                        triggers.push_branches_ignore.extend(_parse_flow_list(val))
                                    elif val:
                                        triggers.push_branches_ignore.append(
                                            _unquote_yaml_scalar(val)
                                        )
                                    else:
                                        on_sub_list_target = "push_branches_ignore"
                                elif key_low == "tags":
                                    triggers.has_push_tags = True
                                elif key_low in ("paths", "paths-ignore"):
                                    triggers.has_push_paths = True
                            elif current_on_event == "pull_request" and key_low in (
                                "paths",
                                "paths-ignore",
                            ):
                                triggers.has_pr_paths = True
                                triggers.pr_paths_line = lineno
        elif top_concurrency_indent is not None and indent > top_concurrency_indent:
            kv = _parse_key_value(stripped)
            if kv is not None and kv[0].lower() == "cancel-in-progress":
                top_concurrency_cancellable = _is_cancellable_value(kv[1])
        elif top_perm_indent is not None and indent > top_perm_indent:
            kv = _parse_key_value(stripped)
            if kv is not None:
                top_perm_items[kv[0].lower()] = _normalize_yaml_scalar(kv[1])
        elif jobs_indent is not None and indent > jobs_indent:
            if job_indent is None and not is_seq_item:
                job_indent = indent
            if job_indent is not None and indent == job_indent and not is_seq_item:
                kv = _parse_key_value(stripped)
                if kv is not None:
                    saw_yaml_key = True
                    key, val = kv
                    current_job = _JobState(name=key, line=lineno)
                    jobs.append(current_job)
                    job_prop_indent = None
                    reset_job_substates()
                    if _is_block_scalar_indicator(val):
                        capturing_run_block = False
                        next_block_indent = indent
            elif current_job is not None:
                in_steps = steps_indent is not None and (
                    indent > steps_indent or (indent == steps_indent and is_seq_item)
                )
                if in_steps:
                    if is_seq_item:
                        if step_dash_indent is None:
                            step_dash_indent = indent
                        if indent == step_dash_indent:
                            finalize_step()
                            current_step = _StepState(start_line=lineno)
                            current_job.steps.append(current_step)
                            after_dash = stripped[1:].lstrip(" \t")
                            key_col = indent + (len(stripped) - len(after_dash))
                            if _is_block_scalar_indicator(after_dash):
                                capturing_run_block = False
                                next_block_indent = indent
                            elif after_dash.startswith("{"):
                                process_flow_step_line(after_dash, lineno)
                            else:
                                kv = _parse_key_value(after_dash)
                                if kv is not None:
                                    step_prop_indent = key_col
                                    nb = process_step_key(
                                        current_step, kv[0], kv[1], lineno, key_col
                                    )
                                    if nb is not None:
                                        next_block_indent = nb
                        elif current_step is not None:
                            after_dash = stripped[1:].lstrip(" \t")
                            if _is_block_scalar_indicator(after_dash):
                                capturing_run_block = False
                                next_block_indent = indent
                            else:
                                kv = _parse_key_value(after_dash)
                                if kv is not None and _is_block_scalar_indicator(kv[1]):
                                    capturing_run_block = False
                                    next_block_indent = indent + (len(stripped) - len(after_dash))
                    elif current_step is not None:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            key, val = kv
                            if with_indent is not None and indent > with_indent:
                                apply_with_kv(current_step, key, val)
                                if _is_block_scalar_indicator(val):
                                    capturing_run_block = False
                                    next_block_indent = indent
                            else:
                                if step_prop_indent is None:
                                    step_prop_indent = indent
                                if indent == step_prop_indent:
                                    nb = process_step_key(current_step, key, val, lineno, indent)
                                    if nb is not None:
                                        next_block_indent = nb
                                elif _is_block_scalar_indicator(val):
                                    capturing_run_block = False
                                    next_block_indent = indent
                else:
                    if job_prop_indent is None and not is_seq_item:
                        job_prop_indent = indent
                    if (
                        job_prop_indent is not None
                        and indent == job_prop_indent
                        and not is_seq_item
                    ):
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            key, val = kv
                            if key == "permissions":
                                if val and not _is_yaml_anchor_or_tag_only(val):
                                    current_job.has_permissions = True
                                    pending_job_permissions_indent = None
                                    check_permissions_value(val, lineno)
                                    if val.startswith("{"):
                                        current_job.perm_items.update(
                                            {
                                                k.lower(): _normalize_yaml_scalar(v)
                                                for k, v in _parse_flow_mapping(val).items()
                                            }
                                        )
                                    else:
                                        current_job.perm_scalar = _normalize_yaml_scalar(val)
                                else:
                                    pending_job_permissions_indent = indent
                                    job_perm_indent = indent
                            elif key == "runs-on":
                                current_job.runs_on_line = lineno
                                current_job.runs_on_raw = val
                                if val.startswith("["):
                                    current_job.runs_on_items.extend(_parse_flow_list(val))
                                elif val:
                                    current_job.runs_on_items.append(_unquote_yaml_scalar(val))
                                else:
                                    job_runs_on_indent = indent
                            elif key == "timeout-minutes":
                                current_job.has_timeout_minutes = True
                            elif key == "environment":
                                current_job.has_environment = True
                            elif key == "services":
                                current_job.has_services = True
                            elif key == "strategy":
                                if val.startswith("{") and "matrix" in _parse_flow_mapping(val):
                                    current_job.has_matrix = True
                                else:
                                    job_strategy_indent = indent
                            elif key == "needs":
                                if val.startswith("["):
                                    current_job.needs.extend(_parse_flow_list(val))
                                elif val:
                                    current_job.needs.append(_unquote_yaml_scalar(val).strip())
                                else:
                                    job_needs_indent = indent
                            elif key == "concurrency":
                                current_job.concurrency_line = lineno
                                if val.startswith("{"):
                                    cmap = _parse_flow_mapping(val)
                                    if "cancel-in-progress" in cmap:
                                        current_job.concurrency_cancellable = _is_cancellable_value(
                                            cmap["cancel-in-progress"]
                                        )
                                else:
                                    job_concurrency_indent = indent
                            elif key == "defaults":
                                job_defaults_indent = indent
                            elif key == "steps":
                                steps_indent = indent
                                step_dash_indent = None
                            elif key == "uses":
                                current_job.has_reusable_uses = True
                                check_uses(val, lineno)
                            if _is_block_scalar_indicator(val):
                                capturing_run_block = False
                                next_block_indent = indent
                    elif job_perm_indent is not None and indent > job_perm_indent:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            current_job.perm_items[kv[0].lower()] = _normalize_yaml_scalar(kv[1])
                    elif job_runs_on_indent is not None and is_seq_item:
                        item_val = _unquote_yaml_scalar(stripped[1:].lstrip(" \t")).strip()
                        if item_val:
                            current_job.runs_on_items.append(item_val)
                            if not current_job.runs_on_raw:
                                current_job.runs_on_raw = item_val
                    elif job_needs_indent is not None and is_seq_item:
                        item_val = _unquote_yaml_scalar(stripped[1:].lstrip(" \t")).strip()
                        if item_val:
                            current_job.needs.append(item_val)
                    elif job_concurrency_indent is not None and indent > job_concurrency_indent:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            if kv[0].lower() == "cancel-in-progress":
                                current_job.concurrency_cancellable = _is_cancellable_value(kv[1])
                            if _is_block_scalar_indicator(kv[1]):
                                capturing_run_block = False
                                next_block_indent = indent
                    elif job_strategy_indent is not None and indent > job_strategy_indent:
                        body = stripped[1:].lstrip(" \t") if is_seq_item else stripped
                        if is_seq_item and _is_block_scalar_indicator(body):
                            capturing_run_block = False
                            next_block_indent = indent
                        else:
                            kv = _parse_key_value(body)
                            if kv is not None:
                                if kv[0] == "matrix":
                                    current_job.has_matrix = True
                                if _is_block_scalar_indicator(kv[1]):
                                    capturing_run_block = False
                                    key_col = (
                                        indent + (len(stripped) - len(body))
                                        if is_seq_item
                                        else indent
                                    )
                                    next_block_indent = key_col
                    elif job_defaults_run_indent is not None and indent > job_defaults_run_indent:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            if kv[0] == "working-directory":
                                current_job.default_working_dir = _unquote_yaml_scalar(kv[1])
                            if _is_block_scalar_indicator(kv[1]):
                                capturing_run_block = False
                                next_block_indent = indent
                    elif job_defaults_indent is not None and indent > job_defaults_indent:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            if kv[0] == "run":
                                job_defaults_run_indent = indent
                            if _is_block_scalar_indicator(kv[1]):
                                capturing_run_block = False
                                next_block_indent = indent
                    else:
                        body = stripped[1:].lstrip(" \t") if is_seq_item else stripped
                        if is_seq_item and _is_block_scalar_indicator(body):
                            capturing_run_block = False
                            next_block_indent = indent
                        else:
                            kv = _parse_key_value(body)
                            if kv is not None and _is_block_scalar_indicator(kv[1]):
                                capturing_run_block = False
                                key_col = (
                                    indent + (len(stripped) - len(body)) if is_seq_item else indent
                                )
                                next_block_indent = key_col
        else:
            body = stripped[1:].lstrip(" \t") if is_seq_item else stripped
            kv = _parse_key_value(body)
            if kv is not None:
                saw_yaml_key = True
                key, val = kv
                if key == "uses":
                    check_uses(val, lineno)
                if _is_block_scalar_indicator(val):
                    capturing_run_block = False
                    key_col = indent + (len(stripped) - len(body)) if is_seq_item else indent
                    next_block_indent = key_col

        if next_block_indent is None:
            body = stripped[1:].lstrip(" \t") if is_seq_item else stripped
            key_col = indent + (len(stripped) - len(body)) if is_seq_item else indent
            if is_seq_item and _is_block_scalar_indicator(body):
                capturing_run_block = False
                next_block_indent = indent
            else:
                fallback_kv = _parse_key_value(body)
                if fallback_kv is not None and _is_block_scalar_indicator(fallback_kv[1]):
                    capturing_run_block = False
                    next_block_indent = key_col

        if next_block_indent is not None:
            block_parent_indent = next_block_indent

    finalize_step()

    if not has_top_permissions and not top_missing_perm_allowed:
        if jobs:
            for job in jobs:
                if not job.has_permissions and not _is_allowed(
                    allowances, "missing-permissions", job.line, job.line - 1
                ):
                    violations.append(
                        Violation(
                            rel=rel,
                            line=job.line,
                            rule="missing-permissions",
                            message=(
                                f"job '{_safe_display(job.name)}' must declare explicit "
                                "'permissions:' (or set top-level 'permissions:')"
                            ),
                        )
                    )
        elif saw_yaml_key:
            violations.append(
                Violation(
                    rel=rel,
                    line=1,
                    rule="missing-permissions",
                    message="workflow must declare explicit 'permissions:' at top level or per job",
                )
            )

    violations.extend(
        _evaluate_finops_rules(
            rel=rel,
            strict_finops=strict_finops,
            allowances=allowances,
            workflow_name=workflow_name,
            name_line=name_line,
            triggers=triggers,
            top_concurrency_line=top_concurrency_line,
            top_concurrency_cancellable=top_concurrency_cancellable,
            has_top_permissions=has_top_permissions,
            top_perm_scalar=top_perm_scalar,
            top_perm_items=top_perm_items,
            jobs_line=jobs_line,
            jobs=jobs,
        )
    )

    violations.sort(key=lambda item: (item.line, item.rule))
    return violations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Static offline lint for GitHub Actions workflows (stdlib-only)."
    )
    parser.add_argument(
        "--strict-finops",
        action="store_true",
        help="Promote FinOps warnings (including FINOPS-009 and FINOPS-010) to failure.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="workflow files or directories to scan (default: .github/workflows/*.y*ml)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2

    cwd = Path.cwd()
    files, discovery_errors = discover_workflows(list(args.paths), cwd)
    if discovery_errors:
        for err in discovery_errors:
            print(err)
        return 2

    if not files:
        print("GITHUB WORKFLOWS CHECK PASSED: 0 workflow file(s) found.")
        return 0

    strict_finops = bool(args.strict_finops)
    all_violations: list[Violation] = []
    fatal_errors: list[str] = []
    for path in files:
        rel = _relative(path, cwd)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            fatal_errors.append(f"{rel}: could not read file ({type(exc).__name__}: {exc})")
            continue
        all_violations.extend(lint_workflow_text(text, rel, strict_finops=strict_finops))

    if fatal_errors:
        for err in fatal_errors:
            print(err)
        return 2

    if not all_violations:
        print(f"GITHUB WORKFLOWS CHECK PASSED: {len(files)} workflow file(s) checked.")
        return 0

    has_error = any(v.severity == "error" for v in all_violations)
    if has_error or strict_finops:
        print(f"GITHUB WORKFLOWS CHECK FAILED: {len(all_violations)} violation(s)")
        for violation in all_violations:
            print(f"  {violation.format()}")
        return 1

    print(
        f"GITHUB WORKFLOWS CHECK PASSED: {len(files)} workflow file(s) checked "
        f"({len(all_violations)} warning(s))."
    )
    for violation in all_violations:
        print(f"  {violation.format()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
