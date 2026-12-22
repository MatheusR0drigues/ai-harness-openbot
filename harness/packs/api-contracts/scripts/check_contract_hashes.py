"""Verifies LF-normalized SHA-256 sidecars under contracts/ (stdlib-only + check_secrets)."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import cast


def _resolve_harness_dir() -> Path:
    here = Path(__file__).resolve()
    dotdir_runtime = here.parents[3] / "runtime"
    if (dotdir_runtime / "check_secrets.py").is_file():
        return dotdir_runtime
    return here.parents[4] / "scripts" / "harness"


HARNESS_DIR = _resolve_harness_dir()
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

RUNTIME_MISSING = "harness runtime not found (scripts/harness/check_secrets.py)"
SHA256_LINE_RE = re.compile(r"^([0-9a-f]{64})[ \t]+(.+)$")


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _runtime_found() -> bool:
    try:
        importlib.import_module("check_secrets")
    except ImportError:
        return False
    return True


def _has_symlink_component(root: Path, rel_path: Path) -> bool:
    current = root
    for part in rel_path.parts:
        current = current / part
        if current.is_symlink() or os.path.islink(current):
            return True
    return False


def _is_unsafe_rel(raw: str) -> bool:
    if not raw or "\\" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return True
    return any(part in ("", ".", "..") for part in raw.split("/"))


def _is_binary(path: Path) -> bool:
    import check_secrets

    with path.open("rb") as handle:
        head = handle.read(check_secrets.BINARY_SNIFF_BYTES)
    return check_secrets.is_binary(path, head)


def _lf_sha256(path: Path) -> tuple[str | None, str | None]:
    import check_secrets

    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"cannot read `{path.as_posix()}`: {exc}"
    if check_secrets.is_binary(path, raw[: check_secrets.BINARY_SNIFF_BYTES]):
        return None, f"binary or null-byte content in `{path.as_posix()}`"
    normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(normalized).hexdigest(), None


def _is_under_contracts(rel_posix: str) -> bool:
    return rel_posix.startswith("contracts/") and not _is_unsafe_rel(rel_posix)


def _iter_sidecars(root: Path, paths: Iterable[Path] | None = None) -> list[Path]:
    import check_secrets

    root_resolved = root.resolve()
    if paths:
        collected: list[Path] = []
        for item in paths:
            candidate = item if item.is_absolute() else (root_resolved / item)
            if candidate.is_symlink() or os.path.islink(candidate):
                continue
            resolved = candidate.resolve()
            try:
                rel = resolved.relative_to(root_resolved)
            except ValueError:
                continue
            if _has_symlink_component(root_resolved, rel):
                continue
            if (
                resolved.is_file()
                and resolved.suffix == ".sha256"
                and _is_under_contracts(rel.as_posix())
            ):
                collected.append(resolved)
            elif resolved.is_dir():
                for child in sorted(check_secrets.iter_repo_files(resolved)):
                    if child.is_symlink() or os.path.islink(child):
                        continue
                    try:
                        child_rel_path = child.resolve().relative_to(root_resolved)
                    except ValueError:
                        continue
                    if _has_symlink_component(root_resolved, child_rel_path):
                        continue
                    if child.suffix == ".sha256" and _is_under_contracts(child_rel_path.as_posix()):
                        collected.append(child.resolve())
        return sorted(dict.fromkeys(collected))

    found: list[Path] = []
    for candidate in sorted(check_secrets.expand_targets([], root_resolved)):
        if candidate.suffix != ".sha256":
            continue
        if candidate.is_symlink() or os.path.islink(candidate):
            continue
        resolved = candidate.resolve()
        try:
            rel = resolved.relative_to(root_resolved)
        except ValueError:
            continue
        if _has_symlink_component(root_resolved, rel):
            continue
        if _is_under_contracts(rel.as_posix()):
            found.append(resolved)
    return found


def _resolve_config_file(root: Path) -> tuple[Path, str]:
    dotdir_rel = Path(".harness") / "config.toml"
    dotdir_cfg = root / dotdir_rel
    if (
        (root / ".harness").is_symlink()
        or dotdir_cfg.is_symlink()
        or os.path.islink(dotdir_cfg)
        or dotdir_cfg.is_file()
    ):
        return dotdir_cfg, ".harness/config.toml"
    return root / "harness.toml", "harness.toml"


def _read_ecosystem_contracts(root: Path) -> tuple[tuple[str, ...], str | None]:
    cfg_path, label = _resolve_config_file(root)
    if _has_symlink_component(root, Path(label)):
        return (), f"{label} must not be a symlink"
    if not cfg_path.is_file():
        return (), None
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return (), f"{label}: {exc}"
    eco = data.get("ecosystem")
    if not isinstance(eco, dict):
        return (), None
    raw_contracts = cast(dict[str, object], eco).get("contracts")
    if not isinstance(raw_contracts, list):
        return (), None
    items: list[str] = []
    for entry in cast(list[object], raw_contracts):
        if isinstance(entry, str) and entry:
            items.append(entry)
    return tuple(dict.fromkeys(items)), None


def _verify_sidecar(root: Path, root_resolved: Path, sidecar: Path) -> list[str]:
    rel_sidecar = sidecar.relative_to(root_resolved).as_posix()
    if _is_binary(sidecar):
        return []
    try:
        text = sidecar.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"{rel_sidecar}: cannot read sidecar ({exc})"]

    findings: list[str] = []
    entries = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = SHA256_LINE_RE.fullmatch(stripped)
        if match is None:
            findings.append(f"{rel_sidecar}:{lineno}: invalid sha256 line format")
            continue
        entries += 1
        expected_digest, raw_target = match.group(1), match.group(2).strip()
        if not _is_under_contracts(raw_target):
            findings.append(
                f"{rel_sidecar}:{lineno}: target `{raw_target}` must stay inside contracts/"
            )
            continue
        target_rel = Path(raw_target)
        if _has_symlink_component(root_resolved, target_rel):
            findings.append(f"{rel_sidecar}:{lineno}: symlinked target `{raw_target}` is forbidden")
            continue
        target_path = root_resolved / target_rel
        try:
            target_resolved = target_path.resolve()
            target_resolved.relative_to(root_resolved / "contracts")
        except (OSError, ValueError):
            findings.append(f"{rel_sidecar}:{lineno}: target `{raw_target}` escapes contracts/")
            continue
        if not target_resolved.is_file():
            findings.append(f"{rel_sidecar}:{lineno}: missing target `{raw_target}`")
            continue
        actual_digest, err = _lf_sha256(target_resolved)
        if err is not None:
            findings.append(f"{rel_sidecar}:{lineno}: {err}")
            continue
        if actual_digest != expected_digest:
            findings.append(
                f"{rel_sidecar}:{lineno}: SHA-256 mismatch for `{raw_target}` "
                f"(expected {expected_digest[:12]}, got {str(actual_digest)[:12]})"
            )
    if entries == 0:
        findings.append(f"{rel_sidecar}: sidecar contains no digest entries")
    return findings


def check_paths(root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    root_resolved = root.resolve()
    explicit = list(paths) if paths else []
    sidecars = _iter_sidecars(root_resolved, explicit if explicit else None)

    findings: list[str] = []
    verified_sidecars: set[str] = set()
    for sidecar in sidecars:
        rel_sidecar = sidecar.relative_to(root_resolved).as_posix()
        sidecar_findings = _verify_sidecar(root_resolved, root_resolved, sidecar)
        if sidecar_findings:
            findings.extend(sidecar_findings)
        elif not _is_binary(sidecar):
            verified_sidecars.add(rel_sidecar)

    if not explicit:
        eco_contracts, eco_err = _read_ecosystem_contracts(root_resolved)
        if eco_err is not None:
            findings.append(eco_err)
        for rel_contract in eco_contracts:
            if _is_unsafe_rel(rel_contract):
                findings.append(f"ecosystem.contracts: unsafe path `{rel_contract}`")
                continue
            rel_path = Path(rel_contract)
            if _has_symlink_component(root_resolved, rel_path):
                findings.append(f"ecosystem.contracts: symlinked path `{rel_contract}`")
                continue
            full_path = root_resolved / rel_path
            try:
                resolved = full_path.resolve()
                resolved.relative_to(root_resolved)
            except (OSError, ValueError):
                findings.append(f"ecosystem.contracts: `{rel_contract}` escapes repository root")
                continue
            if not resolved.is_file():
                findings.append(f"ecosystem.contracts: missing contract `{rel_contract}`")
                continue
            if rel_contract.endswith(".sha256"):
                if rel_contract not in verified_sidecars and not any(
                    f.startswith(f"{rel_contract}:") for f in findings
                ):
                    findings.append(f"ecosystem.contracts: sidecar `{rel_contract}` not verified")
            elif rel_contract.endswith(".schema.json"):
                sidecar_rel = Path(rel_contract).with_suffix(".sha256").as_posix()
                if sidecar_rel not in verified_sidecars and not any(
                    f.startswith(f"{sidecar_rel}:") for f in findings
                ):
                    findings.append(
                        f"ecosystem.contracts: missing or unverified sidecar `{sidecar_rel}`"
                    )
    return findings


def _find_git_root(root: Path) -> Path | None:
    for candidate in (root, *root.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-sha256-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def write_sidecars(root: Path, paths: Sequence[Path]) -> tuple[list[str], list[str]]:
    import check_secrets

    root_resolved = root.resolve()
    git_root = _find_git_root(root_resolved)
    if git_root is None:
        return [], ["--write requires a .git directory or worktree ancestor"]
    rel_from_git = root_resolved.relative_to(git_root)
    if any(part.startswith(".") for part in rel_from_git.parts) or (
        rel_from_git.parts[:2] == ("scripts", "harness")
    ):
        return [], ["--write refuses to run inside protected agent/harness directories"]

    contracts_dir = root_resolved / "contracts"
    if contracts_dir.is_symlink() or os.path.islink(contracts_dir):
        return [], ["contracts/ must not be a symlink"]

    schemas: list[Path] = []
    errors: list[str] = []
    if paths:
        for item in paths:
            candidate = item if item.is_absolute() else (root_resolved / item)
            if candidate.is_symlink() or os.path.islink(candidate):
                errors.append(f"refusing symlinked schema `{item.as_posix()}`")
                continue
            resolved = candidate.resolve()
            try:
                rel = resolved.relative_to(root_resolved)
            except ValueError:
                errors.append(f"refusing path outside root: `{item.as_posix()}`")
                continue
            if _has_symlink_component(root_resolved, rel) or not _is_under_contracts(
                rel.as_posix()
            ):
                errors.append(f"refusing path outside contracts/: `{rel.as_posix()}`")
                continue
            if not resolved.is_file():
                errors.append(f"missing schema `{rel.as_posix()}`")
                continue
            if not resolved.name.endswith(".schema.json"):
                errors.append(
                    f"refusing non-schema file in --write: `{rel.as_posix()}` "
                    "(expected *.schema.json)"
                )
                continue
            schemas.append(resolved)
    elif contracts_dir.is_dir():
        for candidate in sorted(check_secrets.iter_repo_files(contracts_dir)):
            if candidate.name.endswith(".schema.json") and not (
                candidate.is_symlink() or os.path.islink(candidate)
            ):
                resolved = candidate.resolve()
                rel = resolved.relative_to(root_resolved)
                if not _has_symlink_component(root_resolved, rel):
                    schemas.append(resolved)

    if errors:
        return [], errors

    written: list[str] = []
    for schema_path in sorted(dict.fromkeys(schemas)):
        rel_schema = schema_path.relative_to(root_resolved)
        sidecar_rel = rel_schema.with_suffix(".sha256")
        if _has_symlink_component(root_resolved, sidecar_rel):
            errors.append(f"refusing symlinked sidecar `{sidecar_rel.as_posix()}`")
            continue
        sidecar_path = root_resolved / sidecar_rel
        if sidecar_path.is_symlink() or os.path.islink(sidecar_path):
            errors.append(f"refusing symlinked sidecar `{sidecar_rel.as_posix()}`")
            continue
        digest, err = _lf_sha256(schema_path)
        if err is not None or digest is None:
            errors.append(err or f"failed to hash `{rel_schema.as_posix()}`")
            continue
        _atomic_write_text(sidecar_path, f"{digest}  {rel_schema.as_posix()}\n")
        written.append(sidecar_rel.as_posix())
    return written, errors


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    if not _runtime_found():
        print(RUNTIME_MISSING, file=sys.stderr)
        return 1

    parser = argparse.ArgumentParser(prog="check_contract_hashes.py")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--write", action="store_true")
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))

    if args.write:
        written, errors = write_sidecars(args.root, args.paths)
        if errors:
            for err in errors:
                print(f"[contract-hashes] {err}", file=sys.stderr)
            return 1
        print(f"CONTRACT HASHES WRITTEN ({len(written)} sidecar(s))")
        return 0

    findings = check_paths(args.root, args.paths or None)
    if findings:
        for finding in findings:
            print(f"[contract-hashes] {finding}", file=sys.stderr)
        return 1
    print("CONTRACT HASHES CHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
