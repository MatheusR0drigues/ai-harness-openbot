"""Dual-dialect PreToolUse guard for Terraform/OpenTofu commands and sensitive files (stdlib-only).

Supports both tool-call hook payload shapes natively:
- `{"toolCall": {"name": "...", "args": {...}}}` -> `{"decision": "deny", "reason": "..."}`
- `{"tool_name": "...", "tool_input": {...}}` ->
  `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", ...}}`

Allowed calls exit 0 with empty stdout. Any unreadable or unparseable payload fails closed.
"""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import shlex
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

Dialect = Literal["antigravity", "claude"]

SHELL_TOOLS = frozenset({"run_command", "send_command_input", "Bash", "PowerShell"})
SHELL_HINT = re.compile(r"bash|shell|pwsh|powershell|terminal|execute", re.IGNORECASE)
FILE_TOOLS = frozenset(
    {
        "read_file",
        "view_file",
        "view_file_outline",
        "view_code_item",
        "write_file",
        "write_to_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
        "Read",
        "Write",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
    }
)
FILE_HINT = re.compile(
    r"write|replace|append|delete|edit|patch|move|rename|relocate|read_file|view_file",
    re.IGNORECASE,
)

PATH_KEYS = (
    "TargetFile",
    "AbsolutePath",
    "AbsolutePaths",
    "DirectoryPath",
    "File",
    "Path",
    "Uri",
    "targetFile",
    "filePath",
    "file_path",
    "notebook_path",
    "path",
    "paths",
    "sourcePath",
    "destinationPath",
)
COMMAND_KEYS = ("CommandLine", "command", "cmd", "Input")

MUTATING_SUBCOMMANDS = frozenset({"apply", "destroy", "import", "taint", "untaint", "force-unlock"})
PS_SIMPLE_INTERP_RE = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
HERESTRING_PLACEHOLDER_RE = re.compile(r"__herestring_(\d+)__")
PS_VAR_NAME_RE = re.compile(r"^\$([A-Za-z_][A-Za-z0-9_]*)$")
PS_VAR_REF_RE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
METADATA_ONLY_CMDS = frozenset({"test-path"})
LISTING_EXCLUDE_CMDS = frozenset({"get-childitem", "gci", "dir", "ls"})
SAFE_HERESTRING_PROSE_CMDS = frozenset({"gh", "echo", "write-output", "write-host"})
METADATA_ONLY_GIT_SUBCOMMANDS = frozenset({"check-ignore", "ls-files", "status"})
GIT_VALUE_FLAGS = frozenset(
    {
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--exec-path",
        "--config-env",
    }
)
OUTPUT_SECRET_FLAGS = frozenset({"-json", "--json", "-raw", "--raw"})
OUTPUT_SECRET_PREFIXES = ("-json=", "--json=", "-raw=", "--raw=")
SHOW_JSON_FLAGS = frozenset({"-json", "--json"})
SHOW_JSON_PREFIXES = ("-json=", "--json=")
PLAN_OUT_FLAGS = frozenset({"-out", "--out"})
PLAN_OUT_PREFIXES = ("-out=", "--out=")
DELETE_CMDS = frozenset({"rm", "del", "erase", "remove-item"})

RUNNER_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "pwsh", "powershell", "cmd"})
RUNNER_INLINE_FLAGS = frozenset({"-c", "-command", "/c"})
WRAPPER_CMDS = frozenset({"env", "sudo", "command", "time", "nohup", "nice", "timeout", "exec"})
WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "--argv0"}),
    "sudo": frozenset({"-u", "--user", "-g", "--group", "-h", "--host", "-r", "--role"}),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "exec": frozenset({"-a"}),
}
SHELL_KEYWORDS = frozenset({"if", "elif", "then", "else", "do", "while", "until", "!"})
FILE_WRITE_CMDS = frozenset(
    {
        "tee",
        "tee-object",
        "out-file",
        "set-content",
        "add-content",
        "sc",
        "ac",
        "export-clixml",
        "dd",
    }
)
SHOW_JSON_FORBIDDEN_DOWNSTREAM_CMDS = frozenset(
    {
        "cat",
        "more",
        "less",
        "head",
        "tail",
        "tac",
        "nl",
        "base64",
        "base32",
        "xxd",
        "od",
        "hexdump",
        "strings",
        "curl",
        "wget",
        "nc",
        "ncat",
        "socat",
        "jq",
        "yq",
        "python",
        "python3",
        "py",
        "perl",
        "ruby",
        "node",
        "awk",
        "gawk",
        "sed",
        "tr",
        "cut",
        "sort",
        "uniq",
        "wc",
        "xargs",
        "cp",
        "mv",
        "type",
        "get-content",
        "gc",
        "write-output",
        "echo",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "findstr",
        "select-string",
        "sls",
        "out-string",
    }
)
SHOW_JSON_ALLOWED_SCRIPT_SUFFIXES = (".sh", ".ps1", ".py")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
TIMEOUT_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?[smhdSMHD]?$")

