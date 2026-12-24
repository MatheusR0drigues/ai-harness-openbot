"""Stdlib-only secret scanner (computational sensor).

Detects credential patterns (generic, cloud/GCP, provider tokens, connection
strings, Bearer tokens, Azure SAS URLs, and unquoted shell/config assignments) as well as
unignored sensitive files (.env, *.pem, *.key, *.tfstate, ...). Exposes
`scan_text` so PreToolUse guards can block secrets before touching disk.

Runs both inside repositories configured with `harness.toml` + `config.py`
and standalone inside the global OpenBot plugin (`plugin/scripts/`).

Usage:
  python scripts/harness/check_secrets.py              # scan whole repository
  python scripts/harness/check_secrets.py path [path]  # scan files or directories

Allowlist: append `secret-scan: allow` on the offending line (or within the
spanning lines of a multiline finding).
"""

from __future__ import annotations

import argparse
import bisect
import fnmatch
import importlib
import os
import re
import stat

# Bandit B404: only `git ls-files` runs, with a fixed argv list and no shell.
import subprocess  # nosec B404
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol


def find_repo_root() -> Path:
    cwd = Path.cwd()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".git").exists():
            return candidate
    return cwd


def _load_config_module() -> Any:
    """Use the harness `config` module only when it ships next to this file (local kit).

    In the global plugin copy there is no sibling config.py; an unrelated `config` package
    installed in the environment must never be picked up instead.
    """
    if not Path(__file__).with_name("config.py").is_file():
        return None
    try:
        return importlib.import_module("config")
    except ModuleNotFoundError:
        return None


_CONFIG_MODULE = _load_config_module()
REPO_ROOT: Path = _CONFIG_MODULE.REPO_ROOT if _CONFIG_MODULE is not None else find_repo_root()
ALLOW_MARKER = "secret-scan: allow"
INVENTORY_ENV = "AI_HARNESS_FILE_INVENTORY"
INVENTORY_VERSION = "v1"
_INVENTORY_MAX_BYTES = 33_554_432
MAX_FILE_BYTES = 1_000_000
GIT_TIMEOUT = 30
BINARY_SNIFF_BYTES = 8192
BINARY_SUFFIXES = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".zip",
        ".abf",
        ".xlsx",
        ".parquet",
        ".pbix",
        ".pbit",
        ".docx",
        ".pptx",
        ".webp",
        ".ico",
    }
)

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
        ".pyright",
        ".terraform",
    }
)
EXCLUDED_FILES = frozenset({"uv.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock"})
SENSITIVE_FILE_GLOBS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "id_rsa",
    "id_ed25519",
    "*.tfstate",
    "*.tfstate.*",
)
SENSITIVE_FILE_EXCEPTIONS = frozenset({".env.example", ".env.test"})
UNQUOTED_EXTENSIONS = frozenset({".sh", ".env", ".ini", ".cfg", ".yml", ".yaml", ".toml"})

# Linear field name: the lookbehind starts the search at an identifier boundary, the lookahead
# confirms the name ends in a sensitive word and the possessive quantifier consumes it once.
# The `pw` group marks the password family (shorter values are credentials there).
_FIELD_NAME = (
    r"(?<![\w.-])(?=[\w.-]*?"
    r"(?:(?P<pw>passw(?:or)?d|pwd|senha|client_?secret|clientsecret)|"
    r"api_?key|apikey|secret(?:_?key)?|access_?token|refresh_?token|token)"
    r"(?![\w.-]))[\w.-]*+"
)
_QUOTE = r"(?:\\?[\"'])"
_VALUE_CHAR = r"(?:\\(?![\"'])|[^\"'\\\s])"
_NOT_PLACEHOLDER = (
    r"(?!(?-i:[A-Z][A-Z0-9]*_[A-Z0-9_]+)"
    + _QUOTE
    + r"|\*{3,}"
    + _QUOTE
    + r"|(?:placeholder|changeme|redacted)"
    + _QUOTE
    + r")"
)
_PRIVATE_KEY_FIELD = re.compile(r"\"private_key\"\s*:")

_URL_SAFE_VALUE = re.compile(
    r"^(?:<[^>]+>|\$\{[\w.:-]+\}|\$\{\{.*\}\}|\$\([^)]+\)|\$[A-Z_][A-Z0-9_]*|"
    r"\{[A-Za-z_][\w.:-]*\}|%\([^)]+\)s)$"
)

