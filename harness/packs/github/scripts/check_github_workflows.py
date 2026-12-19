"""Gate: static offline lint for GitHub Actions workflows (stdlib-only, no PyYAML).

Inspects `.github/workflows/*.yml` and `.github/workflows/*.yaml` using a linear
indentation-based YAML scanner preserving exact 1-based line numbers. Rules:
  - `no-tab`: tab character in YAML indentation prefix
  - `unpinned-action`: external `uses:` without 40-hex commit SHA (allows `./` and
    `docker://...@sha256:<64 hex>`)
  - `permissions-write-all`: `permissions: write-all` at top level or job level
  - `missing-permissions`: missing explicit `permissions:` at top level and on a job
  - `checkout-persist-credentials`: `actions/checkout@` step without `persist-credentials: false`

Supports explicit justified suppressions via:
  `# workflow-lint: allow <rule> - <reason>`

Usage:
  python harness/packs/github/scripts/check_github_workflows.py [PATH ...]

Exit code: 0 when clean or no workflows exist, 1 when violations exist,
2 on IO/encoding/usage errors. Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

WORKFLOW_SUFFIXES = frozenset({".yml", ".yaml"})
BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*$")
KEY_VALUE_RE = re.compile(
    r"""^(?:(?P<qkey>"[^"]+"|'[^']+')\s*:\s*(?P<qval>.*)|(?P<key>[A-Za-z0-9_.*-]+)\s*:(?:\s+(?P<val>.*)|\s*))$"""
)
ALLOW_DIRECTIVE_RE = re.compile(
    r"#\s*workflow-lint:\s*allow\s+(?P<rule>[a-z0-9-]+)\s+-\s*(?P<reason>\S.*)"
)
PINNED_SHA40_RE = re.compile(r"^[^\s@]+@[0-9a-fA-F]{40}$")
PINNED_DOCKER_RE = re.compile(r"^docker://\S+@sha256:[0-9a-fA-F]{64}$")
MIN_ALLOW_REASON_LEN = 3


@dataclass(frozen=True, slots=True)
class Violation:
    rel: str
    line: int
    rule: str
    message: str

    def format(self) -> str:
        return f"{self.rel}:{self.line}: [{self.rule}] {self.message}"


@dataclass(slots=True)
class _JobState:
    name: str
    line: int
    has_permissions: bool = False


@dataclass(slots=True)
class _StepState:
    start_line: int
    uses: str | None = None
    uses_line: int = 0
    persist_credentials: str | None = None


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


def _normalize_yaml_scalar(value: str) -> str:
    """Strip leading YAML anchors/tags, unquote, strip whitespace, and lowercase."""
    cleaned = value.strip()
    while cleaned.startswith(("&", "!")):
        parts = cleaned.split(None, 1)
        if len(parts) != 2:
            break
        cleaned = parts[1].strip()
    return _unquote_yaml_scalar(cleaned).strip().lower()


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
    """Split flow mapping entries on commas at depth 0 outside quotes."""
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


def _is_pinned_uses(value: str) -> bool:
    if not value:
        return False
    if value.startswith("./"):
        return len(value) > 2
    if PINNED_DOCKER_RE.fullmatch(value) is not None:
        return True
    return PINNED_SHA40_RE.fullmatch(value) is not None


def _extract_flow_persist_credentials(val: str) -> str | None:
    if not val.startswith("{"):
        return None
    content, _ = _scan_flow_line(val, 0)
    result: str | None = None
    for raw_entry in _split_flow_entries(content):
        kv = _parse_key_value(raw_entry)
        if kv is None:
            continue
        key, entry_val = kv
        if key == "persist-credentials":
            result = _normalize_yaml_scalar(entry_val)
    return result


def _is_block_scalar_indicator(val: str) -> bool:
    return bool(val) and BLOCK_SCALAR_RE.fullmatch(val.strip()) is not None


def _is_allowed(allowances: dict[int, set[str]], rule: str, *lines: int) -> bool:
    return any(line > 0 and rule in allowances.get(line, ()) for line in lines)