STATEMENT_SEPS = frozenset({";", "&&", "||", "&", "\n"})
REDIR_OPS = frozenset({">", ">>", ">|", "&>", "&>>", "<>"})
SAFE_REDIR_TARGETS = frozenset({"/dev/null", "nul", "&1", "&2"})
GLOB_CHARS = frozenset({"*", "?", "["})
STRICT_SENSITIVE_GLOB_SAMPLES = (
    "terraform.tfstate",
    "terraform.tfstate.backup",
    "prod.tfvars",
    "prod.tfvars.json",
)
PLAN_JSON_GLOB_SAMPLES = ("plan.json",)
PLAN_JSON_GLOB_HINTS = ("plan", "pla", "lan")
TERRAFORM_CONTEXT_SEGMENTS = frozenset({"terraform", "tofu", "infra", ".terraform"})
TERRAFORM_CONTEXT_GLOB_HINTS = ("inf", "ter", "tof")
CHDIR_CMDS = frozenset({"cd", "chdir", "pushd", "set-location", "sl"})
PUSHD_CMDS = frozenset({"pushd"})
POPD_CMDS = frozenset({"popd"})
_GIT_REF_PREFIX_RE = re.compile(r"^[A-Za-z0-9._/~^@{}+-]+$")
_UNPARSEABLE_PARTS_SPLIT_RE = re.compile(r"[\s;|&()]+")
_UNPARSEABLE_TF_CONTEXT_RE = re.compile(
    r"(?:^|[\s/\\'\"=;|&(])(?:\.terraform|terraform|tofu|infra)(?:$|[\s/\\'\"=;|&)])",
    re.IGNORECASE,
)
_UNPARSEABLE_CHDIR_RE = re.compile(
    r"(?:^|[\s;|&(])(?:cd|chdir|pushd|set-location|sl)(?:$|[\s;|&)])",
    re.IGNORECASE,
)
TFPLAN_GLOB_SAMPLES = ("tfplan", "plan.tfplan")
TF_GLOB_HINTS = ("tf", "plan", "state", "var")


@dataclass(frozen=True, slots=True)
class Decision:
    """Block decision returned when a Terraform/OpenTofu action is not allowed."""

    decision: Literal["deny"]
    reason: str

    def render(self, dialect: Dialect) -> str:
        """Render the deny decision in the detected hook payload dialect."""
        if dialect == "claude":
            return json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": self.decision,
                        "permissionDecisionReason": self.reason,
                    }
                }
            )
        return json.dumps({"decision": self.decision, "reason": self.reason})


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in cast(dict[str, object], value).values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in cast(list[object], value):
            yield from _strings(item)


def _paths(args: dict[str, object]) -> list[str]:
    found: list[str] = []
    for key in PATH_KEYS:
        found.extend(_strings(args.get(key)))
    return found


def _extract_command(args: dict[str, object]) -> str:
    parts: list[str] = []
    for key in COMMAND_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value)
    if parts:
        return " ".join(parts)
    return " ".join(_strings(args))


def _strip_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
        return token[1:-1]
    return token


def _cmd_name_variants(token: str) -> tuple[str, ...]:
    names: list[str] = []
    for candidate in _shell_path_variants(token):
        name = candidate.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _cmd_matches(token: str, names: frozenset[str]) -> bool:
    return any(variant in names for variant in _cmd_name_variants(token))


def _is_explicit_script_token(token: str) -> bool:
    for candidate in _shell_path_variants(token):
        normalized = candidate.replace("\\", "/").strip()
        if not normalized:
            continue
        low = normalized.lower()
        if low.endswith(SHOW_JSON_ALLOWED_SCRIPT_SUFFIXES):
            return True
        if normalized.startswith(("./", "../")):
            return True
    return False


def _strip_embedded_quotes(token: str) -> str:
    return token.replace("'", "").replace('"', "")


def _shell_path_variants(raw_path: str) -> list[str]:
    cleaned = _strip_embedded_quotes(raw_path).strip()
    if not cleaned:
        return []
    variants = [cleaned]
    if "\\" in cleaned:
        # Also evaluate POSIX backslash escapes (e.g. `tf\plan` -> `tfplan`).
        posix_unescaped = re.sub(r"\\(.)", r"\1", cleaned)
        if posix_unescaped != cleaned:
            variants.append(posix_unescaped)
    return variants


def _basename_matches_glob(
    name: str, samples: Sequence[str], hints: Sequence[str] = TF_GLOB_HINTS
) -> bool:
    if not any(ch in name for ch in GLOB_CHARS):
        return False
    if not any(hint in name for hint in hints):
        return False
    return any(fnmatch.fnmatchcase(sample, name) for sample in samples)


def _is_strictly_sensitive_tf_path(raw_path: str) -> bool:
    for candidate in _shell_path_variants(raw_path):
        normalized = candidate.replace("\\", "/").strip()
        if not normalized:
            continue
        name = normalized.rsplit("/", 1)[-1].lower()
        if name.endswith(".tfvars.example"):
            continue
        if name.endswith((".tfstate", ".tfvars", ".tfvars.json")):
            return True
        if ".tfstate." in name:
            return True
        if _basename_matches_glob(name, STRICT_SENSITIVE_GLOB_SAMPLES):
            return True
    return False


def _is_plan_json_path(raw_path: str, *, allow_broad_glob: bool = False) -> bool:
    for candidate in _shell_path_variants(raw_path):
        normalized = candidate.replace("\\", "/").strip().rstrip("/")
        if not normalized:
            continue
        name = normalized.rsplit("/", 1)[-1].lower().rstrip(".")
        if not name:
            continue
        if name == "plan.json":
            return True
        if _basename_matches_glob(name, PLAN_JSON_GLOB_SAMPLES, PLAN_JSON_GLOB_HINTS):
            return True
        if (
            allow_broad_glob
            and name not in ("*", "**", "*.*", "?")
            and any(ch in name for ch in GLOB_CHARS)
            and "." in name
            and fnmatch.fnmatchcase("plan.json", name)
        ):
            return True
    return False


def _segment_matches_tf_context(segment: str) -> bool:
    low = segment.lower()
    if low in TERRAFORM_CONTEXT_SEGMENTS:
        return True
    return _basename_matches_glob(
        low, tuple(TERRAFORM_CONTEXT_SEGMENTS), TERRAFORM_CONTEXT_GLOB_HINTS
    )


