"""Tests for the unified stdlib secret scanner (scripts/harness/check_secrets.py).

Fake secrets are built at runtime so this file never trips the scanner itself.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import check_secrets
import pytest
from config import SecretPattern
from config_fixtures import write_core

AWS_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
GITHUB_TOKEN = "ghp" + "_" + "a" * 36
PRIVATE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
URL_WITH_PASSWORD = "post" + "gres" + "://user:" + "hunter2" + "@db.example.com/app"
ASSIGNMENT = "api_key = '" + "x" * 20 + "'"
GCP_API_KEY = "AIza" + "0123456789abcdef" + "0123456789abcdefXYZ"
GCP_OAUTH = "1//0" + "A" * 24
OPENAI_LIKE = "sk-" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0iL"
SLACK_LIKE = "xoxb-" + "1234567890-abcdef"
DATABRICKS_LIKE = "dapi" + "0123456789abcdef" * 2
AZURE_SAS = "https://acct.blob.core.windows.net/c/b?" + "sv=2022&sig=" + "A1b2C3d4E5f6G7h8I9j0"
CONN_STR = "Server=db;Database=app;Pwd=" + "Sup3rS3cret!" + ";Encrypt=True;"


def make_sa_json() -> str:
    payload = {
        "type": "service_" + "account",
        "project_id": "demo",
        "private_key": PRIVATE_KEY + "\\nABC\\n",
    }
    return json.dumps(payload, indent=2)


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        (f"key = {AWS_KEY}", "aws-access-key-id"),
        (PRIVATE_KEY, "private-key-block"),
        (f"token: {GITHUB_TOKEN}", "github-token"),
        (URL_WITH_PASSWORD, "password-in-url"),
        (ASSIGNMENT, "generic-secret-assignment"),
        (f"k = '{GCP_API_KEY}'", "gcp-api-key"),
        (f"rt = '{GCP_OAUTH}'", "gcp-oauth-refresh-token"),
        (f"k = '{OPENAI_LIKE}'", "provider-token"),
        (f"k = '{SLACK_LIKE}'", "provider-token"),
        (f"k = '{DATABRICKS_LIKE}'", "provider-token"),
        (f"url = '{AZURE_SAS}'", "azure-sas-token"),
        (f"cs = '{CONN_STR}'", "connection-string-credential"),
    ],
)
def test_scan_text_detects_builtin_patterns(line: str, rule: str) -> None:
    findings = check_secrets.scan_text(f"first line\n{line}\n", "a.py")

    assert [(f.line, f.rule) for f in findings] == [(2, rule)]


def test_scan_text_detects_unquoted_assignment_only_in_config_or_shell() -> None:
    content = "export API_KEY=" + "super_secret_token_99\n"

    assert [f.rule for f in check_secrets.scan_text(content, ".env")] == [
        "unquoted-secret-assignment"
    ]
    assert [f.rule for f in check_secrets.scan_text(content, "deploy.sh")] == [
        "unquoted-secret-assignment"
    ]
    assert check_secrets.scan_text("API_KEY=" + "super_secret_token_99\n", "app.py") == []


def test_scan_text_ignores_syntactic_placeholders_and_safe_values() -> None:
    text = (
        "password = os.environ['DB_PASSWORD']\n"
        "url = 'https://example.com/a@b'\n"
        "token = '${API_TOKEN_VALUE}'\n"
        "secret_key = '<your-secret-value>'\n"
        "custom = 'known-test-fixture-value'\n"
    )
    findings = check_secrets.scan_text(
        text,
        "cfg.env",
        safe_values=("known-test-fixture-value",),
    )

    assert findings == []


def test_scan_text_uses_config_safe_values_over_assignment() -> None:
    text = "api" + "_key = 'intentional_placeholder_value'\n"

    assert (
        check_secrets.scan_text(text, "a.py", safe_values=("intentional_placeholder_value",)) == []
    )
    assert [f.rule for f in check_secrets.scan_text(text, "a.py")] == ["generic-secret-assignment"]


def test_scan_text_multiline_sa_json_respects_line_scoped_allow_only() -> None:
    sa = make_sa_json()
    text_with_unrelated_allow = f"# ok {check_secrets.ALLOW_MARKER}\n{sa}\n"

    findings = check_secrets.scan_text(text_with_unrelated_allow, "creds.json")

    assert any(f.rule == "gcp-service-account-json" for f in findings)

    allowed_sa = sa.replace(
        '"service_account",', f'"service_account",  // {check_secrets.ALLOW_MARKER}'
    )
    allowed_sa = allowed_sa.replace(PRIVATE_KEY, f"{PRIVATE_KEY} {check_secrets.ALLOW_MARKER}")
    assert check_secrets.scan_text(allowed_sa, "creds.json") == []


def test_scan_text_ignores_allow_marker() -> None:
    text = f"key = {AWS_KEY}  # {check_secrets.ALLOW_MARKER}\n"

    assert check_secrets.scan_text(text, "a.py") == []


def test_scan_text_uses_extra_patterns() -> None:
    extra = (SecretPattern("demo-token", re.compile(r"demo_[0-9]{8}")),)

    findings = check_secrets.scan_text("x = demo_" + "12345678", "a.py", extra)

    assert [f.rule for f in findings] == ["demo-token"]


def make_repo(tmp_path: Path, gitignore: str = "") -> Path:
    (tmp_path / ".gitignore").write_text(gitignore, encoding="utf-8")
    return tmp_path


def test_scan_files_flags_sensitive_file_not_gitignored(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / ".env").write_text("A=1\n", encoding="utf-8")

    findings = check_secrets.scan_files([root / ".env"], root)

    assert [(f.path, f.rule) for f in findings] == [(".env", "sensitive-file-not-gitignored")]


@pytest.mark.parametrize("name", [".env", "server.pem", "id.key", "prod.tfstate"])
def test_scan_files_accepts_gitignored_sensitive_file(tmp_path: Path, name: str) -> None:
    root = make_repo(tmp_path, ".env\n*.pem\n*.key\n*.tfstate\n")
    (root / name).write_text("A=1\n", encoding="utf-8")

    assert check_secrets.scan_files([root / name], root) == []


def test_env_example_and_env_test_are_never_sensitive(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    (root / ".env.test").write_text("API_KEY=\n", encoding="utf-8")

    assert check_secrets.scan_files([root / ".env.example", root / ".env.test"], root) == []


def test_exempt_paths_are_skipped(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "docs").mkdir()
    (root / "docs" / "notes.md").write_text(AWS_KEY, encoding="utf-8")

    findings = check_secrets.scan_files([root / "docs" / "notes.md"], root, exempt=("docs/",))

    assert findings == []


def test_binary_and_large_files_are_skipped(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    (root / "blob.bin").write_bytes(b"\x00\x01" + AWS_KEY.encode())
    (root / "big.txt").write_text(AWS_KEY + "x" * check_secrets.MAX_FILE_BYTES, encoding="utf-8")

    assert check_secrets.scan_files([root / "blob.bin", root / "big.txt"], root) == []


def test_iter_repo_files_skips_excluded_dirs(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "x.py").write_text("x", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "y.py").write_text("y", encoding="utf-8")

    names = {p.name for p in check_secrets.iter_repo_files(tmp_path)}

    assert names == {"y.py"}


def test_main_expands_directory_argument_recursively(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    sub = root / "nested" / "sub"
    sub.mkdir(parents=True)
    (sub / "leak.py").write_text(f"k = '{AWS_KEY}'\n", encoding="utf-8")

    code = check_secrets.main(
        [str(root / "nested")], root=root, config_path=tmp_path / "missing.toml"
    )

    assert code == 1


def test_main_reports_findings_with_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_repo(tmp_path)
    (root / "a.py").write_text(f"k = '{AWS_KEY}'\n", encoding="utf-8")

    code = check_secrets.main([], root=root, config_path=tmp_path / "missing.toml")

    out = capsys.readouterr().out
    assert code == 1
    assert "SECRET SCAN FAILED: 1 finding(s)" in out
    assert "a.py:1: [aws-access-key-id]" in out
    assert "--- fix hint ---" in out


def test_main_clean_repo_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_repo(tmp_path)
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")

    assert check_secrets.main([], root=root, config_path=tmp_path / "missing.toml") == 0
    assert "SECRET SCAN PASSED" in capsys.readouterr().out


SAFE_VALUE = "s3cret_allowed_" + "value"


def write_secret_settings(root: Path) -> Path:
    write_core(root)
    cfg = root / "harness.toml"
    cfg.write_text(
        '[secrets]\nextra_patterns = [{ name = "demo", regex = "demo_[0-9]{8}" }]\n'
        f'safe_values = ["{SAFE_VALUE}"]\n',
        encoding="utf-8",
    )
    return cfg


def test_main_uses_extra_patterns_from_harness_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_repo(tmp_path)
    cfg = write_secret_settings(root)
    (root / "a.py").write_text("x = demo_" + "12345678\n", encoding="utf-8")

    code = check_secrets.main([str(root / "a.py")], root=root, config_path=cfg)

    out = capsys.readouterr().out
    assert code == 1
    assert "HARNESS CONFIG INVALID" not in out
    assert "a.py:1: [demo]" in out


def test_main_uses_safe_values_from_harness_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_repo(tmp_path)
    cfg = write_secret_settings(root)
    (root / "a.py").write_text(f'api_key = "{SAFE_VALUE}"\n', encoding="utf-8")

    without_settings = check_secrets.scan_text(f'api_key = "{SAFE_VALUE}"\n', "a.py")
    code = check_secrets.main([str(root / "a.py")], root=root, config_path=cfg)

    assert [f.rule for f in without_settings] == ["generic-secret-assignment"]
    assert code == 0
    assert "SECRET SCAN PASSED" in capsys.readouterr().out


def test_scan_files_skips_gitignored_paths(tmp_path: Path) -> None:
    root = make_repo(tmp_path, "*.local.json\n.work/\n/build/\n!keep.local.json\n")
    leak = f"k = '{AWS_KEY}'\n"
    for relative in ("settings.local.json", ".work/a.py", "build/b.py", "keep.local.json"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(leak, encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "build").mkdir()
    (root / "src" / "build" / "c.py").write_text(leak, encoding="utf-8")

    files = list(check_secrets.iter_repo_files(root))

    findings = check_secrets.scan_files(files, root, tracked=lambda _root: frozenset())

    assert sorted(f.path for f in findings) == ["keep.local.json", "src/build/c.py"]


def test_tracked_files_are_scanned_even_when_gitignored(tmp_path: Path) -> None:
    """git never ignores a tracked file, so a `.gitignore` line cannot hide it from the gate."""
    root = make_repo(tmp_path, "tracked_secret.py\n.env\n")
    (root / "tracked_secret.py").write_text(f"k = '{AWS_KEY}'\n", encoding="utf-8")
    (root / ".env").write_text("A=1\n", encoding="utf-8")
    files = [root / "tracked_secret.py", root / ".env"]

    tracked = frozenset({"tracked_secret.py", ".env"})
    findings = check_secrets.scan_files(files, root, tracked=lambda _root: tracked)

    assert [(f.path, f.rule) for f in findings] == [
        ("tracked_secret.py", "aws-access-key-id"),
        (".env", "sensitive-file-tracked"),
    ]


def test_ignored_files_are_scanned_when_git_cannot_tell_what_is_tracked(tmp_path: Path) -> None:
    root = make_repo(tmp_path, "*.local.json\n")
    (root / "a.local.json").write_text(f"k = '{AWS_KEY}'\n", encoding="utf-8")

    findings = check_secrets.scan_files([root / "a.local.json"], root, tracked=lambda _root: None)

    assert [f.path for f in findings] == ["a.local.json"]


@pytest.mark.parametrize(
    ("rel", "rules", "ignored"),
    [
        ("docs/x.html", ["docs/*.html"], True),
        ("docs/sub/x.html", ["docs/*.html"], False),
        ("docs/sub/x.html", ["docs/**/*.html"], True),
        ("a/b/c.log", ["**/c.log"], True),
        ("build/x.py", ["/build/"], True),
        ("src/build/x.py", ["/build/"], False),
        ("src/build/x.py", ["build/"], True),
        ("keep.local.json", ["*.local.json", "!keep.local.json"], False),
        ("cache/keep.txt", ["cache/", "!cache/keep.txt"], True),
    ],
)
def test_gitignore_matching_follows_git_semantics(
    rel: str, rules: list[str], ignored: bool
) -> None:
    assert check_secrets.is_ignored(rel, rules) is ignored


def test_git_tracked_files_parses_nul_separated_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()

    def fake_run(
        args: list[str], *, capture_output: bool, timeout: float, check: bool
    ) -> subprocess.CompletedProcess[bytes]:
        assert capture_output is True
        assert check is False
        assert timeout > 0
        return subprocess.CompletedProcess(args, 0, stdout=b"README.md\0src/app.py\0", stderr=b"")

    monkeypatch.setattr(check_secrets.subprocess, "run", fake_run)

    tracked = check_secrets.git_tracked_files(tmp_path)

    assert tracked == frozenset({"README.md", "src/app.py"})


@pytest.mark.parametrize("outcome", ["nonzero", "oserror", "timeout"])
def test_git_tracked_files_returns_none_on_git_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    (tmp_path / ".git").mkdir()

    def fake_run(
        args: list[str], *, capture_output: bool, timeout: float, check: bool
    ) -> subprocess.CompletedProcess[bytes]:
        if outcome == "oserror":
            raise OSError("git missing")
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.CompletedProcess(args, 128, stdout=b"", stderr=b"fatal")

    monkeypatch.setattr(check_secrets.subprocess, "run", fake_run)

    assert check_secrets.git_tracked_files(tmp_path) is None


def test_git_tracked_files_is_unknown_outside_a_repository(tmp_path: Path) -> None:
    assert check_secrets.git_tracked_files(tmp_path) is None


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=60)


def test_candidate_files_equals_git_listing_on_disk(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    make_repo(tmp_path, "ignored/\n")
    for rel in ("tracked.py", "gone.py", "new.py", "ignored/local.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    git(tmp_path, "add", "tracked.py", "gone.py")
    (tmp_path / "gone.py").unlink()

    candidates = check_secrets.candidate_files(tmp_path)

    assert candidates is not None
    assert all(isinstance(path, Path) for path in candidates)
    assert sorted(check_secrets.relative(path, tmp_path) for path in candidates) == [
        ".gitignore",
        "new.py",
        "tracked.py",
    ]


def test_candidate_files_uses_fixed_argv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(check_secrets.subprocess, "run", fake_run)

    check_secrets.candidate_files(tmp_path)

    [(args, kwargs)] = calls
    assert args == [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.quotePath=false",
        "-C",
        str(tmp_path),
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "-t",
    ]
    assert kwargs["timeout"] == check_secrets.GIT_TIMEOUT
    assert kwargs.get("shell", False) is False


def test_git_tracked_files_disables_fsmonitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # D18 applies to every git call of the scanners, not only the candidate listing.
    (tmp_path / ".git").mkdir()
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(check_secrets.subprocess, "run", fake_run)

    check_secrets.git_tracked_files(tmp_path)

    [args] = calls
    assert args[:3] == ["git", "-c", "core.fsmonitor=false"]


def test_tracked_env_still_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    git(tmp_path, "init", "-q")
    make_repo(tmp_path, ".env\n")
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    git(tmp_path, "add", "-f", ".env")

    code = check_secrets.main([], root=tmp_path, config_path=tmp_path / "missing.toml")

    assert code == 1
    assert "  .env: [sensitive-file-tracked]" in capsys.readouterr().out


def test_scan_text_multiline_allow_marker_only_counts_on_the_first_line() -> None:
    sa = make_sa_json()
    marked_last = sa.replace(PRIVATE_KEY, f"{PRIVATE_KEY} {check_secrets.ALLOW_MARKER}")

    findings = check_secrets.scan_text(marked_last, "creds.json")

    assert [f.rule for f in findings] == ["gcp-service-account-json"]


def test_repository_is_clean() -> None:
    assert check_secrets.main([]) == 0


def test_parse_diff_added_lines_and_scan_diff_text() -> None:
    diff = (
        "diff --git a/src/app.py b/src/app.py\n"
        "index 111..222 100644\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -10,0 +11,2 @@ def fn():\n"
        "+clean = 1\n"
        f"+leaked = '{AWS_KEY}'\n"
        "diff --git a/.env b/.env\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/.env\n"
        "@@ -0,0 +1 @@\n"
        "+FOO=bar\n"
        "diff --git a/docs/ignored.md b/docs/ignored.md\n"
        "--- a/docs/ignored.md\n"
        "+++ b/docs/ignored.md\n"
        "@@ -1,0 +1 @@\n"
        f"+{AWS_KEY}\n"
    )
    findings = check_secrets.scan_diff_text(diff, exempt=("docs/",))

    assert [(f.path, f.line, f.rule) for f in findings] == [
        ("src/app.py", 12, "aws-access-key-id"),
        (".env", 0, "sensitive-file-in-diff"),
    ]


def test_main_diff_ignores_legacy_committed_secret_and_catches_new_diff_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "Tester")

    legacy = tmp_path / "legacy.py"
    legacy.write_text(f"LEGACY = '{AWS_KEY}'\n", encoding="utf-8")
    git(tmp_path, "add", "legacy.py")
    git(tmp_path, "commit", "-q", "-m", "initial")

    # Unmodified legacy secret is not flagged in --diff mode.
    (tmp_path / "clean.py").write_text("x = 42\n", encoding="utf-8")
    git(tmp_path, "add", "clean.py")
    assert check_secrets.main(["--diff", "--base", "HEAD", "--repo-root", str(tmp_path)]) == 0
    assert "SECRET SCAN PASSED" in capsys.readouterr().out

    # Adding a secret in the working diff is caught.
    (tmp_path / "new.py").write_text(f"NEW_KEY = '{AWS_KEY}'\n", encoding="utf-8")
    git(tmp_path, "add", "new.py")
    assert check_secrets.main(["--diff", "--base", "HEAD", "--repo-root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "new.py:1: [aws-access-key-id]" in out


ADVERSARIAL_UNITS = [
    "a_",
    "a.",
    "a-",
    "a:",
    "a=",
    "a://",
    "a:a@",
    '"a',
    "password=",
    "sk-",
    "xoxb-",
    "Bearer ",
    "Bearer a",
    '"type":"service_' + 'account",',
    '"type":"service_' + 'account","private_key":',
]


MAX_SCAN_SECONDS = 2.0
MAX_GROWTH = 3.0
ATTEMPTS = 5


def _scan_seconds(unit: str, size: int) -> float:
    line = unit * (size // len(unit))
    started = time.perf_counter()
    check_secrets.scan_text(line, "a.py")
    return time.perf_counter() - started


@pytest.mark.parametrize("unit", ADVERSARIAL_UNITS)
def test_builtin_rules_are_linear_on_adversarial_lines(unit: str) -> None:
    # Early exit: the first measurement within the limit proves it; retries only absorb load.
    best_200k = min(_first_under(lambda: _scan_seconds(unit, 200_000), MAX_SCAN_SECONDS))
    ratios: list[float] = []
    for _ in range(ATTEMPTS):
        t_100k = _scan_seconds(unit, 100_000)
        ratios.append(_scan_seconds(unit, 200_000) / max(t_100k, 0.005))
        if ratios[-1] <= MAX_GROWTH:
            break

    assert best_200k < MAX_SCAN_SECONDS
    assert ratios[-1] <= MAX_GROWTH


YAML_ADVERSARIAL_UNITS = ["a_", "- password: ", "export password="]


@pytest.mark.parametrize("unit", YAML_ADVERSARIAL_UNITS)
def test_unquoted_assignment_rule_is_linear_on_adversarial_yaml_lines(unit: str) -> None:
    def seconds(size: int) -> float:
        line = unit * (size // len(unit))
        started = time.perf_counter()
        check_secrets.scan_text(line, "c.yml")
        return time.perf_counter() - started

    best_200k = min(_first_under(lambda: seconds(200_000), MAX_SCAN_SECONDS))
    ratios: list[float] = []
    for _ in range(ATTEMPTS):
        ratios.append(seconds(200_000) / max(seconds(100_000), 0.005))
        if ratios[-1] <= MAX_GROWTH:
            break

    assert best_200k < MAX_SCAN_SECONDS
    assert ratios[-1] <= MAX_GROWTH


def _first_under(measure: Callable[[], float], limit: float) -> list[float]:
    timings: list[float] = []
    for _ in range(ATTEMPTS):
        timings.append(measure())
        if timings[-1] < limit:
            break
    return timings


@pytest.mark.parametrize(
    ("tail", "rule"),
    [(AWS_KEY, "aws-access-key-id"), (f"api_key = '{'x' * 20}'", "generic-secret-assignment")],
)
def test_long_line_is_scanned_to_the_end(tail: str, rule: str) -> None:
    line = "# " + "z" * 200_000 + " " + tail

    findings = check_secrets.scan_text(line, "a.py")

    assert [f.rule for f in findings] == [rule]


BEARER_VALUE = "abcDEF1234" + "ghijKLMN5678"


@pytest.mark.parametrize(
    "line",
    [
        f'headers = {{"Authorization": "Bearer {BEARER_VALUE}"}}',
        f"Authorization: Bearer {BEARER_VALUE}",
        f'h = "Bearer {BEARER_VALUE}"',
    ],
)
def test_bearer_token_is_detected_in_header_dict_and_string(line: str) -> None:
    findings = check_secrets.scan_text(f"first\n{line}\n", "a.py")

    assert [(f.line, f.rule) for f in findings] == [(2, "bearer-token")]


@pytest.mark.parametrize(
    "line",
    [
        'h = f"Bearer {token}"',
        'h = "Bearer ${TOKEN}"',
        'h = "Bearer $TOKEN"',
        'h = "Bearer " + token',
        "Authorization: Bearer <token>",
        'h = "Bearer ' + "abcdefgh12" + 'abcde"',
        'h = "Bearer authentication_scheme"',
    ],
)
def test_bearer_token_ignores_interpolation_short_and_digitless_values(line: str) -> None:
    findings = check_secrets.scan_text(line, "a.py")

    assert "bearer-token" not in [f.rule for f in findings]


PW = "pass" + "word"
TOK = "to" + "ken"
APIK = "api" + "_key"
SECRET8 = "Zq8w" + "Lm2X"
SECRET12 = SECRET8 + "p9Rt"


def _rules(line: str, path: str = "a.py") -> list[str]:
    return [f.rule for f in check_secrets.scan_text(line, path)]


@pytest.mark.parametrize(
    "line",
    [
        "jdbc:mysql://user:$" + "abcDef123@host",
        "JDBC:MYSQL://user:" + "Sup3rS3cret@host",
    ],
)
def test_password_in_url_detects_dollar_lowercase_and_uppercase_scheme(line: str) -> None:
    assert _rules(line) == ["password-in-url"]


@pytest.mark.parametrize("password", ["$PASS", "${PASS}", "$(cmd)"])
def test_password_in_url_ignores_uppercase_variable_and_substitution(password: str) -> None:
    assert _rules("jdbc:mysql://user:" + password + "@host") == []


def test_unquoted_yaml_list_item_is_detected_only_where_unquoted_is_allowed() -> None:
    line = "  - " + PW + ": " + SECRET12

    assert _rules(line, "ci.yml") == ["unquoted-secret-assignment"]
    assert "unquoted-secret-assignment" not in _rules(line, "ci.py")


def test_escaped_quote_assignment_is_detected_in_notebook_json() -> None:
    bs = chr(92)
    line = bs + '"' + PW + bs + '": ' + bs + '"' + SECRET12 + bs + '"'

    assert _rules(line, "n.ipynb") == ["generic-secret-assignment"]


@pytest.mark.parametrize(
    "line",
    [
        '"' + PW + '": "' + SECRET8 + '"',
        "db_" + PW + ' = "' + SECRET8 + '"',
        "pwd = '" + "a/b/c/d/" + "'",
        "client_secret = '" + SECRET8 + "'",
        "clientsecret = '" + SECRET8 + "'",
        "passwd = '" + SECRET8 + "'",
        "senha = '" + SECRET8 + "'",
    ],
)
def test_password_family_min_length_8(line: str) -> None:
    assert _rules(line) == ["generic-secret-assignment"]


def test_token_field_still_requires_12() -> None:
    assert _rules(TOK + ' = "' + SECRET12[:11] + '"') == []
    assert _rules(TOK + ' = "' + SECRET12 + '"') == ["generic-secret-assignment"]


@pytest.mark.parametrize(
    "line",
    [
        PW + ' = "MY_SECRET_NAME"',
        PW + ' = "********"',
        PW + ' = "Placeholder"',
        PW + ' = "changeme"',
        PW + ' = "redacted"',
    ],
)
def test_generic_exclusions_are_not_reported(line: str) -> None:
    assert _rules(line) == []


def test_generic_exclusion_is_case_sensitive_for_variable_names() -> None:
    assert _rules(PW + ' = "my_secret_name"') == ["generic-secret-assignment"]


VAULT_KEY = "databricks_" + "moskit_key_name"
VAULT_PATTERNS = (re.compile("databricks_[a-z0-9_]+"),)


def test_safe_value_patterns_release_a_vault_key_name_by_fullmatch() -> None:
    line = "token = '" + VAULT_KEY + "'\n"

    assert _rules(line) == ["generic-secret-assignment"]
    assert check_secrets.scan_text(line, "a.py", safe_patterns=VAULT_PATTERNS) == []


def test_safe_value_patterns_do_not_release_a_longer_value() -> None:
    line = "token = '" + VAULT_KEY + "!'\n"

    findings = check_secrets.scan_text(line, "a.py", safe_patterns=VAULT_PATTERNS)

    assert [f.rule for f in findings] == ["generic-secret-assignment"]


def test_safe_value_patterns_never_release_a_provider_format_rule() -> None:
    line = "token = '" + GITHUB_TOKEN + "'\n"

    findings = check_secrets.scan_text(line, "a.py", safe_patterns=(re.compile(".*"),))

    assert [f.rule for f in findings] == ["github-token"]


def test_empty_safe_value_patterns_keep_the_same_findings() -> None:
    text = "token = '" + VAULT_KEY + "'\nk = " + AWS_KEY + "\n"

    assert check_secrets.scan_text(text, "a.py", safe_patterns=()) == check_secrets.scan_text(
        text, "a.py"
    )


def test_scan_diff_text_honors_safe_value_patterns() -> None:
    diff = (
        "diff --git a/src/app.py b/src/app.py\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -0,0 +1 @@\n"
        "+token = '" + VAULT_KEY + "'\n"
    )

    assert [f.rule for f in check_secrets.scan_diff_text(diff)] == ["generic-secret-assignment"]
    assert check_secrets.scan_diff_text(diff, safe_patterns=VAULT_PATTERNS) == []


def write_safe_pattern_settings(root: Path, entries: str) -> Path:
    write_core(root)
    cfg = root / "harness.toml"
    cfg.write_text("[secrets]\nsafe_value_patterns = " + entries + "\n", encoding="utf-8")
    return cfg


def test_main_honors_safe_value_patterns_from_harness_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_repo(tmp_path)
    cfg = write_safe_pattern_settings(root, '["databricks_[a-z0-9_]+"]')
    (root / "a.py").write_text("token = '" + VAULT_KEY + "'\n", encoding="utf-8")

    code = check_secrets.main([str(root / "a.py")], root=root, config_path=cfg)

    assert code == 0
    assert "SECRET SCAN PASSED" in capsys.readouterr().out


def test_main_fails_with_config_error_on_invalid_safe_value_pattern(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_repo(tmp_path)
    cfg = write_safe_pattern_settings(root, '["("]')

    code = check_secrets.main([], root=root, config_path=cfg)

    assert code == 1
    assert "HARNESS CONFIG INVALID" in capsys.readouterr().out


def test_generic_exclusions_are_anchored_on_the_closing_quote() -> None:
    assert _rules(PW + ' = "changeme123"') == ["generic-secret-assignment"]
    assert _rules(PW + ' = "redacted_9x"') == ["generic-secret-assignment"]


@pytest.mark.parametrize(
    ("line", "pattern", "rule"),
    [
        ('h = "Bearer ' + BEARER_VALUE + '"', "abcD[A-Za-z0-9]+", "bearer-token"),
        ("url = '" + AZURE_SAS + "'", "A1b2[A-Za-z0-9]+", "azure-sas-token"),
        (URL_WITH_PASSWORD, "hunt[a-z0-9]+", "password-in-url"),
        (
            "Server=db;User Id=app;Password=" + "hunter2" + "xyz9;",
            "hunt[a-z0-9]+",
            "connection-string-credential",
        ),
    ],
)
def test_safe_value_patterns_never_release_non_generic_value_rules(
    line: str, pattern: str, rule: str
) -> None:
    findings = check_secrets.scan_text(line, "a.py", safe_patterns=(re.compile(pattern),))

    assert [f.rule for f in findings] == [rule]


def test_safe_value_patterns_release_the_unquoted_assignment_too() -> None:
    line = "TOKEN=" + VAULT_KEY + "\n"

    assert _rules(line, "run.sh") == ["unquoted-secret-assignment"]
    assert check_secrets.scan_text(line, "run.sh", safe_patterns=VAULT_PATTERNS) == []


def test_plugin_copy_is_byte_identical() -> None:
    source = (check_secrets.REPO_ROOT / "scripts" / "harness" / "check_secrets.py").read_bytes()
    plugin = (check_secrets.REPO_ROOT / "plugin" / "scripts" / "check_secrets.py").read_bytes()

    assert plugin == source


def test_collect_git_inventory_runs_single_git_ls_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(tmp_path, "init", "-q")
    make_repo(tmp_path, ".env\ntracked_ignored.py\nignored_untracked.py\n")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "tracked_ignored.py").write_text(f"k = '{AWS_KEY}'\n", encoding="utf-8")
    (tmp_path / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "ignored_untracked.py").write_text(f"k = '{AWS_KEY}'\n", encoding="utf-8")
    git(tmp_path, "add", "-f", ".env", "tracked_ignored.py", "clean.py")

    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(list(args))
        return real_run(args, **kwargs)  # type: ignore[arg-type, return-value]  # spy delegates directly to subprocess.run

    monkeypatch.setattr(check_secrets.subprocess, "run", spy_run)

    code = check_secrets.main([], root=tmp_path, config_path=tmp_path / "missing.toml")
    out = capsys.readouterr().out

    assert code == 1
    assert len(calls) == 1
    [git_args] = calls
    assert "ls-files" in git_args
    assert "-t" in git_args
    assert "-z" in git_args
    assert "core.quotePath=false" in git_args
    assert "core.fsmonitor=false" in git_args
    assert ".env: [sensitive-file-tracked]" in out
    assert "tracked_ignored.py:1: [aws-access-key-id]" in out
    assert "ignored_untracked.py" not in out


def test_scan_files_memoizes_gitignore_and_preserves_tracked_sensitive_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules_text = "*.local.json\n!keep.local.json\nshared/ignored/\n!shared/ignored/keep.py\n.env\n"
    root = make_repo(tmp_path, rules_text)
    files_to_create = {
        "shared/sub/a.py": "x = 1\n",
        "shared/sub/b.py": "x = 2\n",
        "shared/sub/c.py": f"k = '{AWS_KEY}'\n",
        "shared/sub/d.local.json": f"k = '{AWS_KEY}'\n",
        "shared/ignored/keep.py": f"k = '{AWS_KEY}'\n",
        "keep.local.json": f"k = '{AWS_KEY}'\n",
        ".env": "A=1\n",
    }
    created: list[Path] = []
    for rel, content in files_to_create.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        created.append(target)

    rule_calls: list[tuple[str, bool]] = []
    real_rule_matches = check_secrets._rule_matches  # pyright: ignore[reportPrivateUsage]

    def spy_rule_matches(rule: str, candidate: str, is_dir: bool) -> bool | None:
        rule_calls.append((candidate, is_dir))
        return real_rule_matches(rule, candidate, is_dir)

    monkeypatch.setattr(check_secrets, "_rule_matches", spy_rule_matches)

    findings = check_secrets.scan_files(created, root, tracked=lambda _root: frozenset({".env"}))

    assert sorted((f.path, f.rule) for f in findings) == [
        (".env", "sensitive-file-tracked"),
        ("keep.local.json", "aws-access-key-id"),
        ("shared/sub/c.py", "aws-access-key-id"),
    ]
    num_rules = len(check_secrets.load_gitignore(root))
    assert rule_calls.count(("shared", True)) == num_rules
    assert rule_calls.count(("shared/sub", True)) == num_rules


def test_inventory_file_roundtrip_validation_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    make_repo(repo, "ignored.py\n")
    (repo / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    (repo / "ignored.py").write_text("z = 3\n", encoding="utf-8")
    git(repo, "add", ".gitignore", "tracked.py")

    inv_path = check_secrets.write_inventory_file(repo)
    assert inv_path is not None
    try:
        raw = inv_path.read_bytes()
        resolved = str(repo.resolve()).encode("utf-8")
        assert raw.startswith(b"v1\0" + resolved + b"\0")
        assert b"T\ttracked.py\0" in raw
        assert b"U\tuntracked.py\0" in raw
        assert b"ignored.py" not in raw

        loaded = check_secrets.read_inventory_file(inv_path, repo)
        assert loaded is not None
        files, tracked_set = loaded
        assert sorted(check_secrets.relative(p, repo) for p in files) == [
            ".gitignore",
            "tracked.py",
            "untracked.py",
        ]
        assert tracked_set == frozenset({".gitignore", "tracked.py"})

        other_root = tmp_path / "other"
        other_root.mkdir()
        assert check_secrets.read_inventory_file(inv_path, other_root) is None

        bad_version = tmp_path / "bad_ver.bin"
        bad_version.write_bytes(raw.replace(b"v1\0", b"v2\0", 1))
        assert check_secrets.read_inventory_file(bad_version, repo) is None

        traversal = tmp_path / "traversal.bin"
        traversal.write_bytes(b"v1\0" + resolved + b"\0T\t../fora.py\0")
        assert check_secrets.read_inventory_file(traversal, repo) is None

        real_lstat = Path.lstat

        def symlink_lstat(self: Path) -> object:
            res = real_lstat(self)
            if self == inv_path:
                import os as _os
                import stat as _stat

                return _os.stat_result((_stat.S_IFLNK | 0o777, *res[1:]))
            return res

        with monkeypatch.context() as mp:
            mp.setattr(Path, "lstat", symlink_lstat)
            assert check_secrets.read_inventory_file(inv_path, repo) is None

        monkeypatch.setenv(check_secrets.INVENTORY_ENV, str(traversal))
        fallback_targets = check_secrets.expand_targets([], repo)
        assert sorted(check_secrets.relative(p, repo) for p in fallback_targets) == [
            ".gitignore",
            "tracked.py",
            "untracked.py",
        ]

        monkeypatch.setenv(check_secrets.INVENTORY_ENV, str(inv_path))
        explicit_targets = check_secrets.expand_targets(["ignored.py"], repo)
        assert [check_secrets.relative(p, repo) for p in explicit_targets] == ["ignored.py"]
    finally:
        inv_path.unlink(missing_ok=True)


def test_read_inventory_file_rejects_leaf_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    link = repo / "escape.py"
    link.write_text("placeholder\n", encoding="utf-8")

    inv = tmp_path / "inv_escape.bin"
    inv.write_bytes(b"v1\0" + str(repo.resolve()).encode("utf-8") + b"\0U\tescape.py\0")

    real_lstat = Path.lstat
    real_resolve = Path.resolve

    def fake_lstat(self: Path) -> object:
        res = real_lstat(self)
        if self == link:
            import os as _os
            import stat as _stat

            return _os.stat_result((_stat.S_IFLNK | 0o777, *res[1:]))
        return res

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == link:
            return outside.resolve(strict=strict)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    monkeypatch.setattr(Path, "resolve", fake_resolve)
    assert check_secrets.read_inventory_file(inv, repo) is None
