"""Valida indentacao TMDL e vazamento de PII em filtros JSON de projetos PBIP/PBIR."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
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

ROOT_MARKERS = (".harness/config.toml", "harness.toml", ".git")

RUNTIME_MISSING = "harness runtime not found (scripts/harness/check_secrets.py)"
ALLOW_MARKER = "pbip-sanity: allow"
RULE_TMDL_INDENT = "tmdl-indent"
RULE_DAX_DIVIDE = "dax-divide"
RULE_DAX_IFERROR = "dax-iferror"
RULE_DAX_VAR_RETURN = "dax-var-return"
BASELINE_ELIGIBLE_RULES = frozenset({RULE_DAX_DIVIDE, RULE_DAX_IFERROR, RULE_DAX_VAR_RETURN})
DOTDIR_BASELINE_REL = Path(".harness") / "pbip-sanity-baseline.json"
BASELINE_REL = Path("harness") / "pbip-sanity-baseline.json"
BASELINE_VERSION = 1
IGNORE_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "build",
        "dist",
        "raw",
        "docs",
        "tests",
    }
)
REPORT_JSON_NAMES = frozenset(
    {"page.json", "report.json", "visual.json", "bookmarks.json", "version.json", "pages.json"}
)
PBIR_SCHEMA_TOKENS: dict[str, str] = {
    "visual.json": "visualContainer",
    "page.json": "page",
    "report.json": "report",
    "version.json": "version",
    "pages.json": "pagesMetadata",
    "bookmarks.json": "bookmarksMetadata",
    "definition.pbir": "definitionProperties",
}
TMDL_MEASURE_PROP_PREFIXES = (
    "formatString:",
    "displayFolder:",
    "description:",
    "lineageTag:",
    "isHidden",
    "changedProperty",
    "annotation ",
    "detailRowsDefinition",
    "kpi",
)
DAX_COMPLEX_MIN_LINES = 6
_DAX_VAR_RE = re.compile(r"\bVAR\b", re.IGNORECASE)
_DAX_RETURN_RE = re.compile(r"\bRETURN\b", re.IGNORECASE)
_DAX_IFERROR_RE = re.compile(r"\bIFERROR\s*\(", re.IGNORECASE)
_DAX_STRING_OR_COMMENT_RE = re.compile(
    r"//[^\n]*|--[^\n]*|/\*.*?\*/|\"(?:\"\"|[^\"])*\"|'(?:''|[^'])*'|\[(?:\]\]|[^\]])*\]",
    re.DOTALL,
)
_DAX_NUMERIC_LITERAL_RE = re.compile(
    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?![A-Za-z0-9_.])"
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CPF_FORMATTED_RE = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
CPF_DIGITS_RE = re.compile(r"(?<!\d)\d{11}(?!\d)")
ID_KEYS = frozenset({"name", "queryRef", "nativeQueryRef"})


def _runtime_found() -> bool:
    """The candidate listing and the binary rule come from `scripts/harness/check_secrets.py`."""
    try:
        importlib.import_module("check_secrets")
    except ImportError:
        return False
    return True


def find_root(start: Path | None = None) -> Path:
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if any((candidate / marker).exists() for marker in ROOT_MARKERS):
            return candidate
    return current


def _resolve_baseline_rel(root: Path) -> Path:
    dotdir = root / ".harness"
    if (
        (dotdir / "config.toml").is_file()
        or (dotdir / "core.toml").is_file()
        or (dotdir / "runtime").is_dir()
        or (dotdir / "pbip-sanity-baseline.json").is_file()
    ):
        return DOTDIR_BASELINE_REL
    return BASELINE_REL


def _resolve_read_baseline_path(root_resolved: Path, default_rel: Path) -> tuple[Path, list[str]]:
    primary = (root_resolved / default_rel).resolve()
    warnings: list[str] = []
    if default_rel == DOTDIR_BASELINE_REL:
        legacy = (root_resolved / BASELINE_REL).resolve()
        try:
            legacy.relative_to(root_resolved)
            legacy_within = True
        except ValueError:
            legacy_within = False
        if primary.is_file():
            if legacy_within and legacy.is_file():
                warnings.append(
                    f"Baseline legada ignorada em favor de {DOTDIR_BASELINE_REL.as_posix()}: "
                    f"{BASELINE_REL.as_posix()}"
                )
            return primary, warnings
        if legacy_within and legacy.is_file():
            warnings.append(
                f"Usando baseline legada {BASELINE_REL.as_posix()} em fallback somente "
                f"leitura; migre para {DOTDIR_BASELINE_REL.as_posix()} com `init`."
            )
            return legacy, warnings
    return primary, warnings


def _is_ignored(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.resolve().relative_to(root.resolve()).parts
    except ValueError:
        rel_parts = path.parts
    return any(part in IGNORE_DIRS for part in rel_parts)


def _is_report_json(path: Path) -> bool:
    return (
        path.name in REPORT_JSON_NAMES
        or path.name == "definition.pbir"
        or path.name.endswith(".bookmark.json")
    )


def iter_target_files(root: Path, paths: Iterable[Path] | None = None) -> list[Path]:
    import check_secrets

    root_resolved = root.resolve()
    candidates: list[Path] = []
    if paths:
        for item in paths:
            resolved = (item if item.is_absolute() else (root_resolved / item)).resolve()
            try:
                resolved.relative_to(root_resolved)
            except ValueError:
                continue
            if resolved.is_file():
                if resolved.suffix == ".tmdl" or _is_report_json(resolved):
                    candidates.append(resolved)
            elif resolved.is_dir():
                for child in sorted(check_secrets.iter_repo_files(resolved)):
                    if (
                        child.is_file()
                        and not _is_ignored(child, root_resolved)
                        and (child.suffix == ".tmdl" or _is_report_json(child))
                    ):
                        candidates.append(child)
        return candidates

    for child in sorted(check_secrets.expand_targets([], root_resolved)):
        if (
            child.is_file()
            and not _is_ignored(child, root_resolved)
            and (child.suffix == ".tmdl" or _is_report_json(child))
        ):
            candidates.append(child)
    return candidates


def _is_binary(path: Path) -> bool:
    import check_secrets

    with path.open("rb") as handle:
        head = handle.read(check_secrets.BINARY_SNIFF_BYTES)
    return check_secrets.is_binary(path, head)


def _strip_dax_literals_and_comments(text: str, *, mark_operands: bool = False) -> str:
    """Replace DAX string literals, quoted/bracketed identifiers, and comments with spaces.

    With `mark_operands`, removed operands (not comments) become `_` so a removed
    identifier is not mistaken for whitespace before a signed number.
    """

    def _blank(match: re.Match[str]) -> str:
        fill = " "
        if mark_operands and not match.group(0).startswith(("//", "/*", "--")):
            fill = "_"
        return "".join("\n" if ch == "\n" else fill for ch in match.group(0))

    return _DAX_STRING_OR_COMMENT_RE.sub(_blank, text)


def _is_nonzero_numeric_denominator(text: str, slash_idx: int) -> bool:
    """Return True if `/` at `slash_idx` divides directly by a non-zero numeric literal."""
    n = len(text)
    pos = slash_idx + 1
    while pos < n and text[pos].isspace():
        pos += 1

    open_parens = 0
    while pos < n and text[pos] == "(":
        open_parens += 1
        pos += 1
        while pos < n and text[pos].isspace():
            pos += 1

    match = _DAX_NUMERIC_LITERAL_RE.match(text, pos)
    if match is None:
        return False
    num_str = match.group(0)
    pos = match.end()

    for _ in range(open_parens):
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n or text[pos] != ")":
            return False
        pos += 1

    while pos < n and text[pos].isspace():
        pos += 1
    if pos < n and text[pos] == "^":
        return False

    try:
        return float(num_str) != 0.0
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class TmdlFinding:
    line_no: int
    rule: str
    message: str
    measure: str = ""
    severity: str = "error"


def _leading_tabs(line: str) -> int:
    count = 0
    for ch in line:
        if ch == "\t":
            count += 1
        else:
            break
    return count


def _extract_measure_name(stripped_decl: str) -> tuple[str, str] | None:
    if not stripped_decl.startswith("measure"):
        return None
    n = len(stripped_decl)
    pos = len("measure")
    if pos >= n or not stripped_decl[pos].isspace():
        return None
    while pos < n and stripped_decl[pos].isspace():
        pos += 1
    if pos >= n:
        return None

    if stripped_decl[pos] == "'":
        pos += 1
        chars: list[str] = []
        closed = False
        while pos < n:
            ch = stripped_decl[pos]
            if ch == "'":
                if pos + 1 < n and stripped_decl[pos + 1] == "'":
                    chars.append("'")
                    pos += 2
                    continue
                pos += 1
                closed = True
                break
            chars.append(ch)
            pos += 1
        if not closed:
            return None
        name = "".join(chars)
    else:
        start = pos
        while pos < n and not stripped_decl[pos].isspace() and stripped_decl[pos] != "=":
            pos += 1
        name = stripped_decl[start:pos]
        if not name:
            return None

    while pos < n and stripped_decl[pos].isspace():
        pos += 1
    if pos >= n or stripped_decl[pos] != "=":
        return None
    return name, stripped_decl[pos + 1 :]


def _check_dax_measures(lines: list[str], *, strict_var_return: bool = False) -> list[TmdlFinding]:
    """Static DAX/BPA lint over `measure` blocks in a TMDL file."""
    findings: list[TmdlFinding] = []
    idx = 0
    total = len(lines)
    while idx < total:
        raw = lines[idx]
        stripped = raw.lstrip("\t")
        parsed = _extract_measure_name(stripped) if not raw.startswith(" ") else None
        if parsed is not None:
            measure_name, after_eq = parsed
            decl_tabs = _leading_tabs(raw)
            decl_line_no = idx + 1
            measure_allowed = ALLOW_MARKER in raw
            expr_lines: list[tuple[int, str]] = []
            if after_eq.strip() and not after_eq.strip().startswith("```"):
                expr_lines.append((decl_line_no, after_eq))
            idx += 1
            while idx < total:
                cur = lines[idx]
                cur_stripped = cur.lstrip("\t ")
                if not cur_stripped:
                    idx += 1
                    continue
                cur_tabs = _leading_tabs(cur)
                if cur_tabs <= decl_tabs:
                    break
                if cur_tabs == decl_tabs + 1 and cur_stripped.startswith(
                    TMDL_MEASURE_PROP_PREFIXES
                ):
                    break
                if cur_stripped != "```":
                    expr_lines.append((idx + 1, cur))
                idx += 1

            if measure_allowed or not expr_lines:
                continue

            full_raw_expr = "\n".join(text for _, text in expr_lines)
            full_clean = _strip_dax_literals_and_comments(full_raw_expr)
            full_marked = _strip_dax_literals_and_comments(full_raw_expr, mark_operands=True)
            sanitized_lines = full_clean.splitlines()

            divide_lines: set[int] = set()
            search_start = 0
            while True:
                pos = full_marked.find("/", search_start)
                if pos == -1:
                    break
                search_start = pos + 1
                line_idx = full_clean.count("\n", 0, pos)
                line_no, raw_line = expr_lines[line_idx]
                if ALLOW_MARKER in raw_line:
                    continue
                if _is_nonzero_numeric_denominator(full_marked, pos):
                    continue
                divide_lines.add(line_no)

            non_empty_code = 0
            for (line_no, raw_line), clean_line in zip(expr_lines, sanitized_lines, strict=True):
                if ALLOW_MARKER in raw_line:
                    continue
                if clean_line.strip():
                    non_empty_code += 1
                if line_no in divide_lines:
                    findings.append(
                        TmdlFinding(
                            line_no=line_no,
                            rule=RULE_DAX_DIVIDE,
                            message=(
                                "DAX BPA: evite divisao `/` desprotegida; use DIVIDE(num, den, 0)."
                            ),
                            measure=measure_name,
                            severity="error",
                        )
                    )
                if _DAX_IFERROR_RE.search(clean_line):
                    findings.append(
                        TmdlFinding(
                            line_no=line_no,
                            rule=RULE_DAX_IFERROR,
                            message=(
                                "DAX BPA: evite IFERROR(); prefira DIVIDE() ou "
                                "tratamento explicito."
                            ),
                            measure=measure_name,
                            severity="error",
                        )
                    )
            if non_empty_code >= DAX_COMPLEX_MIN_LINES and not (
                _DAX_VAR_RE.search(full_clean) and _DAX_RETURN_RE.search(full_clean)
            ):
                findings.append(
                    TmdlFinding(
                        line_no=decl_line_no,
                        rule=RULE_DAX_VAR_RETURN,
                        message=(
                            "DAX BPA: medida complexa sem VAR/RETURN; "
                            "organize etapas com VAR e RETURN."
                        ),
                        measure=measure_name,
                        severity="error" if strict_var_return else "warning",
                    )
                )
            continue
        idx += 1
    return findings


def analyze_tmdl_text(text: str, *, strict_var_return: bool = False) -> list[TmdlFinding]:
    lines = text.splitlines()
    findings: list[TmdlFinding] = []
    for line_no, line in enumerate(lines, start=1):
        if line.startswith(" ") and line.strip() and ALLOW_MARKER not in line:
            findings.append(
                TmdlFinding(
                    line_no=line_no,
                    rule=RULE_TMDL_INDENT,
                    message="Indentacao TMDL comecando com espaco; o Desktop grava com tab.",
                    severity="error",
                )
            )
    findings.extend(_check_dax_measures(lines, strict_var_return=strict_var_return))
    return sorted(findings, key=lambda item: item.line_no)


def check_tmdl_text(text: str, *, strict_var_return: bool = False) -> list[tuple[int, str]]:
    return [
        (item.line_no, item.message)
        for item in analyze_tmdl_text(text, strict_var_return=strict_var_return)
        if item.severity == "error"
    ]


def _dict_has_allow_marker(mapping: dict[object, object]) -> bool:
    return any(isinstance(val, str) and ALLOW_MARKER in val for val in mapping.values())


def _detect_pii_kind(text: str) -> str | None:
    if "@" in text and EMAIL_RE.search(text):
        return "e-mail"
    if CPF_FORMATTED_RE.search(text) or CPF_DIGITS_RE.search(text):
        return "CPF"
    return None


def _scan_json_node(
    node: object,
    *,
    in_filter: bool,
    allowed: bool,
    path_hint: str,
    findings: list[str],
    in_filter_block: bool = False,
) -> None:
    if isinstance(node, dict):
        mapping = cast("dict[object, object]", node)
        node_has_marker = in_filter and _dict_has_allow_marker(mapping)
        node_is_filter_config = path_hint == "filterConfig" or path_hint.endswith(".filterConfig")
        for key, value in mapping.items():
            key_str = str(key)
            if in_filter_block and key_str in ID_KEYS and isinstance(value, str):
                # Identifiers generated by Power BI Desktop are not literals (D7).
                continue
            key_is_filter = "filter" in key_str.lower()
            child_in_filter = in_filter or key_is_filter
            child_allowed = False if key_is_filter else (allowed or node_has_marker)
            child_in_filter_block = in_filter_block or (
                node_is_filter_config and key_str == "filters" and isinstance(value, list)
            )
            next_hint = f"{path_hint}.{key_str}" if path_hint else key_str
            _scan_json_node(
                cast("object", value),
                in_filter=child_in_filter,
                allowed=child_allowed,
                path_hint=next_hint,
                findings=findings,
                in_filter_block=child_in_filter_block,
            )
    elif isinstance(node, list):
        items = cast("list[object]", node)
        for idx, item in enumerate(items):
            _scan_json_node(
                item,
                in_filter=in_filter,
                allowed=allowed,
                path_hint=f"{path_hint}[{idx}]",
                findings=findings,
                in_filter_block=in_filter_block,
            )
    elif isinstance(node, str) and in_filter and not allowed and ALLOW_MARKER not in node:
        pii_kind = _detect_pii_kind(node)
        if pii_kind is not None:
            loc = path_hint or "filter"
            findings.append(
                f"Possivel literal de PII ({pii_kind}) em bloco de filtro JSON ({loc})."
            )


def _check_pbir_structure(data: object, rel_path: str) -> list[str]:
    if not isinstance(data, dict):
        return ["Estrutura PBIR invalida: a raiz do JSON deve ser um objeto."]
    mapping = cast("dict[object, object]", data)
    if _dict_has_allow_marker(mapping):
        return []
    findings: list[str] = []
    name = Path(rel_path).name if rel_path else ""
    requires_schema = name == "definition.pbir" or (
        bool(rel_path) and "definition/" in rel_path.replace("\\", "/")
    )
    schema_val = mapping.get("$schema")
    if schema_val is None:
        if requires_schema:
            findings.append("Estrutura PBIR: campo `$schema` ausente no artefato de definicao.")
    elif not isinstance(schema_val, str) or not schema_val.startswith("https://"):
        findings.append("Estrutura PBIR: `$schema` deve ser uma URL `https://` valida.")
    else:
        expected_token = PBIR_SCHEMA_TOKENS.get(name)
        if expected_token is not None and expected_token not in schema_val:
            findings.append(
                f"Estrutura PBIR: `$schema` inconsistente para `{name}` "
                f"(esperado `{expected_token}`)."
            )
    return findings


def check_report_json_text(text: str, *, rel_path: str = "") -> list[str]:
    try:
        data = cast("object", json.loads(text))
    except json.JSONDecodeError as exc:
        return [f"JSON invalido na linha {exc.lineno}: {exc.msg}"]

    findings: list[str] = _check_pbir_structure(data, rel_path)
    _scan_json_node(data, in_filter=False, allowed=False, path_hint="", findings=findings)
    return findings


def load_baseline(path: Path) -> set[tuple[str, str, str]]:
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"Nao foi possivel ler a baseline '{path}': {exc}") from exc

    try:
        parsed = cast("object", json.loads(raw_text))
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON invalido na baseline '{path}': {exc.msg}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("A raiz da baseline deve ser um objeto JSON.")

    mapping = cast("dict[object, object]", parsed)
    if set(mapping.keys()) != {"version", "entries"}:
        raise ValueError("A baseline deve conter exatamente as chaves 'version' e 'entries'.")

    version = mapping["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version != BASELINE_VERSION:
        raise ValueError(f"Versao de baseline nao suportada: {version!r}.")

    raw_entries = mapping["entries"]
    if not isinstance(raw_entries, list):
        raise ValueError("O campo 'entries' da baseline deve ser uma lista.")

    entries: set[tuple[str, str, str]] = set()
    for idx, item in enumerate(cast("list[object]", raw_entries)):
        if not isinstance(item, dict):
            raise ValueError(f"Entrada {idx} da baseline deve ser um objeto.")
        entry_map = cast("dict[object, object]", item)
        if set(entry_map.keys()) != {"path", "measure", "rule"}:
            raise ValueError(
                f"Entrada {idx} da baseline deve conter exatamente 'path', 'measure' e 'rule'."
            )
        rel_path = entry_map["path"]
        measure = entry_map["measure"]
        rule = entry_map["rule"]
        if (
            not isinstance(rel_path, str)
            or not rel_path.strip()
            or not isinstance(measure, str)
            or not measure.strip()
            or not isinstance(rule, str)
            or not rule.strip()
        ):
            raise ValueError(f"Entrada {idx} da baseline possui campo vazio ou nao textual.")
        if rule not in BASELINE_ELIGIBLE_RULES:
            raise ValueError(f"Regra nao elegivel para baseline na entrada {idx}: {rule!r}.")
        entries.add((rel_path, measure, rule))
    return entries


def write_baseline(path: Path, entries: Iterable[tuple[str, str, str]]) -> int:
    unique_entries = sorted(set(entries))
    payload = {
        "version": BASELINE_VERSION,
        "entries": [
            {"path": rel_path, "measure": measure, "rule": rule}
            for rel_path, measure, rule in unique_entries
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(unique_entries)


def _write_target_error(
    target: Path, root_resolved: Path, label: object, has_partial_paths: bool
) -> str | None:
    if has_partial_paths:
        return "--write-baseline nao pode ser combinado com caminhos parciais."
    if not (root_resolved / ".git").exists():
        return f"--write-baseline exige uma raiz de repositorio Git (sem .git): {root_resolved}"
    try:
        rel_parts = target.relative_to(root_resolved).parts
    except ValueError:
        return f"Caminho de baseline fora da raiz do repositorio: {label}"
    if target.suffix.lower() != ".json":
        return f"O alvo de --write-baseline deve terminar em .json: {label}"
    if any(":" in part for part in rel_parts):
        return f"Alvo de --write-baseline com ':' no caminho (stream alternativo): {label}"
    lowered = [part.lower() for part in rel_parts]
    lowered_tuple = tuple(lowered)
    is_dotdir_pbip_baseline = lowered_tuple == (".harness", "pbip-sanity-baseline.json")
    if not is_dotdir_pbip_baseline and any(part.startswith(".") for part in lowered[:-1]):
        return f"Alvo de --write-baseline em diretorio oculto: {label}"
    if any(lowered[k : k + 2] == ["scripts", "harness"] for k in range(len(lowered) - 1)):
        return f"Alvo de --write-baseline em diretorio protegido: {label}"
    if "mcp" in target.name.lower():
        return f"Alvo de --write-baseline com nome de configuracao MCP: {label}"
    if lowered_tuple in {("harness", "baseline.json"), (".harness", "baseline.json")}:
        return f"Alvo de --write-baseline e configuracao privilegiada: {label}"
    if target.exists():
        try:
            load_baseline(target)
        except ValueError:
            return f"O alvo existente nao e uma baseline PBIP valida (version 1): {label}"
    return None


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure: object = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


def _scan_files(
    root: Path,
    paths: Iterable[Path] | None = None,
    *,
    strict_var_return: bool = False,
) -> list[tuple[str, TmdlFinding | None, str | None]]:
    results: list[tuple[str, TmdlFinding | None, str | None]] = []
    root_resolved = root.resolve()
    for path in iter_target_files(root, paths):
        if _is_binary(path):
            continue
        text = path.read_text(encoding="utf-8-sig")
        try:
            rel = path.resolve().relative_to(root_resolved).as_posix()
        except ValueError:
            rel = path.as_posix()
        if path.suffix == ".tmdl":
            for finding in analyze_tmdl_text(text, strict_var_return=strict_var_return):
                results.append((rel, finding, None))
        elif _is_report_json(path):
            for reason in check_report_json_text(text, rel_path=rel):
                results.append((rel, None, reason))
    return results


def check_paths(root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    messages: list[str] = []
    for rel, finding, json_reason in _scan_files(root, paths):
        if finding is not None and finding.severity == "error":
            messages.append(f"{rel}:{finding.line_no}: {finding.message}")
        elif json_reason is not None:
            messages.append(f"{rel}: {json_reason}")
    return messages


def _git_changed_paths(root: Path) -> list[Path] | None:
    """Return changed/untracked paths from git working tree, or None outside git."""
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    entries = proc.stdout.split("\0")
    changed: list[Path] = []
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if len(entry) < 4:
            continue
        status = entry[:2]
        rel = entry[3:]
        if "R" in status or "C" in status:
            idx += 1  # Skip original path token for renames/copies.
        if "D" in status and not (root / rel).exists():
            continue
        changed.append(root / rel)
    return changed


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Valida indentacao TMDL e ausencia de PII em filtros JSON PBIP/PBIR."
    )
    parser.add_argument("paths", nargs="*", type=Path, help="Arquivos ou pastas alvo.")
    parser.add_argument("--root", type=Path, default=None, help="Diretorio raiz do projeto.")
    parser.add_argument("--baseline", type=Path, default=None, help="Caminho da baseline DAX.")
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="Grava baseline DAX com os achados atuais e encerra.",
    )
    parser.add_argument(
        "--strict-var-return",
        action="store_true",
        help="Trata medidas complexas sem VAR/RETURN como erro bloqueante.",
    )
    parser.add_argument(
        "--changed-only",
        action="store_true",
        help="Verifica apenas arquivos PBIP/TMDL alterados ou nao rastreados no Git.",
    )
    args = parser.parse_args(argv)
    if not _runtime_found():
        print(RUNTIME_MISSING, file=sys.stderr)
        return 1

    root = find_root(args.root)
    root_resolved = root.resolve()
    explicit_baseline = cast("Path | None", args.baseline)
    write_mode = bool(args.write_baseline)
    strict_var_return = bool(args.strict_var_return)
    changed_only = bool(args.changed_only)
    target_paths = cast("list[Path]", args.paths)

    if changed_only and not target_paths and not write_mode:
        changed = _git_changed_paths(root_resolved)
        if changed is not None:
            filtered = iter_target_files(root_resolved, changed) if changed else []
            if not filtered:
                print("PBIP SANITY CHECK PASSED")
                return 0
            target_paths = filtered

    default_baseline_rel = _resolve_baseline_rel(root_resolved)
    baseline_warnings: list[str] = []
    if explicit_baseline is not None:
        raw_baseline = (
            explicit_baseline
            if explicit_baseline.is_absolute()
            else (root_resolved / explicit_baseline)
        )
        baseline_path = raw_baseline.resolve()
        if not write_mode and not baseline_path.is_file():
            print(
                f"[pbip-sanity] Arquivo de baseline nao encontrado: {baseline_path}",
                file=sys.stderr,
            )
            return 1
    elif write_mode:
        baseline_path = (root_resolved / default_baseline_rel).resolve()
    else:
        baseline_path, baseline_warnings = _resolve_read_baseline_path(
            root_resolved, default_baseline_rel
        )

    for msg in baseline_warnings:
        print(f"[pbip-sanity][warning] {msg}", file=sys.stderr)

    if write_mode:
        label = explicit_baseline if explicit_baseline is not None else default_baseline_rel
        error = _write_target_error(baseline_path, root_resolved, label, bool(target_paths))
        if error is not None:
            print(f"[pbip-sanity] {error}", file=sys.stderr)
            return 1

    scanned = _scan_files(
        root_resolved,
        target_paths or None,
        strict_var_return=strict_var_return,
    )

    if write_mode:
        entries_to_write = [
            (rel, finding.measure, finding.rule)
            for rel, finding, _ in scanned
            if finding is not None
            and finding.severity == "error"
            and finding.rule in BASELINE_ELIGIBLE_RULES
            and finding.measure
        ]
        count = write_baseline(baseline_path, entries_to_write)
        print(f"PBIP SANITY BASELINE WRITTEN ({count} entries): {baseline_path}")
        return 0

    baseline_entries: set[tuple[str, str, str]] = set()
    if baseline_path.is_file():
        try:
            baseline_entries = load_baseline(baseline_path)
        except ValueError as exc:
            print(f"[pbip-sanity] Baseline invalida: {exc}", file=sys.stderr)
            return 1

    seen_dax_keys: set[tuple[str, str, str]] = set()
    warnings: list[str] = []
    violations: list[str] = []

    for rel, finding, json_reason in scanned:
        if finding is not None:
            eligible = finding.rule in BASELINE_ELIGIBLE_RULES and bool(finding.measure)
            key = (rel, finding.measure, finding.rule)
            if eligible:
                seen_dax_keys.add(key)
            if finding.severity == "warning":
                if not (eligible and key in baseline_entries):
                    warnings.append(f"{rel}:{finding.line_no}: {finding.message}")
            elif not (eligible and key in baseline_entries):
                violations.append(f"{rel}:{finding.line_no}: {finding.message}")
        elif json_reason is not None:
            violations.append(f"{rel}: {json_reason}")

    for item in warnings:
        print(f"[pbip-sanity][warning] {item}", file=sys.stderr)

    if not target_paths and baseline_entries:
        for b_path, b_measure, b_rule in sorted(baseline_entries - seen_dax_keys):
            print(
                "[pbip-sanity][warning] Entrada obsoleta na baseline: "
                f"{b_path} :: {b_measure} ({b_rule})",
                file=sys.stderr,
            )

    if violations:
        for item in violations:
            print(f"[pbip-sanity] {item}", file=sys.stderr)
        return 1
    print("PBIP SANITY CHECK PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