def _strip_git_ref_prefix(normalized: str) -> tuple[str, bool]:
    if ":" not in normalized:
        return normalized, False
    # Preserve Windows drive letters like `C:/...` or bare `C:`.
    if (
        len(normalized) >= 2
        and normalized[0].isalpha()
        and normalized[1] == ":"
        and (len(normalized) == 2 or normalized[2] == "/")
    ):
        return normalized, False
    prefix, rest = normalized.split(":", 1)
    if not rest:
        return normalized, False
    # Git index stage syntax `:0:path` .. `:3:path`.
    if prefix == "" and len(rest) >= 2 and rest[0].isdigit() and rest[1] == ":":
        return rest[2:], True
    # Single ASCII letter prefix is treated as a Windows drive-relative path (`C:path`).
    if len(prefix) == 1 and prefix.isalpha():
        return normalized, False
    if (not prefix or _GIT_REF_PREFIX_RE.match(prefix)) and not any(
        ch in prefix for ch in GLOB_CHARS
    ):
        return rest, True
    return normalized, False


def _has_terraform_dir_markers(directory: Path) -> bool:
    try:
        if not directory.exists() or not directory.is_dir():
            return False
        for entry in directory.iterdir():
            low_name = entry.name.lower()
            if low_name == ".terraform" or low_name.endswith((".tf", ".tofu")):
                return True
    except OSError:
        return True
    return False


def _is_terraform_context_path(raw_path: str, cwd: Path | None = None) -> bool:
    base_cwd = Path.cwd() if cwd is None else cwd
    base_cwd_posix = str(base_cwd).replace("\\", "/")
    for candidate in _shell_path_variants(raw_path):
        normalized = candidate.replace("\\", "/").strip().rstrip("/")
        if not normalized:
            continue
        normalized, had_git_ref = _strip_git_ref_prefix(normalized)
        normalized = normalized.rstrip("/")
        if not normalized:
            continue
        logical = posixpath.normpath(normalized)
        dir_part = posixpath.dirname(logical)
        if dir_part:
            segments = [seg for seg in dir_part.split("/") if seg and seg != "."]
            if any(_segment_matches_tf_context(seg) for seg in segments):
                return True

        # Non-relative git object specs (`HEAD:specs/feature/plan.json`) are repo-root relative.
        if had_git_ref and not normalized.startswith(("./", "../")):
            continue

        is_abs = (
            normalized.startswith("/")
            or (len(normalized) >= 3 and normalized[0].isalpha() and normalized[1:3] == ":/")
            or os.path.isabs(normalized)
        )
        effective_posix = (
            logical if is_abs else posixpath.normpath(f"{base_cwd_posix.rstrip('/')}/{logical}")
        )
        effective_dir = posixpath.dirname(effective_posix)
        if effective_dir:
            eff_segments = [seg for seg in effective_dir.split("/") if seg and seg != "."]
            if any(_segment_matches_tf_context(seg) for seg in eff_segments):
                return True

        fs_path = Path(effective_posix)
        parent_dir = fs_path.parent
        parent_has_glob = any(ch in str(parent_dir) for ch in GLOB_CHARS)
        name_has_glob = any(ch in fs_path.name for ch in GLOB_CHARS)

        if not parent_has_glob and _has_terraform_dir_markers(parent_dir):
            return True

        try:
            path_exists = False if name_has_glob or parent_has_glob else os.path.lexists(fs_path)
            parent_exists = False if parent_has_glob else os.path.lexists(parent_dir)
        except OSError:
            return True

        if path_exists or parent_exists:
            probe = parent_dir if (name_has_glob or not path_exists) else fs_path
            try:
                resolved_str = os.path.realpath(probe)
            except OSError:
                return True
            resolved_path = Path(resolved_str)
            resolved_parent = (
                resolved_path if (name_has_glob or not path_exists) else resolved_path.parent
            )
            if _has_terraform_dir_markers(resolved_parent):
                return True
            if any(_segment_matches_tf_context(part) for part in resolved_parent.parts):
                return True
    return False


def _is_contextual_plan_json_path(raw_path: str, cwd: Path | None = None) -> bool:
    if not _is_terraform_context_path(raw_path, cwd=cwd):
        return False
    return _is_plan_json_path(raw_path, allow_broad_glob=True)


def _is_literal_tfplan_path(raw_path: str) -> bool:
    cleaned = _strip_embedded_quotes(raw_path).strip()
    if not cleaned or any(ch in cleaned for ch in GLOB_CHARS):
        return False
    normalized = cleaned.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1].lower()
    return name == "tfplan" or name.endswith(".tfplan")


def _is_tfplan_path(raw_path: str) -> bool:
    for candidate in _shell_path_variants(raw_path):
        normalized = candidate.replace("\\", "/").strip()
        if not normalized:
            continue
        name = normalized.rsplit("/", 1)[-1].lower()
        if name == "tfplan" or name.endswith(".tfplan"):
            return True
        if _basename_matches_glob(name, TFPLAN_GLOB_SAMPLES):
            return True
    return False


def _is_sensitive_tf_path(raw_path: str) -> bool:
    return _is_strictly_sensitive_tf_path(raw_path) or _is_tfplan_path(raw_path)


def _is_shell_operator(token: str) -> bool:
    return token in STATEMENT_SEPS or token == "|" or token in REDIR_OPS or token in ("<", "<<")