_SYNTACTIC_SAFE_VALUE = re.compile(
    r"^(?:<[^>]+>|\$\{[\w.:-]+\}|\$\{\{.*\}\}|\$\([^)]+\)|\$[A-Za-z_][A-Za-z0-9_]*|"
    r"\{[A-Za-z_][\w.:-]*\}|%\([^)]+\)s|\{\{\s*[\w.:-]+\s*\}\}|"
    r"(?:env|ENV):[A-Za-z_][A-Za-z0-9_.:/-]*|"
    r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)+)$"
)
_SYNTHETIC_MOCK_VALUE = re.compile(r"(?i)^(?:mock|dummy|fake|synthetic|test)[-_][a-z0-9_.-]{4,64}$")
_SELF_REFERENTIAL_FIELD_VALUES = frozenset(
    {
        "password",
        "passwd",
        "senha",
        "client_secret",
        "clientsecret",
        "api_key",
        "apikey",
        "secret_key",
        "access_token",
        "refresh_token",
    }
)
_URL_UNIVERSAL_PLACEHOLDER = re.compile(
    r"^(?:\*{3,}|(?i:placeholder|changeme|redacted)|(?-i:[A-Z][A-Z0-9]*_[A-Z0-9_]+))$"
)
_SPEC_URL_PLACEHOLDER = re.compile(
    r"(?i)^(?:pass(?:word)?|pwd|senha|secret|token|key|user(?:name)?|admin|root|"
    r"test|demo|example|sample|dummy|fake|mock|xxx|\*{3,}|\.{3,}|"
    r"(?:mock|dummy|fake|synthetic|test)[-_][a-z0-9_.-]{4,64})$"
)


class PatternRule(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def regex(self) -> re.Pattern[str]: ...


@dataclass(frozen=True, slots=True)
class _BuiltinRule:
    name: str
    regex: re.Pattern[str]
    value_group: int = 0
    unquoted_only: bool = False
    multiline: bool = False


BUILTIN_PATTERNS: tuple[_BuiltinRule, ...] = (
    _BuiltinRule("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    _BuiltinRule("private-key-block", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    _BuiltinRule(
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{40,})\b"),
    ),
    _BuiltinRule(
        "provider-token",
        re.compile(
            r"\b(?:(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{32,}|"
            r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{10,}|dapi[0-9a-f]{32})\b"
        ),
    ),
    _BuiltinRule("gcp-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    _BuiltinRule("gcp-oauth-refresh-token", re.compile(r"\b1//0[0-9A-Za-z_-]{20,}\b")),
    _BuiltinRule(
        "gcp-service-account-json",
        # Start marker only; `_service_account_starts` pairs it with a later `"private_key":`.
        re.compile(r"\"type\"\s*:\s*\"service_account\""),
        multiline=True,
    ),
    _BuiltinRule(
        "azure-sas-token",
        re.compile(r"[?&]sig=([A-Za-z0-9%+/=]{20,})"),
        value_group=1,
    ),
    _BuiltinRule(
        "password-in-url",
        re.compile(
            r"\b[a-z][a-z0-9+.\-]{0,31}://([^\s'\"/:@{}<>]{1,256}:[^\s'\"/@{}<>]{1,256})@",
            re.IGNORECASE,
        ),
        value_group=1,
    ),
    _BuiltinRule(
        "connection-string-credential",
        re.compile(
            r"(?<![\w$])(?:password|pwd|accountkey|sharedaccesskey)\s*=\s*"
            r"([^;\"'\s(),[\]{}]{6,512}+)(?=\s*[;\"'])",
            re.IGNORECASE,
        ),
        value_group=1,
    ),
    _BuiltinRule(
        "bearer-token",
        re.compile(
            r"(?<![\w-])(?i:bearer)[ \t]+(?=[A-Za-z0-9._~+/=-]*\d)([A-Za-z0-9._~+/=-]{16,}+)"
        ),
        value_group=1,
    ),
    _BuiltinRule(
        "generic-secret-assignment",
        re.compile(
            _FIELD_NAME
            + _QUOTE
            + r"?\s*[=:]\s*"
            + _QUOTE
            + _NOT_PLACEHOLDER
            + r"((?(pw)"
            + _VALUE_CHAR
            + r"{8,}+|"
            + _VALUE_CHAR
            + r"{12,}+))"
            + _QUOTE,
            re.IGNORECASE,
        ),
        value_group=2,
    ),
    _BuiltinRule(
        "unquoted-secret-assignment",
        re.compile(
            r"^\s*(?:-\s+)?(?:export\s+)?"
            + _FIELD_NAME
            + r"\s*[:=]\s*([^\s'\"#]{12,}+)\s*(?:#.*)?$",
            re.IGNORECASE,
        ),
        value_group=2,
        unquoted_only=True,
    ),
)