def lint_workflow_text(text: str, rel: str) -> list[Violation]:
    """Scan workflow YAML text and return ordered violations."""
    violations: list[Violation] = []
    allowances: dict[int, set[str]] = {}
    top_missing_perm_allowed = False

    block_parent_indent: int | None = None
    top_indent: int | None = None
    jobs_indent: int | None = None
    job_indent: int | None = None
    job_prop_indent: int | None = None
    steps_indent: int | None = None
    step_dash_indent: int | None = None
    with_indent: int | None = None

    has_top_permissions = False
    pending_top_permissions_indent: int | None = None
    pending_job_permissions_indent: int | None = None
    step_flow_depth = 0
    step_flow_with_depth: int | None = None
    saw_yaml_key = False
    jobs: list[_JobState] = []
    current_job: _JobState | None = None
    current_step: _StepState | None = None

    def finalize_step() -> None:
        nonlocal current_step, with_indent, step_flow_depth, step_flow_with_depth
        if current_step is None:
            return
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
                        f"action '{cleaned}' must be pinned to a 40-char commit SHA, "
                        "./local path, or docker://...@sha256:<64-hex>"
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
                if key == "persist-credentials":
                    current_step.persist_credentials = _normalize_yaml_scalar(val)
            else:
                if key == "uses":
                    current_step.uses = _unquote_yaml_scalar(val)
                    current_step.uses_line = line
                    check_uses(val, line)
                elif key == "with":
                    flow_val = _extract_flow_persist_credentials(val)
                    if flow_val is not None:
                        current_step.persist_credentials = flow_val
                    elif val.startswith("{") and new_depth > prev_depth:
                        step_flow_with_depth = prev_depth

        if step_flow_with_depth is not None and new_depth <= step_flow_with_depth:
            step_flow_with_depth = None

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue

        leading_ws = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
        indent = len(leading_ws)

        if block_parent_indent is not None:
            if indent > block_parent_indent:
                continue
            block_parent_indent = None

        code_part, comment_part = _split_yaml_comment(raw_line)
        if comment_part:
            allow_match = ALLOW_DIRECTIVE_RE.search(comment_part)
            if (
                allow_match is not None
                and len(allow_match.group("reason").strip()) >= MIN_ALLOW_REASON_LEN
            ):
                allowances.setdefault(lineno, set()).add(allow_match.group("rule"))
                if (
                    allow_match.group("rule") == "missing-permissions"
                    and jobs_indent is None
                    and indent == 0
                ):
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
                has_top_permissions = True
                pending_top_permissions_indent = None
            else:
                pending_top_permissions_indent = None

        if pending_job_permissions_indent is not None:
            if current_job is not None and indent > pending_job_permissions_indent:
                if _parse_key_value(stripped) is None:
                    check_permissions_value(stripped, lineno)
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

        if current_job is not None and job_indent is not None and indent <= job_indent:
            current_job = None
            job_prop_indent = None

        if jobs_indent is not None and indent <= jobs_indent:
            jobs_indent = None
            job_indent = None
            job_prop_indent = None

        if with_indent is not None and indent <= with_indent:
            with_indent = None

        next_block_indent: int | None = None

        if indent == top_indent and not is_seq_item:
            kv = _parse_key_value(stripped)
            if kv is not None:
                saw_yaml_key = True
                key, val = kv
                if key == "permissions":
                    if val and not _is_yaml_anchor_or_tag_only(val):
                        has_top_permissions = True
                        pending_top_permissions_indent = None
                        check_permissions_value(val, lineno)
                    else:
                        pending_top_permissions_indent = indent
                elif key == "jobs":
                    jobs_indent = indent
                    if _is_allowed(allowances, "missing-permissions", lineno, lineno - 1):
                        top_missing_perm_allowed = True
                elif key == "uses":
                    check_uses(val, lineno)
                if _is_block_scalar_indicator(val):
                    next_block_indent = indent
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
                    if _is_block_scalar_indicator(val):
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
                            after_dash = stripped[1:].lstrip(" \t")
                            key_col = indent + (len(stripped) - len(after_dash))
                            if _is_block_scalar_indicator(after_dash):
                                next_block_indent = indent
                            elif after_dash.startswith("{"):
                                process_flow_step_line(after_dash, lineno)
                            else:
                                kv = _parse_key_value(after_dash)
                                if kv is not None:
                                    key, val = kv
                                    if key == "uses":
                                        current_step.uses = _unquote_yaml_scalar(val)
                                        current_step.uses_line = lineno
                                        check_uses(val, lineno)
                                    elif key == "with":
                                        with_indent = key_col
                                        flow_val = _extract_flow_persist_credentials(val)
                                        if flow_val is not None:
                                            current_step.persist_credentials = flow_val
                                    if _is_block_scalar_indicator(val):
                                        next_block_indent = key_col
                    elif current_step is not None:
                        kv = _parse_key_value(stripped)
                        if kv is not None:
                            key, val = kv
                            if with_indent is not None and indent > with_indent:
                                if key == "persist-credentials":
                                    current_step.persist_credentials = _normalize_yaml_scalar(val)
                            else:
                                if key == "uses":
                                    current_step.uses = _unquote_yaml_scalar(val)
                                    current_step.uses_line = lineno
                                    check_uses(val, lineno)
                                elif key == "with":
                                    with_indent = indent
                                    flow_val = _extract_flow_persist_credentials(val)
                                    if flow_val is not None:
                                        current_step.persist_credentials = flow_val
                            if _is_block_scalar_indicator(val):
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
                                else:
                                    pending_job_permissions_indent = indent
                            elif key == "steps":
                                steps_indent = indent
                                step_dash_indent = None
                            elif key == "uses":
                                check_uses(val, lineno)
                            if _is_block_scalar_indicator(val):
                                next_block_indent = indent
        else:
            body = stripped[1:].lstrip(" \t") if is_seq_item else stripped
            kv = _parse_key_value(body)
            if kv is not None:
                saw_yaml_key = True
                key, val = kv
                if key == "uses":
                    check_uses(val, lineno)
                if _is_block_scalar_indicator(val):
                    key_col = indent + (len(stripped) - len(body)) if is_seq_item else indent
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
                                f"job '{job.name}' must declare explicit 'permissions:' "
                                "(or set top-level 'permissions:')"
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

    violations.sort(key=lambda item: (item.line, item.rule))
    return violations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Static offline lint for GitHub Actions workflows (stdlib-only)."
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

    all_violations: list[Violation] = []
    fatal_errors: list[str] = []
    for path in files:
        rel = _relative(path, cwd)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            fatal_errors.append(f"{rel}: could not read file ({type(exc).__name__}: {exc})")
            continue
        all_violations.extend(lint_workflow_text(text, rel))

    if fatal_errors:
        for err in fatal_errors:
            print(err)
        return 2

    if not all_violations:
        print(f"GITHUB WORKFLOWS CHECK PASSED: {len(files)} workflow file(s) checked.")
        return 0

    print(f"GITHUB WORKFLOWS CHECK FAILED: {len(all_violations)} violation(s)")
    for violation in all_violations:
        print(f"  {violation.format()}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