def _tokenize_shell(command: str) -> list[str] | None:
    lexer = shlex.shlex(command, posix=False, punctuation_chars=";|&><\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        raw_tokens = list(lexer)
    except ValueError:
        return None
    # shlex(posix=False) splits adjacent quoted pieces (e.g. `'tf'plan`); rejoin them.
    merged: list[str] = []
    pos = 0
    for tok in raw_tokens:
        found = command.find(tok, pos)
        adjacent = found == pos and found > 0
        if (
            adjacent
            and merged
            and not _is_shell_operator(merged[-1])
            and not _is_shell_operator(tok)
        ):
            merged[-1] += tok
        else:
            merged.append(tok)
        if found != -1:
            pos = found + len(tok)
    return merged


def _split_pipelines(tokens: Sequence[str]) -> list[list[list[str]]]:
    pipelines: list[list[list[str]]] = []
    current_pipeline: list[list[str]] = []
    current_stage: list[str] = []

    for tok in tokens:
        if tok in STATEMENT_SEPS:
            if current_stage:
                current_pipeline.append(current_stage)
                current_stage = []
            if current_pipeline:
                pipelines.append(current_pipeline)
                current_pipeline = []
        elif tok == "|":
            if current_stage:
                current_pipeline.append(current_stage)
                current_stage = []
        else:
            current_stage.append(tok)

    if current_stage:
        current_pipeline.append(current_stage)
    if current_pipeline:
        pipelines.append(current_pipeline)
    return pipelines


def _skip_wrappers(stage: Sequence[str]) -> list[str]:
    idx = 0
    n = len(stage)
    while idx < n:
        tok = stage[idx]
        unquoted = _strip_quotes(tok)
        low = unquoted.lower()
        if low in SHELL_KEYWORDS or ENV_ASSIGN_RE.match(unquoted):
            idx += 1
            continue
        cmd_variants = _cmd_name_variants(tok)
        matched_wrapper = next((v for v in cmd_variants if v in WRAPPER_CMDS), None)
        if matched_wrapper is not None:
            idx += 1
            value_flags = WRAPPER_VALUE_FLAGS.get(matched_wrapper, frozenset())
            while idx < n and _strip_quotes(stage[idx]).startswith("-"):
                raw_flag = _strip_quotes(stage[idx])
                idx += 1
                if raw_flag in value_flags and idx < n:
                    idx += 1
            if (
                matched_wrapper == "timeout"
                and idx < n
                and TIMEOUT_DURATION_RE.match(_strip_quotes(stage[idx]))
            ):
                idx += 1
            continue
        break
    return list(stage[idx:])


def _stage_has_file_redirection(stage: Sequence[str]) -> bool:
    for idx, tok in enumerate(stage):
        if tok not in REDIR_OPS:
            continue
        prev = stage[idx - 1] if idx > 0 else ""
        target = _strip_quotes(stage[idx + 1]).lower() if idx + 1 < len(stage) else ""
        if prev == "2" and target in SAFE_REDIR_TARGETS:
            continue
        if target in SAFE_REDIR_TARGETS:
            continue
        return True
    return False


def _is_runner_inline_flag(token: str) -> bool:
    raw = _strip_quotes(token)
    if raw.lower() in RUNNER_INLINE_FLAGS:
        return True
    return (
        len(raw) >= 2
        and raw[0] == "-"
        and not raw.startswith("--")
        and raw[1:].isalpha()
        and "c" in raw[1:]
    )


def _find_matching_delim(command: str, start: int, open_ch: str, close_ch: str) -> int:
    i = start
    n = len(command)
    depth = 1
    in_single = False
    in_double = False
    escaped = False
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
        elif ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _find_closing_backtick(command: str, start: int) -> int:
    i = start
    n = len(command)
    escaped = False
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
        elif ch == "`":
            return i
        i += 1
    return n


def _is_simple_ps_interpolation(expr: str) -> bool:
    return bool(PS_SIMPLE_INTERP_RE.match(expr.strip()))


def _extract_ps_herestring_subexprs(body: str) -> list[str]:
    subexprs: list[str] = []
    j = 0
    n = len(body)
    while j < n:
        if body[j] == "`":
            j += 2
            continue
        if body[j] == "$" and j + 1 < n and body[j + 1] == "(":
            end = _find_matching_delim(body, j + 2, "(", ")")
            inner = body[j + 2 : end]
            if not _is_simple_ps_interpolation(inner):
                subexprs.append(inner)
            j = end + 1
            continue
        j += 1
    return subexprs


def _preprocess_ps_herestrings(command: str) -> tuple[str, list[str], list[str]]:
    out: list[str] = []
    extracted: list[str] = []
    bodies: list[str] = []
    i = 0
    n = len(command)
    in_single = False
    in_double = False
    escaped = False
    while i < n:
        ch = command[i]
        if escaped:
            out.append(ch)
            escaped = False
            i += 1
            continue
        if in_single:
            out.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            out.append(ch)
            i += 1
            continue
        if ch == "#" and (i == 0 or command[i - 1] in " \t\r\n;|&({"):
            nl = command.find("\n", i)
            if nl == -1:
                out.append(command[i:])
                break
            out.append(command[i : nl + 1])
            i = nl + 1
            continue
        if ch == "\\":
            escaped = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            out.append(ch)
            i += 1
            continue
        if ch == "@" and i + 1 < n and command[i + 1] in ("'", '"'):
            quote_ch = command[i + 1]
            if command[i + 2 : i + 4] == "\r\n":
                body_start = i + 4
            elif command[i + 2 : i + 3] == "\n":
                body_start = i + 3
            else:
                out.append(ch)
                i += 1
                continue
            closing = quote_ch + "@"
            search_pos = body_start
            end_idx = -1
            while search_pos <= n - 2:
                found = command.find(closing, search_pos)
                if found == -1:
                    break
                if found == body_start or command[found - 1] == "\n":
                    end_idx = found
                    break
                search_pos = found + 1
            if end_idx == -1:
                out.append(ch)
                i += 1
                continue
            body = command[body_start:end_idx]
            if quote_ch == '"':
                extracted.extend(_extract_ps_herestring_subexprs(body))
            hs_idx = len(bodies)
            bodies.append(body)
            out.append(f'"__herestring_{hs_idx}__"')
            i = end_idx + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out), extracted, bodies