HINT = (
    "Remove secrets from files. Load credentials from environment variables, "
    "a git-ignored .env file, or Application Default Credentials (ADC). "
    f"For a proven false positive, append `{ALLOW_MARKER}` (in a comment) to that line."
)


@dataclass(frozen=True, slots=True)
class Finding:
    path: str
    line: int
    rule: str

    def render(self) -> str:
        location = f"{self.path}:{self.line}" if self.line else self.path
        return f"{location}: [{self.rule}]"


_SERVICE_ACCOUNT_RULE = "gcp-service-account-json"
# Project `safe_value_patterns` only release the generic assignment rules; every other rule
# (provider formats, Bearer, URL, SAS, connection string) keeps `safe_values` only.
_SAFE_PATTERN_RULES = frozenset({"generic-secret-assignment", "unquoted-secret-assignment"})


def _is_spec_markdown(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    return (normalized.startswith("specs/") or "/specs/" in normalized) and normalized.endswith(
        ".md"
    )


def _is_safe_match(
    rule_name: str,
    candidate: str,
    safe_values: Sequence[str],
    safe_patterns: Sequence[re.Pattern[str]] = (),
    path: str = "",
) -> bool:
    parts = [candidate]
    if rule_name == "password-in-url" and ":" in candidate:
        pw = candidate.split(":", 1)[1]
        if _URL_UNIVERSAL_PLACEHOLDER.fullmatch(pw) is not None:
            return True
        if _is_spec_markdown(path) and _SPEC_URL_PLACEHOLDER.fullmatch(pw) is not None:
            return True
        parts.append(pw)
    safe_syntax = _URL_SAFE_VALUE if rule_name == "password-in-url" else _SYNTACTIC_SAFE_VALUE
    return any(
        part in safe_values
        or safe_syntax.match(part)
        or (
            rule_name in _SAFE_PATTERN_RULES
            and (
                _SYNTHETIC_MOCK_VALUE.fullmatch(part) is not None
                or part.lower() in _SELF_REFERENTIAL_FIELD_VALUES
            )
        )
        or any(pattern.fullmatch(part) for pattern in safe_patterns)
        for part in parts
    )


def _allows_unquoted(path: str) -> bool:
    pure = PurePosixPath(path.replace("\\", "/"))
    return pure.suffix.lower() in UNQUOTED_EXTENSIONS or pure.name.startswith(".env")


def _service_account_starts(start_marker: re.Pattern[str], text: str) -> Iterator[int]:
    """Offsets where `start_marker` is followed, anywhere later, by a `"private_key":` field.

    Same non-overlapping result as `start.*?private_key` with DOTALL, in two linear scans: each
    start pairs with the first private_key beginning at or after the marker end.
    """
    private_keys = list(_PRIVATE_KEY_FIELD.finditer(text))
    key_starts = [m.start() for m in private_keys]
    previous_end = 0
    for marker in start_marker.finditer(text):
        if marker.start() < previous_end:
            continue
        index = bisect.bisect_left(key_starts, marker.end())
        if index == len(private_keys):
            return
        previous_end = private_keys[index].end()
        yield marker.start()


def scan_text(
    text: str,
    path: str = "input",
    extra: Sequence[PatternRule] = (),
    safe_values: Sequence[str] = (),
    safe_patterns: Sequence[re.Pattern[str]] = (),
) -> list[Finding]:
    lines = text.splitlines()
    findings: list[Finding] = []

    for rule in BUILTIN_PATTERNS:
        if rule.name != _SERVICE_ACCOUNT_RULE:
            continue
        counted_to, start_line = 0, 1
        marked_line, line_is_marked = 0, False
        for start in _service_account_starts(rule.regex, text):
            start_line += text.count("\n", counted_to, start)
            counted_to = start
            # Only the line where the block starts may carry the marker: a marker further down
            # (or on an unrelated line above) never exempts a multiline credential.
            if start_line != marked_line:  # one scan per line: a long line may hold many matches
                marked_line = start_line
                line_is_marked = start_line <= len(lines) and ALLOW_MARKER in lines[start_line - 1]
            if line_is_marked:
                continue
            findings.append(Finding(path, start_line, rule.name))

    allow_unquoted = _allows_unquoted(path)
    for number, line in enumerate(lines, start=1):
        if ALLOW_MARKER in line:
            continue
        for rule in BUILTIN_PATTERNS:
            if rule.multiline or (rule.unquoted_only and not allow_unquoted):
                continue
            for match in rule.regex.finditer(line):
                if rule.value_group:
                    candidate = match.group(rule.value_group)
                    patterns = safe_patterns if rule.name in _SAFE_PATTERN_RULES else ()
                    if _is_safe_match(rule.name, candidate, safe_values, patterns, path):
                        continue
                findings.append(Finding(path, number, rule.name))
                break
        for pattern in extra:
            if pattern.regex.search(line):
                findings.append(Finding(path, number, pattern.name))

    return findings


def load_gitignore(root: Path) -> list[str]:
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    lines = gitignore.read_text(encoding="utf-8-sig").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def _segments_match(pattern: Sequence[str], path: Sequence[str]) -> bool:
    """Match path segments like git: `*` never crosses `/`, `**` spans zero or more folders."""
    if not pattern:
        return not path
    head = pattern[0]
    if head == "**":
        return any(_segments_match(pattern[1:], path[index:]) for index in range(len(path) + 1))
    return (
        bool(path) and fnmatch.fnmatchcase(path[0], head) and _segments_match(pattern[1:], path[1:])
    )


def _rule_matches(rule: str, candidate: str, is_dir: bool) -> bool | None:
    """True/False when `rule` ignores/re-includes `candidate`; None when it does not apply."""
    negate = rule.startswith("!")
    pattern = rule[1:] if negate else rule
    dir_only = pattern.endswith("/")
    pattern = pattern.rstrip("/")
    if not pattern or (dir_only and not is_dir):
        return None
    if "/" in pattern:  # anchored to the repository root
        matched = _segments_match(pattern.lstrip("/").split("/"), candidate.split("/"))
    else:
        matched = fnmatch.fnmatchcase(candidate.rsplit("/", 1)[-1], pattern)
    return (not negate) if matched else None


def is_ignored(
    rel: str,
    rules: Sequence[str],
    _cache: dict[tuple[str, bool], bool] | None = None,
) -> bool:
    """Minimal .gitignore semantics on a POSIX path relative to the repository root.

    A pattern containing `/` is anchored to the root, a trailing `/` matches directories only,
    `!` re-includes and the last matching rule wins. As in git, a file inside an ignored
    directory cannot be re-included.
    """
    cache = {} if _cache is None else _cache
    parts = rel.split("/")
    for depth in range(1, len(parts) + 1):
        candidate = "/".join(parts[:depth])
        is_dir = depth < len(parts)
        key = (candidate, is_dir)
        ignored = cache.get(key)
        if ignored is None:
            ignored = False
            for rule in rules:
                decision = _rule_matches(rule, candidate, is_dir)
                if decision is not None:
                    ignored = decision
            cache[key] = ignored
        if ignored:
            return True
    return False


def canonical_name(name: str) -> str:
    """The file name the OS actually opens, lowercased.

    NTFS and APFS are case-insensitive (`.ENV`), Windows drops trailing dots and spaces
    (`.env.`) and `name::$DATA` / `name:stream` address a stream of `name`.
    """
    lowered = name.lower()
    base = lowered.split(":", 1)[0] if ":" in lowered else lowered
    return base.rstrip(". ") or base


def is_sensitive_file(name: str) -> bool:
    """Case-, stream- and trailing-dot-insensitive on every OS (see `canonical_name`)."""
    lowered = canonical_name(name)
    if lowered in SENSITIVE_FILE_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatchcase(lowered, glob) for glob in SENSITIVE_FILE_GLOBS)


def relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return path.as_posix()


def is_excluded(rel: str, name: str, exempt: Sequence[str]) -> bool:
    parts = rel.split("/")
    if name in EXCLUDED_FILES or any(part in EXCLUDED_DIRS for part in parts[:-1]):
        return True
    return any(rel == prefix.rstrip("/") or rel.startswith(prefix) for prefix in exempt)


def should_prune_dir(parent: Path, name: str) -> bool:
    """Skip excluded caches, `.claude/worktrees`, and nested git repos/worktrees."""
    if name in EXCLUDED_DIRS:
        return True
    if name == "worktrees" and parent.name == ".claude":
        return True
    return (parent / name / ".git").exists()


def iter_repo_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not should_prune_dir(base, d)]
        for name in filenames:
            yield base / name


def is_binary(path: Path, head: bytes) -> bool:
    """Binary by suffix (case-insensitive) or by a NUL byte in the first `BINARY_SNIFF_BYTES`."""
    return path.suffix.lower() in BINARY_SUFFIXES or b"\x00" in head[:BINARY_SNIFF_BYTES]


def read_text_file(path: Path) -> str | None:
    if path.suffix.lower() in BINARY_SUFFIXES:
        return None
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if is_binary(path, data[:BINARY_SNIFF_BYTES]):
        return None
    return data.decode("utf-8", errors="replace")


