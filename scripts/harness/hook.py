"""Hook dispatcher for OpenBot (IDE, CLI, and 2.0) - stdlib only.

Hookless OpenBot builds run CI verification instead; direct CLI invocation:
  python scripts/harness/cli.py hook <event> --agent openbot
reading the JSON payload from stdin.

Events:
  pre              PreToolUse: run all 9 deny guards (fail closed with `{"decision": "deny"}`
                   on violations/errors) and confirm guards (`{"decision": "force_ask"}` on PR
                   creation); silent exit 0 on allowed calls (NEVER `allow`).
  post             PostToolUse: clear transactional integrity snapshot and print `{}`.
  pre-invocation   PreInvocation: print `{}`.
  post-invocation  PostInvocation: print `{}`.
  stop             Stop: honor terminal reasons immediately; otherwise run `verify --fast`
                   up to MAX_CONTINUATIONS attempts, then return `{"decision": "stop"}`.
  session-start    SessionStart: validate harness config and the controls baseline; emit
                   `injectSteps` only when there is a warning.

Why the Stop counter is persisted per conversation (and never reset by `continuationActive`):
the OpenBot IDE never sends `continuationActive`, so a Stop caused by our own
`{"decision": "continue"}` looks exactly like the end of a fresh user turn. Resetting the
counter whenever `continuationActive` is false would restart the cycle on every IDE Stop and
loop forever. The counter file in STATE_DIR is therefore the only loop bound: it resets when
`verify --fast` passes or a terminal `terminationReason` ends the chain, and after giving up it
stays above MAX_CONTINUATIONS so later failing Stops end the session instead of continuing.
`model_stop` and `NO_TOOL_CALL` are normal model endings, not terminal reasons.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat

# Bandit B404: fixed git argv list only, never a shell.
import subprocess  # nosec B404
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import cast

import cli
import config
import payload
from config import ConfigError
from payload import Event, PayloadError

REPO_ROOT = config.REPO_ROOT
STATE_DIR = Path(tempfile.gettempdir()) / "ai-harness"
MAX_CONTINUATIONS = 2
LOCK_WAIT_TIMEOUT = 60.0
LOCK_STALE_TTL = 300.0

TERMINAL_REASONS = frozenset(
    {
        "USER_CANCELED",
        "ERROR",
        "error",
        "MAX_INVOCATIONS",
        "MAX_FORCED_INVOCATIONS",
        "MAX_TOKEN_BUDGET_EXCEEDED",
        "max_steps_exceeded",
        "TERMINAL_STEP_TYPE",
        "TERMINAL_CUSTOM_HOOK",
        "INJECTED_RESPONSE",
    }
)

Guard = Callable[[Event], "str | None"]
VerifyFn = Callable[[], tuple[bool, str]]
NoticeFn = Callable[[], "str | None"]
HasChangesFn = Callable[[], bool]


def _guards() -> ModuleType:
    import guards

    return guards


def __getattr__(name: str) -> object:
    if name == "GUARDS":
        return _guards().ALL
    if name == "CONFIRM_GUARDS":
        return _guards().CONFIRM
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


UNREADABLE_HINT = (
    "The harness blocks tool calls it cannot inspect. If this keeps happening, the agent's hook "
    "payload format changed: tell the human (see docs/agent-setup.md, payload inspection)."
)


@dataclass(frozen=True, slots=True)
class Response:
    code: int
    stdout: str = ""
    stderr: str = ""


def block(reason: str) -> Response:
    """OpenBot deny contract; also used for unknown agents so a typo still fails closed."""
    return Response(0, json.dumps({"decision": "deny", "reason": reason}))


def ask(reason: str) -> Response:
    """OpenBot confirmation contract for gated actions such as PR creation."""
    return Response(0, json.dumps({"decision": "force_ask", "reason": reason}))


def handle_pre(
    event: Event,
    active_guards: Sequence[Guard],
    confirm_guards: Sequence[Guard] | None = None,
) -> Response:
    effective_confirm = (
        cast(Sequence[Guard], _guards().CONFIRM) if confirm_guards is None else confirm_guards
    )
    for guard in active_guards:
        name = getattr(guard, "__name__", "guard")
        try:
            reason = guard(event)
        except Exception as exc:  # fail closed: a broken guard must not let the call through
            return block(f"BLOCKED by harness: guard `{name}` failed ({exc}).")
        if reason:
            return block(f"BLOCKED by harness ({name}): {reason}")
    for guard in effective_confirm:
        name = getattr(guard, "__name__", "guard")
        try:
            reason = guard(event)
        except Exception as exc:  # fail closed: a broken confirm guard must not allow through
            return block(f"BLOCKED by harness: guard `{name}` failed ({exc}).")
        if reason:
            return ask(f"CONFIRMATION required ({name}): {reason}")
    return Response(0)


def _git_path(directory: Path, flag: str) -> Path | None:
    """Resolve a git path query (`--show-toplevel` or `--git-common-dir`) for `directory`."""
    try:
        # Bandit B603, B607: fixed git argv list without shell.
        completed = subprocess.run(  # nosec B603 B607
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(directory),
                "rev-parse",
                flag,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    raw = completed.stdout.strip()
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = directory / candidate
    try:
        return candidate.resolve()
    except OSError:
        return None


def resolve_stop_root(cwd: str, repo_root: Path = REPO_ROOT) -> Path:
    """Return the session's git worktree root when it shares `--git-common-dir` with `repo_root`.

    Prevents running `fast_verify` against an unrelated repository when `cwd` points outside
    the repository (ASI03).
    """
    if not cwd:
        return repo_root
    cwd_path = Path(cwd)
    if not cwd_path.is_dir():
        return repo_root
    try:
        if cwd_path.resolve() == repo_root.resolve():
            return repo_root
    except OSError:
        return repo_root
    toplevel = _git_path(cwd_path, "--show-toplevel")
    if toplevel is None:
        return repo_root
    expected_common = _git_path(repo_root, "--git-common-dir")
    actual_common = _git_path(toplevel, "--git-common-dir")
    if expected_common is None or actual_common is None or actual_common != expected_common:
        return repo_root
    return toplevel


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        win_dll_cls = getattr(ctypes, "WinDLL", None)
        get_last_error = getattr(ctypes, "get_last_error", None)
        if win_dll_cls is None or get_last_error is None:
            return True
        kernel32 = win_dll_cls("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        open_process.restype = ctypes.c_void_p
        get_exit_code = kernel32.GetExitCodeProcess
        get_exit_code.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        get_exit_code.restype = ctypes.c_int
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int

        process_query_limited = 0x1000
        still_active = 259
        error_access_denied = 5
        handle = open_process(process_query_limited, 0, pid)
        if not handle:
            return bool(get_last_error() == error_access_denied)
        try:
            exit_code = ctypes.c_uint32()
            if not get_exit_code(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == still_active
        finally:
            close_handle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _verify_lock_path(target: Path, state_dir: Path) -> Path:
    try:
        resolved = str(target.resolve())
    except OSError:
        resolved = str(target)
    repo_sha16 = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]
    return state_dir / f"verify-{repo_sha16}.lock"


def _lock_is_stale(
    lock_path: Path,
    *,
    st: os.stat_result | None,
    now: float,
    stale_ttl_s: float,
    pid_alive_fn: Callable[[int], bool],
) -> bool:
    if st is not None and stat.S_ISLNK(st.st_mode):
        return now - st.st_mtime > stale_ttl_s
    try:
        raw = lock_path.read_text(encoding="utf-8")
        data: object = json.loads(raw)
    except (OSError, ValueError):
        return st is not None and (now - st.st_mtime > stale_ttl_s)
    if not isinstance(data, dict):
        return st is not None and (now - st.st_mtime > stale_ttl_s)
    parsed = cast(dict[str, object], data)
    created = parsed.get("created")
    pid = parsed.get("pid")
    if (
        not isinstance(created, (int, float))
        or isinstance(created, bool)
        or not isinstance(pid, int)
        or isinstance(pid, bool)
    ):
        return st is not None and (now - st.st_mtime > stale_ttl_s)
    if now - float(created) > stale_ttl_s:
        return True
    return not pid_alive_fn(pid)


def _acquire_verify_lock(
    lock_path: Path,
    *,
    timeout_s: float = LOCK_WAIT_TIMEOUT,
    stale_ttl_s: float = LOCK_STALE_TTL,
    now_fn: Callable[[], float] = time.time,
    sleep_fn: Callable[[float], None] = time.sleep,
    pid_alive_fn: Callable[[int], bool] = _pid_is_alive,
) -> bool:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    start = now_fn()
    backoff = 0.1
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            now = now_fn()
            try:
                st = lock_path.lstat()
            except FileNotFoundError:
                if now - start >= timeout_s:
                    return False
                continue
            except OSError:
                st = None
            if _lock_is_stale(
                lock_path,
                st=st,
                now=now,
                stale_ttl_s=stale_ttl_s,
                pid_alive_fn=pid_alive_fn,
            ):
                with contextlib.suppress(OSError):
                    lock_path.unlink(missing_ok=True)
                if now_fn() - start >= timeout_s:
                    return False
                continue
            elapsed = now - start
            if elapsed >= timeout_s:
                return False
            delay = min(backoff, timeout_s - elapsed)
            if delay > 0:
                sleep_fn(delay)
            backoff = min(backoff * 2.0, 1.0)
            if now_fn() - start >= timeout_s:
                return False
        else:
            payload_bytes = json.dumps({"created": now_fn(), "pid": os.getpid()}).encode("utf-8")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload_bytes)
            except BaseException:
                with contextlib.suppress(OSError):
                    lock_path.unlink(missing_ok=True)
                raise
            return True


def fast_verify(
    root: Path | None = None,
    *,
    state_dir: Path = STATE_DIR,
    max_workers: int | None = None,
    timeout_s: float = LOCK_WAIT_TIMEOUT,
    stale_ttl_s: float = LOCK_STALE_TTL,
    now_fn: Callable[[], float] = time.time,
    sleep_fn: Callable[[float], None] = time.sleep,
    pid_alive_fn: Callable[[int], bool] = _pid_is_alive,
) -> tuple[bool, str]:
    target = REPO_ROOT if root is None else root
    same_root = target.resolve() == REPO_ROOT.resolve()
    config_path = None if same_root else config.resolve_config_path(target)
    try:
        cfg = config.load(config_path, harness_root=None if same_root else REPO_ROOT)
    except ConfigError as exc:
        return False, f"HARNESS CONFIG INVALID: {exc}"
    import verify

    selected = verify.select_gates(cfg.gates, fast=True)
    effective_workers = min(2, os.cpu_count() or 1) if max_workers is None else max_workers
    lock_path = _verify_lock_path(target, state_dir)
    if not _acquire_verify_lock(
        lock_path,
        timeout_s=timeout_s,
        stale_ttl_s=stale_ttl_s,
        now_fn=now_fn,
        sleep_fn=sleep_fn,
        pid_alive_fn=pid_alive_fn,
    ):
        return (
            False,
            "HARNESS VERIFY LOCK TIMEOUT: another verify --fast is still running for this worktree",
        )
    try:
        if same_root:
            return verify.run_gates(
                selected, verify.subprocess_runner, max_workers=effective_workers
            )

        def _worktree_runner(
            command: Sequence[str],
            timeout: int,
            *,
            extra_env: Mapping[str, str] | None = None,
        ) -> verify.RunResult:
            if extra_env is not None:
                return verify.subprocess_runner(command, timeout, cwd=target, extra_env=extra_env)
            return verify.subprocess_runner(command, timeout, cwd=target)

        return verify.run_gates(
            selected,
            _worktree_runner,
            root=target,
            harness_root=REPO_ROOT,
            config_path=config_path,
            max_workers=effective_workers,
        )
    finally:
        _release_verify_lock(lock_path, os.getpid())


def _release_verify_lock(lock_path: Path, owner_pid: int) -> None:
    try:
        data: object = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict) and cast(dict[str, object], data).get("pid") == owner_pid:
        with contextlib.suppress(OSError):
            lock_path.unlink(missing_ok=True)


_DEFAULT_FAST_VERIFY = fast_verify


def _safe_session(session: str) -> str:
    return re.sub(r"[^\w.-]", "_", session or "default")[:100]


def _counter_file(state_dir: Path, session: str) -> Path:
    return state_dir / f"stop-{_safe_session(session)}.count"


def _flag_file(state_dir: Path, prefix: str, session: str) -> Path:
    return state_dir / f"{prefix}-{_safe_session(session)}.flag"


def _touch_flag(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1", encoding="utf-8")


def _clear_flag(path: Path) -> None:
    path.unlink(missing_ok=True)


_READ_ONLY_GIT_SUBCOMMANDS = frozenset(
    {"status", "diff", "log", "show", "rev-parse", "branch", "ls-files", "check-ignore"}
)
_GIT_BRANCH_MUTATING_FLAGS = frozenset(
    {
        "-d",
        "-D",
        "-m",
        "-M",
        "-c",
        "-C",
        "-f",
        "--delete",
        "--move",
        "--copy",
        "--force",
        "--set-upstream-to",
        "--unset-upstream",
        "--edit-description",
    }
)
_GIT_BRANCH_LIST_FLAGS = frozenset(
    {"-l", "--list", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"}
)
_READ_ONLY_SHELL_VERBS = frozenset(
    {
        "pytest",
        "pyright",
        "get-childitem",
        "gci",
        "dir",
        "ls",
        "select-string",
        "sls",
        "rg",
        "grep",
        "test-path",
        "cat",
        "head",
        "tail",
        "get-content",
        "gc",
        "wc",
        "findstr",
        "pwd",
        "get-location",
        "gl",
        "which",
        "where",
    }
)
_PYTHON_EXECUTABLES = frozenset({"python", "python3", "python.exe", "python3.exe", "py", "py.exe"})
_PYTHON_VALUE_FLAGS = frozenset({"-W", "-X"})
_VERIFY_SCRIPT_NAMES = frozenset({"verify.py", "validate_spec.py", "doctor.py"})
_SCRIPT_MUTATION_FLAGS = frozenset({"--update", "--fix", "-w", "--write"})
_RUFF_MUTATION_FLAGS = frozenset({"--fix", "--fix-only", "--unsafe-fixes", "--add-noqa"})
_UV_RUN_SKIP_FLAGS = frozenset({"--no-sync", "--quiet", "-q", "--frozen", "--offline", "--locked"})
_PASSTHROUGH_WRAPPERS = frozenset({"timeout", "time", "env", "nice", "command", "builtin"})


def _is_denied(resp: Response) -> bool:
    if not resp.stdout:
        return False
    try:
        parsed: object = json.loads(resp.stdout)
    except ValueError:
        return "deny" in resp.stdout
    return isinstance(parsed, dict) and cast(dict[str, object], parsed).get("decision") == "deny"


def _is_read_only_git(args: tuple[str, ...]) -> bool:
    sub, rest, _ = _guards()._git_command(args)  # pyright: ignore[reportPrivateUsage]
    if sub not in _READ_ONLY_GIT_SUBCOMMANDS:
        return False
    if sub in ("diff", "log", "show") and any(
        t == "--output"
        or t.startswith("--output=")
        or (sub in ("diff", "show") and (t == "-o" or (t.startswith("-o") and len(t) > 2)))
        for t in rest
    ):
        return False
    if sub == "branch":
        list_mode = False
        for tok in rest:
            if tok in _GIT_BRANCH_MUTATING_FLAGS or tok.startswith(
                ("--set-upstream-to=", "--delete=", "--move=", "--copy=")
            ):
                return False
            if tok in _GIT_BRANCH_LIST_FLAGS or tok.startswith(
                ("--contains=", "--no-contains=", "--merged=", "--no-merged=", "--points-at=")
            ):
                list_mode = True
        if not list_mode and any(not t.startswith("-") for t in rest):
            return False
    return True


def _is_read_only_ruff(args: tuple[str, ...]) -> bool:
    if not args:
        return True
    sub = args[0].lower()
    rest = args[1:]
    if sub == "format":
        return "--check" in rest or "--diff" in rest
    if sub in ("check", "rule", "linter", "version") or sub.startswith("-"):
        return not any(t in _RUFF_MUTATION_FLAGS or t.startswith("--fix=") for t in args)
    return False


def _is_verification_script(script: str, script_args: tuple[str, ...]) -> bool:
    name = Path(script.replace("\\", "/")).name.lower()
    is_check_script = name in _VERIFY_SCRIPT_NAMES or (
        name.startswith("check_") and name.endswith(".py")
    )
    if not is_check_script:
        return False
    return not any(
        t.lower() in _SCRIPT_MUTATION_FLAGS or t.lower().startswith(("--update=", "--fix="))
        for t in script_args
    )


def _is_read_only_python(args: tuple[str, ...]) -> bool:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "-c" or tok.startswith("-c"):
            return False
        if tok == "-m":
            if idx + 1 >= len(args):
                return False
            module = args[idx + 1].lower()
            if module not in ("pytest", "ruff", "pyright"):
                return False
            return _is_read_only_command(module, args[idx + 2 :])
        if tok in _PYTHON_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return _is_verification_script(tok, args[idx + 1 :])
    return False


def _is_read_only_uv(args: tuple[str, ...]) -> bool:
    if not args or args[0] != "run":
        return False
    idx = 1
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            idx += 1
            break
        if tok in _UV_RUN_SKIP_FLAGS:
            idx += 1
            continue
        if tok.startswith("-"):
            return False
        break
    if idx >= len(args):
        return False
    inner_verb = Path(args[idx].replace("\\", "/")).name.lower()
    return _is_read_only_command(inner_verb, args[idx + 1 :])


def _is_read_only_command(verb: str, args: tuple[str, ...]) -> bool:
    if not verb:
        return False
    if verb in ("git", "git.exe"):
        return _is_read_only_git(args)
    if verb in ("ruff", "ruff.exe"):
        return _is_read_only_ruff(args)
    if verb in ("pyright", "pyright.exe"):
        return "--createstub" not in args
    if verb in _READ_ONLY_SHELL_VERBS or (
        verb.endswith(".exe") and verb[:-4] in _READ_ONLY_SHELL_VERBS
    ):
        return True
    if verb in _PYTHON_EXECUTABLES or re.fullmatch(r"python3?(?:\.\d+)*(?:\.exe)?", verb):
        return _is_read_only_python(args)
    if verb in ("uv", "uv.exe"):
        return _is_read_only_uv(args)
    return False


def _shell_can_mutate(command: str) -> bool:
    """Return True unless every parsed segment is strictly read-only without redirections."""
    guards_mod = _guards()
    segments = guards_mod._parse_commands(command)  # pyright: ignore[reportPrivateUsage]
    if not segments:
        return True
    for seg in segments:
        if seg.redirections:
            return True
        verb, args = guards_mod._command_verb(seg.tokens)  # pyright: ignore[reportPrivateUsage]
        if not verb:
            return True
        if verb in _PASSTHROUGH_WRAPPERS and (
            guards_mod._unwrap_wrapper(seg) is not None  # pyright: ignore[reportPrivateUsage]
        ):
            if verb == "time" and any(
                t == "-o" or t == "--output" or t.startswith(("-o", "--output=")) for t in args
            ):
                return True
            continue
        if not _is_read_only_command(verb, args):
            return True
    return False


def _event_can_mutate(event: Event) -> bool:
    if event.kind == "write":
        return True
    if event.kind == "shell":
        return _shell_can_mutate(event.command)
    return False


def _read_count(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0


def _write_count(path: Path, count: int) -> None:
    if count == 0:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(count), encoding="utf-8")


def default_tamper_notice(root: Path | None = None) -> str | None:
    """Warn when `harness/core.toml` or `scripts/harness/*.py` drift."""
    target = REPO_ROOT if root is None else root
    try:
        import check_tamper
    except Exception as exc:
        return (
            "Harness: the tamper baseline could not be checked "
            f"(check_tamper.py failed to import: {type(exc).__name__}: {exc})."
        )
    try:
        if not check_tamper.should_enforce_in_repo(target):
            return None
        return check_tamper.notice(target)
    except Exception as exc:
        return f"Harness: the tamper baseline check failed ({type(exc).__name__}: {exc})."


_DEFAULT_TAMPER_NOTICE = default_tamper_notice


def default_has_changes(root: Path | None = None) -> bool:
    """Return True when the git tree has uncommitted changes, or True on errors."""
    target = REPO_ROOT if root is None else root
    try:
        # Bandit B603, B607: fixed git argv list without shell.
        completed = subprocess.run(  # nosec B603 B607
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(target),
                "status",
                "--porcelain",
                "--untracked-files=normal",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if completed.returncode != 0:
        return True
    return bool(completed.stdout.strip())


def handle_stop(
    event: Event,
    verify_fn: VerifyFn,
    state_dir: Path,
    tamper_fn: NoticeFn = default_tamper_notice,
    has_changes_fn: HasChangesFn = default_has_changes,
    session_mutated: bool = True,
) -> Response:
    counter = _counter_file(state_dir, event.session_id)
    tamper_reason = tamper_fn()
    if tamper_reason:
        _write_count(counter, 0)
        return Response(
            0, json.dumps({"decision": "stop", "reason": tamper_reason}), stderr=tamper_reason
        )
    if event.termination_reason in TERMINAL_REASONS:
        _write_count(counter, 0)
        return Response(0, json.dumps({"decision": "stop"}))
    if not event.fully_idle:
        return Response(0, json.dumps({"decision": "stop"}))
    if not session_mutated:
        _write_count(counter, 0)
        return Response(0, json.dumps({"decision": "stop"}))
    if not has_changes_fn():
        _write_count(counter, 0)
        return Response(0, json.dumps({"decision": "stop"}))

    count = _read_count(counter)
    ok, report = verify_fn()
    if ok:
        _write_count(counter, 0)
        if event.session_id:
            _clear_flag(_flag_file(state_dir, "mutated", event.session_id))
        return Response(0, json.dumps({"decision": "stop"}))

    max_attempts = 1 if report.startswith("HARNESS CONFIG INVALID:") else MAX_CONTINUATIONS
    count += 1
    if count > max_attempts:
        # Keep count above cap until verify passes so IDE runs never restart the cycle forever.
        _write_count(counter, count)
        message = (
            f"Harness: `verify --fast` still fails; gave up after {max_attempts} automatic "
            f"attempts. Report the failure to the human instead of claiming done.\n{report}"
        )
        return Response(0, json.dumps({"decision": "stop", "reason": message}), message)

    _write_count(counter, count)
    reason = (
        f"The harness fast gate failed after your changes (automatic attempt {count}/"
        f"{max_attempts}). Fix the cause shown below before finishing; do not weaken gates "
        f"or tests.\n{report}"
    )
    return Response(0, json.dumps({"decision": "continue", "reason": reason}))


def handle_post(_event: Event) -> Response:
    return Response(0, "{}")


def handle_invocation(_event: Event) -> Response:
    return Response(0, "{}")


def _controls_notice(cfg: config.HarnessConfig) -> str | None:
    """Warn when gates or guards required by `[controls]` are missing (check_controls.py)."""
    try:
        import check_controls
    except Exception as exc:  # a missing or broken auditor must never crash SessionStart
        return (
            "Harness: the controls baseline could not be checked "
            f"(check_controls.py failed to import: {type(exc).__name__}: {exc})."
        )
    try:
        guards_mod = _guards()
        problems = check_controls.check(
            cfg, [g.__name__ for g in (*guards_mod.ALL, *guards_mod.CONFIRM)]
        )
    except Exception as exc:
        return f"Harness: the controls baseline check failed ({type(exc).__name__}: {exc})."
    if not problems:
        return None
    details = "\n".join(f"- {problem}" for problem in problems)
    return (
        "Harness controls baseline is not intact; restore it or record the removal in an ADR "
        f"under docs/adr/:\n{details}"
    )


def default_stale_worktree_notice(root: Path | None = None) -> str | None:
    """Warn offline when a feature branch/worktree lags behind the local `origin/main` ref."""
    target = REPO_ROOT if root is None else root
    try:
        # Bandit B603, B607: fixed git argv list without shell.
        branch_proc = subprocess.run(  # nosec B603 B607
            ["git", "-c", "core.fsmonitor=false", "-C", str(target), "branch", "--show-current"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if branch_proc.returncode != 0:
        return None
    branch = branch_proc.stdout.strip()
    if not branch or branch in ("main", "master"):
        return None
    try:
        # Bandit B603, B607: fixed git argv list without shell.
        behind_proc = subprocess.run(  # nosec B603 B607
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(target),
                "rev-list",
                "--count",
                "HEAD..origin/main",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if behind_proc.returncode != 0:
        return None
    try:
        behind = int(behind_proc.stdout.strip() or 0)
    except ValueError:
        return None
    if behind <= 0:
        return None
    return (
        f"Harness notice: current branch `{branch}` is {behind} commit(s) behind local "
        "`origin/main`; sync/rebase before opening a PR."
    )


def _config_root_for(target: Path) -> Path:
    if target.parent.name == ".harness" and target.name == "config.toml":
        return target.parent.parent
    return target.parent


def default_config_notice(config_path: Path | None = None, root: Path | None = None) -> str | None:
    if root is not None:
        resolved_root = root
        target = config.resolve_config_path(resolved_root, config_path)
    elif config_path is not None:
        target = config_path
        resolved_root = _config_root_for(target)
    else:
        resolved_root = REPO_ROOT
        target = config.resolve_config_path(resolved_root)
    active_layout = (
        config.DOTDIR_LAYOUT
        if (target.parent.name == ".harness" and target.name == "config.toml")
        else config.detect_layout(resolved_root)
    )
    cfg_label = active_layout.config_rel.as_posix()
    cli_label = (active_layout.runtime_rel / "cli.py").as_posix()
    tamper_msg = default_tamper_notice(resolved_root)
    stale_msg = default_stale_worktree_notice(resolved_root)
    if not target.is_file():
        missing = (
            f"Harness: `{cfg_label}` not found in this repository. Run `python {cli_label} init`."
        )
        notices = [msg for msg in (missing, tamper_msg, stale_msg) if msg]
        return "\n\n".join(notices)
    try:
        cfg = config.load(target)
    except ConfigError as exc:
        invalid = f"Harness config invalid (`{cfg_label}`): {exc}"
        notices = [msg for msg in (invalid, tamper_msg, stale_msg) if msg]
        return "\n\n".join(notices)
    controls_msg = _controls_notice(cfg)
    notices = [msg for msg in (controls_msg, tamper_msg, stale_msg) if msg]
    return "\n\n".join(notices) or None


def handle_session_start(_event: Event, notice_fn: NoticeFn = default_config_notice) -> Response:
    message = notice_fn()
    if not message:
        return Response(0, "{}")
    body = {"injectSteps": [{"systemMessage": {"systemMessage": message}}]}
    return Response(0, json.dumps(body))


def run(
    agent: str,
    event_name: str,
    raw: str,
    guards_seq: Sequence[Guard] | None = None,
    *,
    confirm_guards_seq: Sequence[Guard] | None = None,
    verify_fn: VerifyFn = fast_verify,
    state_dir: Path = STATE_DIR,
    notice_fn: NoticeFn = default_config_notice,
    tamper_fn: NoticeFn = default_tamper_notice,
    has_changes_fn: HasChangesFn = default_has_changes,
) -> Response:
    try:
        event = payload.parse(agent, event_name, raw)
    except RecursionError:
        exc = PayloadError("payload is nested too deeply to inspect")
        if event_name == "pre":
            return block(f"BLOCKED: harness could not read the hook payload ({exc}).")
        return Response(1, stderr=f"WARNING: harness hook skipped ({exc}).")
    except PayloadError as exc:
        if event_name == "pre":
            return block(
                f"BLOCKED: harness could not read the hook payload ({exc}). {UNREADABLE_HINT}"
            )
        return Response(1, stderr=f"WARNING: harness hook skipped ({exc}).")

    if event.event == "post":
        try:
            cli.clear_integrity_snapshot(event.session_id)
        except OSError as exc:
            return Response(
                1, stderr=f"WARNING: harness could not clear its integrity journal ({exc})."
            )
        return handle_post(event)
    if event.event == "pre":
        guards_mod = _guards()
        active_guards = cast(Sequence[Guard], guards_mod.ALL) if guards_seq is None else guards_seq
        effective_confirm = (
            cast(Sequence[Guard], guards_mod.CONFIRM)
            if confirm_guards_seq is None
            else confirm_guards_seq
        )
        resp = handle_pre(event, active_guards, effective_confirm)
        if event.session_id and not _is_denied(resp) and _event_can_mutate(event):
            _touch_flag(_flag_file(state_dir, "mutated", event.session_id))
        return resp
    if event.event == "stop":
        effective_has_changes = has_changes_fn
        if has_changes_fn is default_has_changes and event.cwd and Path(event.cwd).is_dir():
            changes_root = Path(event.cwd)

            def effective_has_changes() -> bool:
                return default_has_changes(changes_root)

        resolved_stop_root: list[Path] = []

        def _get_stop_root() -> Path:
            if not resolved_stop_root:
                resolved_stop_root.append(resolve_stop_root(event.cwd, REPO_ROOT))
            return resolved_stop_root[0]

        effective_verify = verify_fn
        effective_tamper = tamper_fn
        if verify_fn is _DEFAULT_FAST_VERIFY:

            def effective_verify() -> tuple[bool, str]:
                if fast_verify is _DEFAULT_FAST_VERIFY:
                    return fast_verify(_get_stop_root(), state_dir=state_dir)
                return fast_verify(_get_stop_root())

        if tamper_fn is _DEFAULT_TAMPER_NOTICE:

            def effective_tamper() -> str | None:
                return default_tamper_notice(_get_stop_root())

        session_mutated = True
        if event.session_id:
            active_flag = _flag_file(state_dir, "active", event.session_id)
            mutated_flag = _flag_file(state_dir, "mutated", event.session_id)
            counter = _counter_file(state_dir, event.session_id)
            if active_flag.is_file() and not mutated_flag.is_file() and _read_count(counter) == 0:
                session_mutated = False

        return handle_stop(
            event,
            effective_verify,
            state_dir,
            effective_tamper,
            effective_has_changes,
            session_mutated=session_mutated,
        )
    if event.event in ("pre-invocation", "post-invocation"):
        return handle_invocation(event)
    if event.session_id:
        _touch_flag(_flag_file(state_dir, "active", event.session_id))
        if _read_count(_counter_file(state_dir, event.session_id)) == 0:
            _clear_flag(_flag_file(state_dir, "mutated", event.session_id))
    return handle_session_start(event, notice_fn)


def parse_args(argv: Sequence[str]) -> tuple[str, str]:
    """Manual parsing on purpose: argparse exits with 2 on usage errors."""
    args = list(argv)
    event = args[0] if args else ""
    agent = ""
    if "--agent" in args:
        index = args.index("--agent")
        agent = args[index + 1] if index + 1 < len(args) else ""
    return event, agent


def _escape_unencodable_output() -> None:
    """Hook output may hold characters a legacy Windows code page cannot encode: escape them."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(errors="backslashreplace")


def main(argv: Sequence[str] | None = None) -> int:
    _escape_unencodable_output()
    event, agent = parse_args(sys.argv[1:] if argv is None else argv)
    raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
    response = run(agent, event, raw)
    if response.stdout:
        sys.stdout.write(response.stdout + "\n")
    if response.stderr:
        sys.stderr.write(response.stderr + "\n")
    return response.code


if __name__ == "__main__":
    sys.exit(main())