def _extract_subshells(command: str) -> list[str]:
    subshells: list[str] = []
    i = 0
    n = len(command)
    in_single = False
    in_double = False
    escaped = False
    while i < n:
        ch = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
        if escaped:
            escaped = False
            i += 1
            continue
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
            i += 1
            continue
        if ch == "$" and nxt == "(":
            end = _find_matching_delim(command, i + 2, "(", ")")
            inner = command[i + 2 : end]
            if not _is_simple_ps_interpolation(inner):
                subshells.append(inner)
            i = end + 1
            continue
        if ch == "`":
            end = _find_closing_backtick(command, i + 1)
            subshells.append(command[i + 1 : end])
            i = end + 1
            continue
        if in_double:
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "(":
            end = _find_matching_delim(command, i + 1, "(", ")")
            subshells.append(command[i + 1 : end])
            i = end + 1
            continue
        elif ch == "{" and not (i > 0 and command[i - 1] == "$"):
            end = _find_matching_delim(command, i + 1, "{", "}")
            subshells.append(command[i + 1 : end])
            i = end + 1
            continue
        i += 1
    return subshells


def _token_matches_path(token: str, predicate: Callable[[str], bool]) -> bool:
    unquoted = _strip_quotes(token).strip()
    if not unquoted:
        return False
    if predicate(unquoted):
        return True
    if "=" in unquoted:
        _, rhs = unquoted.split("=", 1)
        if predicate(_strip_quotes(rhs)):
            return True
    return False


def _token_has_strictly_sensitive_tf_path(token: str) -> bool:
    return _token_matches_path(token, _is_strictly_sensitive_tf_path)


def _token_has_tfplan_path(token: str) -> bool:
    return _token_matches_path(token, _is_tfplan_path)


def _token_has_sensitive_tf_path(token: str) -> bool:
    return _token_matches_path(token, _is_sensitive_tf_path)


def _token_has_contextual_plan_json(token: str) -> bool:
    return _token_matches_path(token, _is_contextual_plan_json_path)


def _stage_is_disallowed_show_json_downstream(stage: Sequence[str]) -> bool:
    if _stage_has_file_redirection(stage):
        return True
    if any(_strip_quotes(tok).startswith(("(", "{")) for tok in stage):
        return True
    stripped = _skip_wrappers(stage)
    if not stripped:
        return True
    cmd_tok = stripped[0]
    if cmd_tok.startswith(("(", "{")):
        return True
    if (
        _cmd_matches(cmd_tok, FILE_WRITE_CMDS)
        or _cmd_matches(cmd_tok, RUNNER_SHELLS)
        or _cmd_matches(cmd_tok, SHOW_JSON_FORBIDDEN_DOWNSTREAM_CMDS)
    ):
        return True
    return not _is_explicit_script_token(cmd_tok)


def _stage_allows_tfplan_tokens(stage: Sequence[str]) -> bool:
    if _stage_has_file_redirection(stage):
        return False
    stripped = _skip_wrappers(stage)
    if not stripped:
        return False
    wrapper_prefix = stage[: len(stage) - len(stripped)]
    if any(_token_has_tfplan_path(tok) for tok in wrapper_prefix):
        return False
    cmd_tok = stripped[0]
    if _cmd_matches(cmd_tok, DELETE_CMDS):
        return True
    if not _cmd_matches(cmd_tok, frozenset({"terraform", "tofu"})):
        return False

    sub, rest = _tf_subcommand_and_args(stripped[1:])
    if sub not in ("plan", "show"):
        return False

    prefix_len = len(stripped) - len(rest)
    if any(_token_has_tfplan_path(tok) for tok in stripped[:prefix_len]):
        return False

    if sub == "plan":
        for idx, tok in enumerate(rest):
            if not _token_has_tfplan_path(tok):
                continue
            low = _strip_quotes(tok).lower()
            if low.startswith(PLAN_OUT_PREFIXES):
                continue
            prev = _strip_quotes(rest[idx - 1]).lower() if idx > 0 else ""
            if prev in PLAN_OUT_FLAGS:
                continue
            return False
        return True

    # sub == "show": allow positional plan tokens; show -json rules run in _check_tf_stage.
    for tok in rest:
        if not _token_has_tfplan_path(tok):
            continue
        if _strip_quotes(tok).startswith("-"):
            return False
    return True


def _git_subcommand(args: Sequence[str]) -> str:
    idx = 0
    n = len(args)
    while idx < n:
        tok = _strip_quotes(args[idx])
        low = tok.lower()
        if low in GIT_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return low
    return ""


def _stage_is_metadata_only_check(stage: Sequence[str]) -> bool:
    if _stage_has_file_redirection(stage):
        return False
    stripped = _skip_wrappers(stage)
    if not stripped:
        return False
    cmd_tok = stripped[0]
    if _cmd_matches(cmd_tok, METADATA_ONLY_CMDS):
        return True
    if _cmd_matches(cmd_tok, frozenset({"git"})):
        return _git_subcommand(stripped[1:]) in METADATA_ONLY_GIT_SUBCOMMANDS
    return False


def _tf_subcommand_and_args(tokens: Sequence[str]) -> tuple[str, list[str]]:
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = _strip_quotes(tokens[idx])
        if tok == "-chdir":
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok.lower(), list(tokens[idx + 1 :])
    return "", []