def _dir_inside_base(
    parent: Path,
    base: Path,
    resolved_base: Path,
    cache: dict[Path, bool],
) -> bool:
    cached = cache.get(parent)
    if cached is not None:
        return cached
    if not parent.is_relative_to(base):
        cache[parent] = False
        return False
    if not _dir_inside_base(parent.parent, base, resolved_base, cache):
        cache[parent] = False
        return False
    try:
        is_link = stat.S_ISLNK(parent.lstat().st_mode)
        inside = parent.resolve().is_relative_to(resolved_base) if is_link else True
    except OSError:
        inside = False
    cache[parent] = inside
    return inside


def collect_git_inventory(
    root: Path, pathspecs: Sequence[str] = ()
) -> tuple[list[Path], frozenset[str]] | None:
    """Collect `(candidate_files, tracked_set)` in a single `git ls-files -t -z` call.

    `core.fsmonitor=false` keeps a tampered `.git/config` from running a command during the
    listing, and `core.quotePath=false` avoids C-escaped paths. Entries that leave `root`
    (through `..` or a symbolic link) are dropped.
    """
    if not (root / ".git").exists():
        return None
    argv = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.quotePath=false",
        "-C",
        str(root),
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "-t",
    ]
    if pathspecs:
        argv.extend(["--", *pathspecs])
    try:
        # Bandit B603, B607: fixed argv without a shell; `git` is the user's own tool on PATH.
        completed = subprocess.run(  # nosec B603 B607
            argv,
            capture_output=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    base = Path(os.path.normpath(root))
    try:
        resolved_base = base.resolve()
    except OSError:
        return None
    dir_cache: dict[Path, bool] = {base: True}
    found: set[Path] = set()
    tracked: set[str] = set()
    for record in completed.stdout.decode("utf-8", errors="replace").split("\0"):
        if not record:
            continue
        tag, sep, entry = record.partition(" ")
        if sep != " " or len(tag) != 1 or not entry:
            continue
        candidate = Path(os.path.normpath(base / entry))
        if not candidate.is_relative_to(base):
            continue
        try:
            mode = candidate.lstat().st_mode
            valid = False
            if stat.S_ISLNK(mode):
                if candidate.resolve().is_relative_to(resolved_base) and candidate.is_file():
                    valid = True
            elif stat.S_ISREG(mode) and _dir_inside_base(
                candidate.parent, base, resolved_base, dir_cache
            ):
                valid = True
            if valid:
                found.add(candidate)
                if tag != "?":
                    tracked.add(candidate.relative_to(base).as_posix())
        except OSError:
            continue
    return sorted(found), frozenset(tracked)


def write_inventory_file(root: Path) -> Path | None:
    """Serialize `collect_git_inventory(root)` to a temporary `v1` file for shared gates."""
    inventory = collect_git_inventory(root)
    if inventory is None:
        return None
    files, tracked_set = inventory
    try:
        resolved_root = str(root.resolve())
    except OSError:
        return None
    base = Path(os.path.normpath(root))
    records = [INVENTORY_VERSION, resolved_root]
    for path in files:
        try:
            rel = path.relative_to(base).as_posix()
        except ValueError:
            rel = relative(path, root)
        tag = "T" if rel in tracked_set else "U"
        records.append(f"{tag}\t{rel}")
    payload = ("\0".join(records) + "\0").encode("utf-8")
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix="ai-harness-inv-",
            suffix=".bin",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
        return tmp_path
    except OSError:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        return None


def read_inventory_file(path: Path, root: Path) -> tuple[list[Path], frozenset[str]] | None:
    """Validate and load a `v1` inventory file for `root`; return None on any violation."""
    try:
        st = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > _INVENTORY_MAX_BYTES:
        return None
    try:
        text = path.read_bytes().decode("utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return None
    if not text.endswith("\0"):
        return None
    records = text[:-1].split("\0")
    if len(records) < 2 or records[0] != INVENTORY_VERSION:
        return None
    try:
        resolved_base = root.resolve()
    except OSError:
        return None
    if records[1] != str(resolved_base):
        return None
    base = Path(os.path.normpath(root))
    dir_cache: dict[Path, bool] = {base: True}
    found: set[Path] = set()
    tracked: set[str] = set()
    for record in records[2:]:
        tag, sep, relpath = record.partition("\t")
        if sep != "\t" or "\t" in relpath or tag not in ("T", "U") or not relpath:
            return None
        if "\\" in relpath or relpath.startswith("/"):
            return None
        pure = PurePosixPath(relpath)
        if pure.is_absolute() or ".." in pure.parts:
            return None
        if len(relpath) >= 2 and relpath[1] == ":" and relpath[0].isalpha():
            return None
        candidate = Path(os.path.normpath(base / relpath))
        if not candidate.is_relative_to(base):
            return None
        try:
            cand_mode = candidate.lstat().st_mode
        except OSError:
            continue
        if stat.S_ISLNK(cand_mode):
            try:
                if not (candidate.resolve().is_relative_to(resolved_base) and candidate.is_file()):
                    return None
            except OSError:
                return None
        elif not stat.S_ISREG(cand_mode) or not _dir_inside_base(
            candidate.parent, base, resolved_base, dir_cache
        ):
            return None
        found.add(candidate)
        if tag == "T":
            tracked.add(candidate.relative_to(base).as_posix())
    return sorted(found), frozenset(tracked)


def candidate_files(root: Path) -> list[Path] | None:
    """Tracked plus untracked, not ignored files that exist under `root`; None when git cannot say.

    `core.fsmonitor=false` keeps a tampered `.git/config` from running a command during the
    listing. Entries that leave `root` (through `..` or a symbolic link) are dropped.
    """
    inventory = collect_git_inventory(root)
    return None if inventory is None else inventory[0]


def git_tracked_files(root: Path) -> frozenset[str] | None:
    """Paths git tracks under the repository `root`, or None when that cannot be known."""
    if not (root / ".git").exists():
        return None
    try:
        # Bandit B603, B607: fixed argv without a shell; `git` is the user's own tool on PATH.
        completed = subprocess.run(  # nosec B603 B607
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), "ls-files", "-z", "--cached"],
            capture_output=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return frozenset(p for p in completed.stdout.decode("utf-8", "replace").split("\0") if p)


TrackedFiles = Callable[[Path], "frozenset[str] | None"]


def scan_files(
    files: Iterable[Path],
    root: Path,
    exempt: Sequence[str] = (),
    extra: Sequence[PatternRule] = (),
    safe_values: Sequence[str] = (),
    tracked: TrackedFiles = git_tracked_files,
    explicit: bool = False,
    safe_patterns: Sequence[re.Pattern[str]] = (),
) -> list[Finding]:
    """Scan files; `.gitignore` only skips files git confirms are untracked.

    git never ignores a tracked file, so a new `.gitignore` line must not hide committed content
    from the gate; when git cannot answer (no repository, no git), ignored files are scanned too.
    With `explicit=True` (paths named on the command line) ignored files are scanned as well.
    """
    rules = load_gitignore(root)
    ignored_cache: dict[tuple[str, bool], bool] = {}
    tracked_set = tracked(root)
    findings: list[Finding] = []
    for path in files:
        rel = relative(path, root)
        if is_excluded(rel, path.name, exempt) or not path.is_file():
            continue
        ignored = is_ignored(rel, rules, ignored_cache)
        is_tracked = tracked_set is not None and rel in tracked_set
        if is_sensitive_file(path.name):
            if is_tracked:
                findings.append(Finding(rel, 0, "sensitive-file-tracked"))
            elif not ignored:
                findings.append(Finding(rel, 0, "sensitive-file-not-gitignored"))
            continue  # never read credential files, even ignored ones
        if not explicit and ignored and tracked_set is not None and not is_tracked:
            continue  # untracked local overrides and scratch never reach a commit
        text = read_text_file(path)
        if text is not None:
            findings.extend(scan_text(text, rel, extra, safe_values, safe_patterns))
    return findings


def load_settings(
    config_path: Path | None = None,
    root: Path | None = None,
) -> tuple[
    tuple[str, ...],
    tuple[PatternRule, ...],
    tuple[str, ...],
    tuple[re.Pattern[str], ...],
]:
    """Secret settings from active config; standalone mode or missing file returns empty tuples."""
    if _CONFIG_MODULE is None:
        return (), (), (), ()
    effective_root = REPO_ROOT if root is None else root
    target = _CONFIG_MODULE.resolve_config_path(effective_root, config_path)
    if not isinstance(target, Path) or not target.is_file():
        return (), (), (), ()
    cfg = _CONFIG_MODULE.load(target)
    return cfg.exempt_paths, cfg.extra_patterns, cfg.safe_values, cfg.safe_value_patterns


def expand_targets(args: Sequence[str], root: Path) -> list[Path]:
    """Without arguments, the inventory/git candidate listing (disk walk when git cannot answer)."""
    if not args:
        inv_raw = os.environ.get(INVENTORY_ENV)
        if inv_raw:
            inv = read_inventory_file(Path(inv_raw), root)
            if inv is not None:
                return inv[0]
        candidates = candidate_files(root)
        return list(iter_repo_files(root)) if candidates is None else candidates
    targets: list[Path] = []
    for raw in args:
        candidate = Path(raw)
        if not candidate.is_absolute() and not candidate.exists():
            candidate = root / candidate
        if candidate.is_dir():
            targets.extend(iter_repo_files(candidate))
        else:
            targets.append(candidate)
    return targets


_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def resolve_diff_base(root: Path, explicit_base: str | None = None) -> str | None:
    """Return `explicit_base` if given, else `origin/main` or `HEAD` when present in `root`."""
    if explicit_base is not None:
        return explicit_base
    for candidate in ("origin/main", "HEAD"):
        try:
            # Bandit B603, B607: fixed argv without a shell; `git` is the user's own tool on PATH.
            completed = subprocess.run(  # nosec B603 B607
                [
                    "git",
                    "-c",
                    "core.fsmonitor=false",
                    "-C",
                    str(root),
                    "rev-parse",
                    "--verify",
                    "--quiet",
                    candidate,
                ],
                capture_output=True,
                timeout=GIT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode == 0:
            return candidate
    return None


def git_diff_text(root: Path, base: str, targets: Sequence[str] = ()) -> str | None:
    """Return unified=0 diff against `base` in `root`, or None on git failure."""
    cmd = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-C",
        str(root),
        "diff",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        base,
        "--",
        *targets,
    ]
    try:
        # Bandit B603, B607: fixed argv without a shell; `git` is the user's own tool on PATH.
        completed = subprocess.run(  # nosec B603 B607
            cmd,
            capture_output=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.decode("utf-8", errors="replace")


def parse_diff_added_lines(diff_text: str) -> dict[str, list[tuple[int, str]]]:
    """Extract `{rel_path: [(line_number, content), ...]}` for added/modified lines in a diff."""
    added: dict[str, list[tuple[int, str]]] = {}
    current_file: str | None = None
    new_line: int | None = None
    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ "):
            target = raw_line[4:]
            if target == "/dev/null":
                current_file = None
            elif target.startswith("b/"):
                current_file = target[2:]
                added.setdefault(current_file, [])
            else:
                current_file = target
                added.setdefault(current_file, [])
            new_line = None
            continue
        if raw_line.startswith("--- "):
            continue
        if raw_line.startswith("@@ "):
            match = _HUNK_HEADER_RE.match(raw_line)
            new_line = int(match.group(1)) if match else None
            continue
        if current_file is None or new_line is None:
            continue
        if raw_line.startswith("+"):
            added[current_file].append((new_line, raw_line[1:]))
            new_line += 1
        elif raw_line.startswith(" "):
            new_line += 1
    return added


def scan_diff_text(
    diff_text: str,
    exempt: Sequence[str] = (),
    extra: Sequence[PatternRule] = (),
    safe_values: Sequence[str] = (),
    safe_patterns: Sequence[re.Pattern[str]] = (),
) -> list[Finding]:
    """Scan only added/modified lines in a unified git diff (no static baseline file)."""
    findings: list[Finding] = []
    for rel, numbered_lines in parse_diff_added_lines(diff_text).items():
        name = PurePosixPath(rel).name
        if is_excluded(rel, name, exempt):
            continue
        if is_sensitive_file(name):
            findings.append(Finding(rel, 0, "sensitive-file-in-diff"))
            continue
        if not numbered_lines:
            continue
        joined = "\n".join(content for _, content in numbered_lines)
        for finding in scan_text(joined, rel, extra, safe_values, safe_patterns):
            actual_line = (
                numbered_lines[finding.line - 1][0]
                if 1 <= finding.line <= len(numbered_lines)
                else finding.line
            )
            findings.append(Finding(rel, actual_line, finding.rule))
    return findings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Scan repository or git diff for secrets.")
    parser.add_argument("paths", nargs="*", help="files or directories to scan")
    parser.add_argument(
        "--diff",
        action="store_true",
        help="scan only added/modified lines in git diff against --base",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="git ref for --diff (default: origin/main or HEAD)",
    )
    parser.add_argument("--repo-root", type=Path, default=None, help="target repository root")
    parser.add_argument("--config", type=Path, default=None, help="harness.toml path")
    return parser


def main(
    argv: Sequence[str] | None = None,
    root: Path = REPO_ROOT,
    config_path: Path | None = None,
) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    parsed = _build_parser().parse_args(raw_args)
    effective_root = root if parsed.repo_root is None else parsed.repo_root
    effective_config = config_path if parsed.config is None else parsed.config
    if effective_config is None and parsed.repo_root is not None:
        if _CONFIG_MODULE is not None:
            effective_config = _CONFIG_MODULE.resolve_config_path(effective_root)
        else:
            dotdir_cfg = effective_root / ".harness" / "config.toml"
            effective_config = (
                dotdir_cfg if dotdir_cfg.is_file() else (effective_root / "harness.toml")
            )
    try:
        exempt, extra, safe_values, safe_patterns = load_settings(
            effective_config, root=effective_root
        )
    except Exception as exc:
        if _CONFIG_MODULE is not None and isinstance(exc, _CONFIG_MODULE.ConfigError):
            print(f"HARNESS CONFIG INVALID: {exc}")
            return 1
        raise
    if parsed.diff:
        base = resolve_diff_base(effective_root, parsed.base)
        if base is None:
            print("SECRET SCAN FAILED: could not resolve git diff base (pass --base <ref>)")
            return 1
        diff_text = git_diff_text(effective_root, base, parsed.paths)
        if diff_text is None:
            print(f"SECRET SCAN FAILED: git diff failed for base `{base}`")
            return 1
        findings = scan_diff_text(diff_text, exempt, extra, safe_values, safe_patterns)
    else:
        if parsed.paths:
            files = expand_targets(parsed.paths, effective_root)
            tracked_fn: TrackedFiles = git_tracked_files
        else:
            inv_raw = os.environ.get(INVENTORY_ENV)
            inv = read_inventory_file(Path(inv_raw), effective_root) if inv_raw else None
            if inv is None:
                inv = collect_git_inventory(effective_root)
            if inv is not None:
                files, tracked_set = inv

                def _known_tracked(_root: Path) -> frozenset[str]:
                    return tracked_set

                tracked_fn = _known_tracked
            else:
                files = list(iter_repo_files(effective_root))

                def _unknown_tracked(_root: Path) -> None:
                    return None

                tracked_fn = _unknown_tracked
        findings = scan_files(
            files,
            effective_root,
            exempt,
            extra,
            safe_values,
            tracked=tracked_fn,
            explicit=bool(parsed.paths),
            safe_patterns=safe_patterns,
        )
    if not findings:
        print("SECRET SCAN PASSED")
        return 0
    print(f"SECRET SCAN FAILED: {len(findings)} finding(s)")
    for finding in findings:
        print(f"  {finding.render()}")
    print("--- fix hint ---")
    print(HINT)
    return 1


if __name__ == "__main__":
    sys.exit(main())
