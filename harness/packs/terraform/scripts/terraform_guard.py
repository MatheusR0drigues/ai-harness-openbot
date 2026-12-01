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
import re
import shlex
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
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

MUTATING_SUBCOMMANDS = frozenset(
    {"apply", "destroy", "import", "state", "taint", "untaint", "force-unlock"}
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
    "plan.json",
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


def _basename_matches_glob(name: str, samples: Sequence[str]) -> bool:
    if not any(ch in name for ch in GLOB_CHARS):
        return False
    if not any(hint in name for hint in TF_GLOB_HINTS):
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
        if name == "plan.json":
            return True
        if name.endswith((".tfstate", ".tfvars", ".tfvars.json")):
            return True
        if ".tfstate." in name:
            return True
        if _basename_matches_glob(name, STRICT_SENSITIVE_GLOB_SAMPLES):
            return True
    return False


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
                flag = _strip_quotes(stage[idx]).lower()
                idx += 1
                if flag in value_flags and idx < n:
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
            subshells.append(command[i + 2 : end])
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


def _check_command(command: str, depth: int = 0) -> Decision | None:
    if depth > 3:
        return Decision("deny", "BLOCKED: nested shell command depth exceeded.")
    for nested in _extract_subshells(command):
        decision = _check_command(nested, depth + 1)
        if decision is not None:
            return decision
    tokens = _tokenize_shell(command)
    if tokens is None:
        low = command.lower()
        if (
            "terraform" in low
            or "tofu" in low
            or any(_token_has_sensitive_tf_path(part.strip("'\"")) for part in command.split())
        ):
            return Decision("deny", "BLOCKED: unreadable shell command mentioning terraform/tofu.")
        return None
    for pipeline in _split_pipelines(tokens):
        for idx, stage in enumerate(pipeline):
            downstream = pipeline[idx + 1 :]
            decision = _check_tf_stage(stage, downstream, depth)
            if decision is not None:
                return decision
            if any(_token_has_strictly_sensitive_tf_path(tok) for tok in stage):
                return Decision(
                    "deny",
                    "BLOCKED: reading or writing Terraform state, tfvars, or plan.json files "
                    "is prohibited for agents.",
                )
            if any(
                _token_has_tfplan_path(tok) for tok in stage
            ) and not _stage_allows_tfplan_tokens(stage):
                return Decision(
                    "deny",
                    "BLOCKED: Terraform plan files may only be created with `plan -out`, "
                    "inspected via `show`, or removed.",
                )
    return None


def decide(tool: str, args: dict[str, object]) -> Decision | None:
    """Return None when the call may proceed, or a Decision('deny', reason) to block it."""
    if tool in SHELL_TOOLS or SHELL_HINT.search(tool):
        return _check_command(_extract_command(args))
    if tool in FILE_TOOLS or ("url" not in tool.lower() and FILE_HINT.search(tool)):
        for path in _paths(args):
            if _is_sensitive_tf_path(path):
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