def _check_tf_stage(
    stage: Sequence[str], downstream: Sequence[Sequence[str]], depth: int
) -> Decision | None:
    stripped = _skip_wrappers(stage)
    if not stripped:
        return None
    cmd_tok = stripped[0]
    if _cmd_matches(cmd_tok, RUNNER_SHELLS):
        for idx, tok in enumerate(stripped[1:-1], start=1):
            if _is_runner_inline_flag(tok):
                nested = _strip_quotes(stripped[idx + 1])
                decision = _check_command(nested, depth + 1)
                if decision is not None:
                    return decision
        return None
    exe = next((v for v in _cmd_name_variants(cmd_tok) if v in ("terraform", "tofu")), None)
    if exe is None:
        return None

    sub, rest = _tf_subcommand_and_args(stripped[1:])
    if sub in MUTATING_SUBCOMMANDS:
        return Decision(
            "deny",
            f"BLOCKED: `{exe} {sub}` mutates infrastructure or state and must be run manually.",
        )
    if sub == "state":
        state_sub = _strip_quotes(
            next((t for t in rest if not _strip_quotes(t).startswith("-")), "")
        ).lower()
        if state_sub != "list":
            return Decision(
                "deny",
                f"BLOCKED: `{exe} state` mutates infrastructure or state and must be run manually.",
            )
    if sub == "output":
        for tok in rest:
            low = _strip_quotes(tok).lower()
            if low in OUTPUT_SECRET_FLAGS or low.startswith(OUTPUT_SECRET_PREFIXES):
                return Decision(
                    "deny",
                    f"BLOCKED: `{exe} output` with -json/-raw may expose sensitive values.",
                )
    if sub == "plan":
        for idx, tok in enumerate(rest):
            unquoted = _strip_quotes(tok)
            low = unquoted.lower()
            if low.startswith(PLAN_OUT_PREFIXES):
                target = _strip_quotes(unquoted.split("=", 1)[1])
                if not _is_literal_tfplan_path(target):
                    return Decision(
                        "deny",
                        f"BLOCKED: `{exe} plan -out` target must use a `*.tfplan` "
                        "or `tfplan` filename.",
                    )
            elif low in PLAN_OUT_FLAGS:
                target = _strip_quotes(rest[idx + 1]) if idx + 1 < len(rest) else ""
                if not _is_literal_tfplan_path(target):
                    return Decision(
                        "deny",
                        f"BLOCKED: `{exe} plan -out` target must use a `*.tfplan` "
                        "or `tfplan` filename.",
                    )
    if sub == "show":
        has_json = any(
            _strip_quotes(tok).lower() in SHOW_JSON_FLAGS
            or _strip_quotes(tok).lower().startswith(SHOW_JSON_PREFIXES)
            for tok in rest
        )
        if has_json:
            if not downstream:
                return Decision(
                    "deny",
                    f"BLOCKED: `{exe} show -json` without a sanitizing pipe "
                    "may expose sensitive values.",
                )
            if _stage_has_file_redirection(stage) or any(
                _stage_is_disallowed_show_json_downstream(s) for s in downstream
            ):
                return Decision(
                    "deny",
                    f"BLOCKED: `{exe} show -json` must pipe only to a sanitizing script "
                    "without file persistence or raw passthrough.",
                )
    return None


def _stage_allows_raw_herestring_prose(
    stage: Sequence[str], downstream: Sequence[Sequence[str]]
) -> bool:
    if downstream or _stage_has_file_redirection(stage):
        return False
    stripped = _skip_wrappers(stage)
    if not stripped:
        return False
    cmd_tok = stripped[0]
    if _cmd_matches(cmd_tok, SAFE_HERESTRING_PROSE_CMDS):
        return True
    if _cmd_matches(cmd_tok, frozenset({"git"})):
        return _git_subcommand(stripped[1:]) == "commit"
    return False


def _stage_herestring_refs(tokens: Sequence[str], var_map: dict[str, set[int]]) -> set[int]:
    refs: set[int] = set()
    for tok in tokens:
        for match in HERESTRING_PLACEHOLDER_RE.finditer(tok):
            refs.add(int(match.group(1)))
        for match in PS_VAR_REF_RE.finditer(tok):
            refs.update(var_map.get(match.group(1).lower(), ()))
    return refs


def _try_ps_var_assignment(
    stage: Sequence[str], downstream: Sequence[Sequence[str]], var_map: dict[str, set[int]]
) -> bool:
    if downstream or _stage_has_file_redirection(stage):
        return False
    lhs_match = PS_VAR_NAME_RE.match(_strip_quotes(stage[0])) if stage else None
    if lhs_match is not None and len(stage) == 3 and stage[1] == "=":
        rhs = (stage[2],)
        var_name = lhs_match.group(1).lower()
        refs = _stage_herestring_refs(rhs, var_map)
        var_map[var_name] = refs
        return True
    if len(stage) == 1 and "=" in stage[0]:
        lhs_raw, _, rhs_raw = stage[0].partition("=")
        lhs_match = PS_VAR_NAME_RE.match(_strip_quotes(lhs_raw))
        if lhs_match is not None:
            var_map[lhs_match.group(1).lower()] = _stage_herestring_refs((rhs_raw,), var_map)
            return True
    return False


def _is_dynamic_path(raw: str) -> bool:
    return raw == "-" or "$" in raw or "%" in raw or "`" in raw


def _extract_chdir_target(args: Sequence[str]) -> str | None:
    idx = 0
    n = len(args)
    while idx < n:
        raw = args[idx]
        if raw in REDIR_OPS or raw in ("<", "<<"):
            idx += 2
            continue
        tok = _strip_quotes(raw).strip()
        if not tok:
            idx += 1
            continue
        low = tok.lower()
        if low in ("-path", "-literalpath"):
            if idx + 1 < n:
                return _strip_quotes(args[idx + 1]).strip()
            return None
        if low.startswith(("-path=", "-literalpath=", "-path:", "-literalpath:")):
            return _strip_quotes(re.split(r"[=:]", tok, maxsplit=1)[1]).strip()
        if low == "/d":
            idx += 1
            continue
        if tok == "--":
            if idx + 1 < n:
                return _strip_quotes(args[idx + 1]).strip()
            return None
        if tok != "-" and tok.startswith("-"):
            idx += 1
            continue
        return tok
    return None


def _apply_chdir(
    current_cwd: Path | None, current_cwd_tf: bool, target: str
) -> tuple[Path | None, bool]:
    cleaned = _strip_quotes(target).strip()
    if not cleaned:
        return current_cwd, current_cwd_tf
    if _is_dynamic_path(cleaned):
        return current_cwd, True
    norm = cleaned.replace("\\", "/")
    is_abs = (
        norm.startswith("/")
        or (len(norm) >= 3 and norm[0].isalpha() and norm[1:3] == ":/")
        or os.path.isabs(norm)
    )
    base_cwd = Path.cwd() if current_cwd is None else current_cwd
    base_posix = str(base_cwd).replace("\\", "/").rstrip("/")
    combined = norm if is_abs else f"{base_posix}/{norm}"
    new_cwd = Path(posixpath.normpath(combined))
    # Keep fail-closed flag when moving relatively from an unknown dynamic cwd.
    if current_cwd_tf and not is_abs:
        return new_cwd, True
    return new_cwd, False


def _extract_env_chdir(
    wrapper_prefix: Sequence[str], base_cwd: Path | None, base_cwd_tf: bool
) -> tuple[Path | None, bool]:
    cwd = base_cwd
    cwd_tf = base_cwd_tf
    idx = 0
    n = len(wrapper_prefix)
    while idx < n:
        if _cmd_matches(wrapper_prefix[idx], frozenset({"env"})):
            idx += 1
            while idx < n:
                raw = _strip_quotes(wrapper_prefix[idx])
                if not raw.startswith("-"):
                    break
                if raw in ("-C", "--chdir") and idx + 1 < n:
                    cwd, cwd_tf = _apply_chdir(cwd, cwd_tf, wrapper_prefix[idx + 1])
                    idx += 2
                    continue
                if raw.startswith(("--chdir=", "-C=")):
                    cwd, cwd_tf = _apply_chdir(cwd, cwd_tf, raw.split("=", 1)[1])
                    idx += 1
                    continue
                if raw.startswith("-C") and len(raw) > 2 and not raw.startswith("-C="):
                    cwd, cwd_tf = _apply_chdir(cwd, cwd_tf, raw[2:])
                    idx += 1
                    continue
                if raw in WRAPPER_VALUE_FLAGS["env"] and idx + 1 < n:
                    idx += 2
                    continue
                idx += 1
            continue
        idx += 1
    return cwd, cwd_tf


def _check_command_with_tf(command: str, depth: int = 0) -> tuple[Decision | None, bool]:
    if depth > 6:
        return Decision("deny", "BLOCKED: nested shell command depth exceeded."), True
    command, herestring_subexprs, herestring_bodies = _preprocess_ps_herestrings(command)
    subshell_has_tf = False
    for nested in [*herestring_subexprs, *_extract_subshells(command)]:
        decision, nested_tf = _check_command_with_tf(nested, depth + 1)
        if decision is not None:
            return decision, True
        subshell_has_tf = subshell_has_tf or nested_tf
    tokens = _tokenize_shell(command)
    if tokens is None:
        for body in herestring_bodies:
            decision, body_tf = _check_command_with_tf(body, depth + 1)
            if decision is not None:
                return decision, True
            subshell_has_tf = subshell_has_tf or body_tf
        low = command.lower()
        parts = [
            cleaned
            for part in _UNPARSEABLE_PARTS_SPLIT_RE.split(command)
            if (cleaned := part.strip("'\""))
        ]
        has_plan_token = any(_is_plan_json_path(part, allow_broad_glob=True) for part in parts)
        has_tf_context_or_cd = bool(
            _UNPARSEABLE_TF_CONTEXT_RE.search(low) or _UNPARSEABLE_CHDIR_RE.search(low)
        )
        if (
            "terraform" in low
            or "tofu" in low
            or (has_plan_token and has_tf_context_or_cd)
            or any(
                _token_has_sensitive_tf_path(part) or _token_has_contextual_plan_json(part)
                for part in parts
            )
        ):
            return (
                Decision("deny", "BLOCKED: unreadable shell command mentioning terraform/tofu."),
                True,
            )
        return None, subshell_has_tf
    pipelines = _split_pipelines(tokens)
    in_tf_cmd = subshell_has_tf or any(
        bool(stripped := _skip_wrappers(stage))
        and _cmd_matches(stripped[0], frozenset({"terraform", "tofu"}))
        for pipeline in pipelines
        for stage in pipeline
    )
    var_to_herestrings: dict[str, set[int]] = {}
    effective_cwd: Path | None = None
    effective_cwd_tf = False
    dir_stack: list[tuple[Path | None, bool]] = []
    for pipeline in pipelines:
        for idx, stage in enumerate(pipeline):
            downstream = pipeline[idx + 1 :]
            if _try_ps_var_assignment(stage, downstream, var_to_herestrings):
                continue
            used_hs = _stage_herestring_refs(stage, var_to_herestrings)
            if used_hs and not _stage_allows_raw_herestring_prose(stage, downstream):
                for hs_idx in sorted(used_hs):
                    if 0 <= hs_idx < len(herestring_bodies):
                        decision, body_tf = _check_command_with_tf(
                            herestring_bodies[hs_idx], depth + 1
                        )
                        if decision is not None:
                            return decision, True
                        in_tf_cmd = in_tf_cmd or body_tf
            decision = _check_tf_stage(stage, downstream, depth)
            if decision is not None:
                return decision, True
            if _stage_is_metadata_only_check(stage):
                continue
            stripped_stage = _skip_wrappers(stage)
            wrapper_prefix = stage[: len(stage) - len(stripped_stage)]
            stage_cwd, stage_cwd_tf = _extract_env_chdir(
                wrapper_prefix, effective_cwd, effective_cwd_tf
            )
            allows_exclude = bool(stripped_stage) and _cmd_matches(
                stripped_stage[0], LISTING_EXCLUDE_CMDS
            )
            check_tokens = [
                tok
                for tok_idx, tok in enumerate(stage)
                if tok_idx == 0
                or not (allows_exclude and _strip_quotes(stage[tok_idx - 1]).lower() == "-exclude")
            ]

            def _matches_broad_plan(raw_path: str) -> bool:
                return _is_plan_json_path(raw_path, allow_broad_glob=True)

            def _matches_stage_ctx_plan(raw_path: str, cwd: Path | None = stage_cwd) -> bool:
                return _is_contextual_plan_json_path(raw_path, cwd)

            has_blocked_plan_json = any(
                ((in_tf_cmd or stage_cwd_tf) and _token_matches_path(tok, _matches_broad_plan))
                or _token_matches_path(tok, _matches_stage_ctx_plan)
                for tok in check_tokens
            )
            if (
                any(_token_has_strictly_sensitive_tf_path(tok) for tok in check_tokens)
                or has_blocked_plan_json
            ):
                return (
                    Decision(
                        "deny",
                        "BLOCKED: reading or writing Terraform state, tfvars, or plan.json files "
                        "is prohibited for agents.",
                    ),
                    in_tf_cmd,
                )
            if any(
                _token_has_tfplan_path(tok) for tok in check_tokens
            ) and not _stage_allows_tfplan_tokens(stage):
                return (
                    Decision(
                        "deny",
                        "BLOCKED: Terraform plan files may only be created with `plan -out`, "
                        "inspected via `show`, or removed.",
                    ),
                    in_tf_cmd,
                )
            if stripped_stage and not downstream:
                if _cmd_matches(stripped_stage[0], CHDIR_CMDS):
                    target = _extract_chdir_target(stripped_stage[1:])
                    if target is not None:
                        if _cmd_matches(stripped_stage[0], PUSHD_CMDS):
                            dir_stack.append((effective_cwd, effective_cwd_tf))
                        effective_cwd, effective_cwd_tf = _apply_chdir(
                            stage_cwd, stage_cwd_tf, target
                        )
                elif _cmd_matches(stripped_stage[0], POPD_CMDS):
                    if dir_stack:
                        effective_cwd, effective_cwd_tf = dir_stack.pop()
                    else:
                        effective_cwd_tf = True
    return None, in_tf_cmd


def _check_command(command: str, depth: int = 0) -> Decision | None:
    return _check_command_with_tf(command, depth)[0]


def decide(tool: str, args: dict[str, object]) -> Decision | None:
    """Return None when the call may proceed, or a Decision('deny', reason) to block it."""
    if tool in SHELL_TOOLS or SHELL_HINT.search(tool):
        return _check_command(_extract_command(args))
    if tool in FILE_TOOLS or ("url" not in tool.lower() and FILE_HINT.search(tool)):
        for path in _paths(args):
            if _is_sensitive_tf_path(path) or _is_contextual_plan_json_path(path):
                return Decision(
                    "deny",
                    "BLOCKED: reading or writing Terraform state, tfvars, or plan files "
                    "is prohibited for agents.",
                )
    return None


def evaluate(raw: str) -> tuple[Dialect, Decision | None]:
    """Parse the hook payload, detect its dialect, and fail closed on unreadable input."""
    try:
        loaded: object = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        return "antigravity", Decision("deny", "BLOCKED: terraform guard could not parse JSON.")
    if not isinstance(loaded, dict):
        return "antigravity", Decision("deny", "BLOCKED: unexpected hook payload root type.")
    data = cast(dict[str, object], loaded)

    if "tool_name" in data:
        name = data.get("tool_name")
        if not isinstance(name, str) or not name:
            return "claude", Decision("deny", "BLOCKED: hook payload without valid tool_name.")
        raw_args = data.get("tool_input", {})
        if not isinstance(raw_args, dict):
            return "claude", Decision("deny", f"BLOCKED: unreadable tool_input for {name}.")
        return "claude", decide(name, cast(dict[str, object], raw_args))

    if "toolCall" in data:
        raw_call = data.get("toolCall")
        if not isinstance(raw_call, dict):
            return "antigravity", Decision("deny", "BLOCKED: hook payload with invalid toolCall.")
        call = cast(dict[str, object], raw_call)
        name = call.get("name")
        if not isinstance(name, str) or not name:
            return "antigravity", Decision(
                "deny", "BLOCKED: hook payload without valid toolCall.name."
            )
        raw_args = call.get("args", {})
        if not isinstance(raw_args, dict):
            return "antigravity", Decision("deny", f"BLOCKED: unreadable args for {name}.")
        return "antigravity", decide(name, cast(dict[str, object], raw_args))

    fallback_dialect: Dialect = "claude" if "tool_input" in data else "antigravity"
    return fallback_dialect, Decision(
        "deny", "BLOCKED: hook payload missing toolCall or tool_name."
    )


def _read_stdin() -> str:
    stream = sys.stdin
    if stream is None:
        return ""
    return stream.buffer.read().decode("utf-8-sig", errors="replace")


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: str | None = None,
) -> int:
    """Hook entry point; always exits 0 and prints JSON only when denying."""
    del argv
    dialect: Dialect = "antigravity"
    try:
        raw = _read_stdin() if stdin is None else stdin
        dialect, decision = evaluate(raw)
    except Exception as exc:
        decision = Decision("deny", f"BLOCKED: terraform guard failed ({type(exc).__name__}).")
    if decision is not None:
        print(decision.render(dialect))
    return 0


if __name__ == "__main__":
    sys.exit(main())
