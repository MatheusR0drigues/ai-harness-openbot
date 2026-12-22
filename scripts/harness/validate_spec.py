"""Single gate for spec documents in specs/<feature>/ (stdlib only, Python >= 3.11).

Self-contained on purpose: this file also ships byte-identical as plugin/scripts/validate_spec.py
in the global plugin, where no other harness module sits next to it.

Layout: specs/<feature>/{requirements.md, design.md, tasks.md, progress.md}. Only the phase files
that exist are checked, so a Specify-phase spec may hold just requirements.md.

Spec folder rules:
- A folder without any entry has not started yet and is valid (ADR-0003); a folder holding any
  file, even a dotfile placeholder, is a spec and must follow the rules below.
- Any other folder needs requirements.md (or bugfix.md for a bugfix spec): design.md, tasks.md or
  progress.md without it is an error, because the Specify phase comes first.
- progress.md is a free-form log (optionally with structured Core State / Gates) and bugfix.md
  has no fixed shape: tasks of a bugfix spec are not cross-checked against requirement ids.
- Fenced code blocks are ignored in every file. Inline code spans are ignored when looking for the
  EARS keyword and for vague terms, so `--fast` or a quoted `SHALL` never counts as prose.

requirements.md (PT-BR or EN):
- `### Requisito <n>[: title]` or `### Requirement <n>[: title]` sections with unique numbers.
- Each section has a `**História:**`, `**Historia:**` or `**User Story:**` line and a
  `#### Critérios de Aceite`, `#### Criterios de Aceite` or `#### Acceptance Criteria` heading
  followed by a numbered list with unique numbers. Criterion k of requirement n has id `n.k`;
  requirement n itself has id `n`.
- Every criterion contains an uppercase EARS keyword `DEVE`, `DEVEM` or `SHALL`
  (QUANDO/ENQUANTO/SE/ONDE ... DEVE; WHEN/WHILE/IF/WHERE ... SHALL) and no word of VAGUE_TERMS.
  Indented, non-blank lines without a Markdown marker continue the criterion above (ADR-0006).
- The document has a `## Fora de Escopo` or `## Out of Scope` section.
design.md: a `## Segurança`, `## Seguranca` or `## Threat Model` section (more words may follow).
tasks.md:
  - [ ] 1. Top-level task            `[x]` = done, `[-]` or `[~]` = in progress
    - [ ]* 1.1 Optional sub-task       `*` right after the box marks the task optional
      - _Requisitos: 1.1, 2.3_         or `_Requirements: ..._`: criteria the task covers
      - _Depende de: 1_                or `_Depends on: ..._`: tasks this one needs
- Task ids are unique and the parent of a sub-task (`2` for `2.1`) exists.
- Every referenced requirement id exists in requirements.md (when that file exists).
- A dependency names an existing, earlier task: no self, unknown or forward dependency. Depending
  on another task's parent (e.g. `_Depends on: 1_` from task 2) is allowed.
- A mandatory task never depends on an optional one (marked `*` itself or under a `*` parent).
- No dependency cycle (DFS in `find_cycle`). A parent task implicitly depends on its sub-tasks, so
  a sub-task that depends on its own parent is reported as a cycle.

Usage:
  python scripts/harness/validate_spec.py --all            # every specs/*/ of the repository
  python scripts/harness/validate_spec.py specs/<feature>  # one spec folder (or a file in it)
  python scripts/harness/validate_spec.py specs/<feature> --json  # spec-state.v1 JSON output
  python scripts/harness/validate_spec.py --all --json            # spec-state-list.v1 JSON output
The repository root is the first folder at or above the working directory that contains `.git`
(the working directory itself when there is none). `--all` validates each specs/*/ folder of that
root except names starting with `_` or `.` (templates) and passes when specs/ does not exist. A
relative spec path is looked up in the working directory first, then under the repository root.
Problems print as `file:line: message`, or `file: message` when a whole section is missing.
Exit code: 0 when every spec is valid, 1 otherwise (usage errors included).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import cast

USAGE = "usage: validate_spec.py --all | <spec-dir>"
SPECS_DIRNAME = "specs"
SYNC_DIR_ENV = "AI_HARNESS_SYNC_DIR"
MAX_SYNC_LEDGER_BYTES = 65536
SPEC_META_FILENAME = "spec.meta.json"
SPEC_LOCK_FILENAME = ".spec-lock.json"
HANDOFF_MAX_TOKENS = 1500
ECOSYSTEM_INDEX_REL = Path("docs") / "context" / "ecosystem-contracts.md"
ECOSYSTEM_INDEX_MARKER = "<!-- generated-by: ai-harness -->"
SCHEMA_VERSION_META = "xrepo-spec-meta-v1"
SCHEMA_VERSION_LOCK = "xrepo-lock-v1"
BOM = "\ufeff"
EXCERPT_CHARS = 100

CORRELATION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
JCS_DIGEST_RE = re.compile(r"^jcs-sha256-v1:[0-9a-f]{64}$")
HANDOFF_DIGEST_RE = re.compile(r"jcs-sha256-v1:[0-9a-f]{64}")
HANDOFF_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:\\"
    r"|(?<![A-Za-z0-9_.-])(?:/Users/|/home/|/mnt/)"
    r"|(?<![A-Za-z0-9_.-])~/"
)
HANDOFF_ECHOLEAK_RE = re.compile(
    r"!\[[^\]]*\]\(\s*<?(?:https?:)?//|<(?:script|iframe|img)\b",
    re.IGNORECASE,
)
RFC3339_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
IMMUTABLE_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
ABS_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")

RISK_TIER_HOTL = "TIER_1_HOTL"
RISK_TIER_HITL = "TIER_2_HITL"
PROTECTED_PATH_PREFIXES = (
    ".agents/",
    ".claude/",
    ".github/workflows/",
    "harness/",
    "scripts/harness/",
)
PROTECTED_EXACT_PATHS = frozenset(
    {
        ".agents",
        ".claude",
        ".github/workflows",
        "harness",
        "scripts/harness",
    }
)
PROTECTED_BASENAMES = frozenset({".mcp.json", "firestore.rules"})

META_ROLES = frozenset({"producer", "consumer", "hybrid"})
INTERACTION_CLASSES = frozenset({"api_data", "bidirectional", "semantic_state", "fanout_1_to_n"})
TOPOLOGY_MODES = frozenset({"federated", "hybrid_control"})
SECURITY_THREAT_DELTAS = frozenset({"none", "additive", "breaking"})
WAVE_STAGES = frozenset({"canary", "rollout"})
SEALED_STAGES = frozenset({"pre_review", "post_merge"})
MUTABLE_ANCHORS = frozenset({"main", "master", "latest", "head"})
META_REQUIRED_KEYS = (
    "schema_version",
    "correlation_id",
    "role",
    "interaction_class",
    "topology_mode",
    "touched_edges",
    "depends_on",
    "target_contract_digest",
    "security_threat_delta",
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key-block", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    (
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    ("gcp-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("provider-token", re.compile(r"\b(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}\b")),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "bearer-token",
        re.compile(r"(?<![\w-])(?i:bearer)[ \t]+(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{16,}"),
    ),
    (
        "authorization-header",
        re.compile(r"(?i)\bauthorization\s*:\s*(?:bearer|basic|token)\s+\S{8,}"),
    ),
    (
        "password-in-url",
        re.compile(
            r"\b[a-z][a-z0-9+.\-]{0,31}://[^\s'\"/:@{}<>]{1,256}:[^\s'\"/@{}<>]{1,256}@",
            re.IGNORECASE,
        ),
    ),
    (
        "connection-string-credential",
        re.compile(
            r"(?<![\w$])(?:password|pwd|accountkey|sharedaccesskey)\s*=\s*"
            r"[^;\"'\s(),[\]{}]{6,512}(?=\s*[;\"'])",
            re.IGNORECASE,
        ),
    ),
)

REQUIREMENT_HEADING = re.compile(
    r"^###\s+(?:Requisito|Requirement)\b[ \t]*(?P<number>\d+)?", re.IGNORECASE
)
REQUIREMENT_TITLE_PREFIX = re.compile(
    r"^(?:Requisito|Requirement)\b[ \t]*\d*[ \t]*[:\-–—]?[ \t]*", re.IGNORECASE
)
USER_STORY = re.compile(r"\*\*(?:História|Historia|User Story):\*\*", re.IGNORECASE)
CRITERIA_HEADING = re.compile(
    r"^#{2,6}\s+(?:Critérios de Aceite|Criterios de Aceite|Acceptance Criteria)\b",
    re.IGNORECASE,
)
SECTION_NUMBER = r"(?:\d+(?:\.\d+)*\.?\s+)?"  # optional `5.` / `5.1` prefix in numbered docs
OUT_OF_SCOPE_HEADING = re.compile(
    r"^#{2,6}\s+" + SECTION_NUMBER + r"(?:Fora de Escopo|Out of Scope)\b", re.IGNORECASE
)
SECURITY_HEADING = re.compile(
    r"^#{2,6}\s+" + SECTION_NUMBER + r"(?:Segurança|Seguranca|Threat Model)\b", re.IGNORECASE
)
DECISIONS_HEADING = re.compile(
    r"^#{2,6}\s+" + SECTION_NUMBER + r"(?:Decisões|Decisoes|Decisions)\b", re.IGNORECASE
)
RECALL_HEADING = re.compile(r"^#{2,6}\s+" + SECTION_NUMBER + r"Recall\b", re.IGNORECASE)
GATES_HEADING = re.compile(r"^#{2,6}\s+" + SECTION_NUMBER + r"Gates\b", re.IGNORECASE)
HEADING = re.compile(r"^(?P<level>#{1,6})(?:\s|$)")
NUMBERED_ITEM = re.compile(r"^\s*(?P<number>\d+)\.\s+(?P<text>.*)$")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(?P<text>.+)$")
FENCE = re.compile(r"^\s*(?P<fence>`{3,}|~{3,})")
CODE_SPAN = re.compile(r"(`+).+?\1")
EARS_TRIGGER_KEYWORD = re.compile(r"\b(?:QUANDO|ENQUANTO|SE|ONDE|WHEN|WHILE|IF|WHERE)\b")
EARS_KEYWORD = re.compile(r"\b(?:DEVEM?|SHALL)\b")
STRUCTURAL_MARKERS = ("-", "*", "+", ">", "#", "`", "|", "<")

TASK_LINE = re.compile(
    r"^\s*-\s*\[(?P<state>[ xX~-])\](?P<optional>\*)?\s+"
    r"(?P<id>\d+(?:\.\d+)*)\.?\s+(?P<title>.*)$"
)
REQUIREMENTS_REF = re.compile(
    r"^\s*(?:-\s+)?_?(?:Requisitos?|Requirements?)\s*:\s*(?P<ids>.*?)_?\s*$", re.IGNORECASE
)
DEPENDS_REF = re.compile(
    r"^\s*(?:-\s+)?_?(?:Depende[ _]de|Depends[ _]on)\s*:\s*(?P<ids>.*?)_?\s*$", re.IGNORECASE
)
DEMO_REF = re.compile(r"^\s*(?:-\s+)?_?Demo\s*:\s*(?P<demo>.*?)_?\s*$", re.IGNORECASE)
EXECUTOR_REF = re.compile(r"^\s*(?:-\s+)?_?Executor\s*:\s*(?P<value>.*?)_?\s*$", re.IGNORECASE)
EXECUTOR_MAP: dict[str, str] = {
    "humano": "human",
    "human": "human",
    "agente": "agent",
    "agent": "agent",
}
ID = re.compile(r"\d+(?:\.\d+)*")
PROBLEM_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:]+?):(?:(?P<line>\d+):)?\s*(?P<message>.*)$")
TABLE_SEPARATOR_RE = re.compile(r"^\|(?:\s*:?-{2,}:?\s*\|)+\s*$")
KV_FIELD_RE = re.compile(r"^\s*(?:[-*+]\s+)?\*\*(?P<key>[^:*]+):\*\*\s*(?P<value>.*)$")
GATE_LINE_RE = re.compile(
    r"^\s*-\s*\[(?P<box>[ xX~-])\]\s*Gate\s+(?P<id>[1-4])\b(?P<rest>.*)$", re.IGNORECASE
)
RECALL_DATE_RE = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})\s*[-–—:]\s*(?P<summary>.+)$")
ANTILOOP_COUNT_RE = re.compile(
    r"(?:(?P<num>\d+)\s*(?:falha|failure|error|tentativa|attempt|retry)|count\s*[:=]\s*(?P<kv>\d+))",
    re.IGNORECASE,
)
NONE_VALUE_RE = re.compile(r"^(?:nenhum|none|n/a)(?:\s*\(.*\))?$", re.IGNORECASE)
GATE_PHASE_META: tuple[tuple[int, str, str], ...] = (
    (1, "Specify", "Gate 1 (Specify)"),
    (2, "Design", "Gate 2 (Design)"),
    (3, "Tasks", "Gate 3 (Tasks)"),
    (4, "Implement", "Gate 4 (Implement)"),
)
LEGACY_EXEMPT_SPECS: frozenset[str] = frozenset(
    {
        "api-contracts-and-multi-repo-harness",
        "git-guard-history-and-msys-paths",
        "optional-worktree",
        "public-release-sanitization",
    }
)
VERDICT_PASS_RE = re.compile(r"\bVEREDITO:\s*PASS\b")
VERDICT_FAIL_RE = re.compile(r"\bVEREDITO:\s*FAIL\b", re.IGNORECASE)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
UNCHECKED_ITEM_RE = re.compile(r"^\s*(?:[-*+]\s+)?\[[ ~-]\]")
NEXT_STEP_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?\*{0,2}(?:pr[oó]ximos?\s+passos?|next\s+steps?)\b",
    re.IGNORECASE,
)
PENDING_VERDICT_RE = re.compile(
    r"\b(?:n[ãa]o|sem|aguardando|pendente|falta\w*|precisa\w*|obter|"
    r"missing|pending|awaiting|waiting|without|needs?|require[sd]?|not\s+yet)"
    r"\b[^.!?;]*\bVEREDITO:\s*PASS\b",
    re.IGNORECASE,
)

# Words that make a criterion unmeasurable. Matched case-insensitively as whole words (accents
# included) outside inline code; replace them with an observable limit.
VAGUE_TERMS: tuple[str, ...] = (
    # PT-BR
    "rápido", "rapido", "rápida", "rapida", "rápidos", "rapidos", "rápidas", "rapidas",
    "rapidamente",
    "fácil", "facil", "fáceis", "faceis", "facilmente",
    "amigável", "amigavel", "amigáveis", "amigaveis",
    "intuitivo", "intuitiva", "intuitivos", "intuitivas",
    "adequado", "adequada", "adequados", "adequadas", "adequadamente",
    "eficiente", "eficientes", "eficientemente",
    "robusto", "robusta", "robustos", "robustas",
    "performático", "performatico", "performática", "performatica",
    "otimizado", "otimizada", "otimizados", "otimizadas",
    "escalável", "escalavel", "escaláveis", "escalaveis",
    "bonito", "bonita", "moderno", "moderna",
    "se possível", "se possivel", "quando necessário", "quando necessario",
    "conforme necessário", "conforme necessario",
    # EN
    "fast", "quick", "quickly", "easy", "easily", "user-friendly", "user friendly",
    "intuitive", "appropriate", "appropriately", "adequate", "adequately",
    "efficient", "efficiently", "robust", "performant", "optimized", "optimised", "optimal",
    "scalable", "seamless", "seamlessly", "modern", "beautiful",
    "as needed", "as appropriate", "if possible", "when necessary", "as necessary",
)  # fmt: skip
VAGUE_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        r"\s+".join(re.escape(word) for word in term.split())
        for term in sorted(VAGUE_TERMS, key=len, reverse=True)
    )
    + r")(?!\w)",
    re.IGNORECASE,
)

HINT = "\n".join(
    (
        "requirements.md: give every `### Requisito <n>: <title>` (or `### Requirement <n>`) a "
        "`**História:**` (or `**User Story:**`) line and a numbered list under "
        "`#### Critérios de Aceite` (or `#### Acceptance Criteria`).",
        "Write each criterion in EARS form with an uppercase keyword outside backticks, e.g. "
        "`1. QUANDO <gatilho>, o sistema DEVE <resposta>.` or "
        "`1. WHEN <trigger>, THE SYSTEM SHALL <response>.`; wrapped lines must be indented.",
        "Replace vague words with measurable limits (e.g. `em até 2 s`, `at most 3 retries`) and "
        "add a `## Fora de Escopo` (or `## Out of Scope`) section.",
        "design.md: add a `## Segurança` (or `## Threat Model`) section: threat, control and the "
        "gate or test that verifies it.",
        "tasks.md: `- [ ] <n>. <title>`, sub-tasks `- [ ] <n>.<m> <title>`, optional `- [ ]* ...`; "
        "`- _Requisitos: <ids>_` cites existing criteria; `- _Depende de: <ids>_` cites only "
        "earlier tasks, and a mandatory task never depends on an optional one.",
        "Fix the document, never the validator.",
    )
)


@dataclass(slots=True)
class Criterion:
    number: str
    line: int
    text: str


@dataclass(slots=True)
class Requirement:
    number: str | None
    line: int
    title: str
    has_story: bool = False
    story: str = ""
    criteria: list[Criterion] = field(default_factory=lambda: [])


@dataclass(frozen=True, slots=True)
class Reference:
    target: str
    line: int


@dataclass(slots=True)
class Task:
    task_id: str
    line: int
    title: str
    done: bool = False
    optional: bool = False
    state: str = " "
    executor: str = "agent"
    executor_line: int | None = None
    executor_raw: str | None = None
    demo: str | None = None
    requirements: list[Reference] = field(default_factory=lambda: [])
    depends_on: list[Reference] = field(default_factory=lambda: [])

    @property
    def parent(self) -> str:
        return self.task_id.rpartition(".")[0]


@dataclass(frozen=True, slots=True)
class RiskPrecondition:
    id: str
    passed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class RiskTierResult:
    tier: str
    preconditions: tuple[RiskPrecondition, ...]


def iter_lines(text: str) -> Iterator[tuple[int, str, bool]]:
    """Yield (line number, line, fenced); fenced is True for code fences and their content."""
    fence: str | None = None
    for number, line in enumerate(text.removeprefix(BOM).splitlines(), start=1):
        stripped = line.strip()
        if fence is not None:
            if stripped.startswith(fence) and stripped == stripped[0] * len(stripped):
                fence = None
            yield number, line, True
        elif match := FENCE.match(line):
            fence = match.group("fence")
            yield number, line, True
        else:
            yield number, line, False


def has_heading(text: str, pattern: re.Pattern[str]) -> bool:
    return any(pattern.match(line) for _, line, fenced in iter_lines(text) if not fenced)


def excerpt(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= EXCERPT_CHARS else text[: EXCERPT_CHARS - 3] + "..."


def is_continuation(line: str) -> bool:
    """ADR-0006: an indented, non-blank text line without a Markdown structural marker."""
    content = line.lstrip()
    return line[:1].isspace() and bool(content) and not content.startswith(STRUCTURAL_MARKERS)


def vague_terms(text: str) -> list[str]:
    found: list[str] = []
    for match in VAGUE_PATTERN.finditer(text):
        term = " ".join(match.group(0).lower().split())
        if term not in found:
            found.append(term)
    return found


def parse_requirements(text: str) -> list[Requirement]:
    requirements: list[Requirement] = []
    current: Requirement | None = None
    in_criteria = False
    continuation_open = False
    for number, line, fenced in iter_lines(text):
        if fenced:
            continuation_open = False
            continue
        if heading := REQUIREMENT_HEADING.match(line):
            current = Requirement(heading.group("number"), number, line.lstrip("#").strip())
            requirements.append(current)
            in_criteria = continuation_open = False
            continue
        if current is None:
            continue
        if CRITERIA_HEADING.match(line):
            in_criteria, continuation_open = True, False
        elif other := HEADING.match(line):
            in_criteria = continuation_open = False
            if len(other.group("level")) <= 3:
                current = None  # a section such as `## Fora de Escopo` ends the requirement
        elif story_match := USER_STORY.search(line):
            current.has_story = True
            current.story = line[story_match.end() :].strip()
            continuation_open = False
        elif in_criteria and (item := NUMBERED_ITEM.match(line)):
            current.criteria.append(Criterion(item.group("number"), number, item.group("text")))
            continuation_open = True
        elif continuation_open and is_continuation(line):
            current.criteria[-1].text += " " + line.strip()
        else:
            continuation_open = False
    return requirements


def collect_requirement_ids(requirements: Sequence[Requirement]) -> set[str]:
    ids: set[str] = set()
    for requirement in requirements:
        if requirement.number is None:
            continue
        ids.add(requirement.number)
        ids.update(f"{requirement.number}.{c.number}" for c in requirement.criteria)
    return ids


def validate_requirements_text(
    text: str, path: str = "requirements.md"
) -> tuple[list[str], set[str]]:
    """Return (problems, requirement ids such as {"1", "1.1", "1.2"}) for a requirements.md."""
    requirements = parse_requirements(text)
    problems: list[str] = []
    if not requirements:
        problems.append(
            f"{path}: no requirement sections found; expected `### Requisito <n>: <title>` "
            "or `### Requirement <n>: <title>`"
        )
    if not has_heading(text, OUT_OF_SCOPE_HEADING):
        problems.append(
            f"{path}: missing section `## Fora de Escopo` (or `## Out of Scope`) stating what "
            "the feature will not do"
        )
    first_line: dict[str, int] = {}
    for requirement in requirements:
        where = f"{path}:{requirement.line}"
        number = requirement.number or "?"
        if requirement.number is None:
            problems.append(
                f"{where}: requirement heading needs a number, e.g. `### Requisito 1: <title>`"
            )
        elif requirement.number in first_line:
            problems.append(
                f"{where}: duplicate requirement number {number} "
                f"(first used on line {first_line[number]})"
            )
        else:
            first_line[number] = requirement.line
        if not requirement.has_story:
            problems.append(
                f"{where}: requirement {number}: missing story line `**História:**` "
                "(or `**User Story:**`)"
            )
        if not requirement.criteria:
            problems.append(
                f"{where}: requirement {number}: no numbered acceptance criteria under "
                "`#### Critérios de Aceite` (or `#### Acceptance Criteria`)"
            )
        seen: set[str] = set()
        for criterion in requirement.criteria:
            label = f"{path}:{criterion.line}: criterion {number}.{criterion.number}"
            if criterion.number in seen:
                problems.append(f"{label}: duplicate criterion number; number them 1, 2, 3, ...")
            seen.add(criterion.number)
            prose = CODE_SPAN.sub(" ", criterion.text)
            if not EARS_KEYWORD.search(prose):
                problems.append(
                    f"{label}: lacks an uppercase EARS keyword `DEVE`, `DEVEM` or `SHALL` "
                    f"outside backticks: {excerpt(criterion.text)}"
                )
            if found := vague_terms(prose):
                terms = ", ".join(f"'{term}'" for term in found)
                problems.append(
                    f"{label}: vague term(s) {terms}; replace with a measurable limit "
                    "(e.g. `em até 2 s`, `at most 3 retries`)"
                )
    return problems, collect_requirement_ids(requirements)


def validate_design_text(text: str, path: str = "design.md") -> list[str]:
    if has_heading(text, SECURITY_HEADING):
        return []
    return [
        f"{path}: missing section `## Segurança` (or `## Threat Model`) listing each threat, "
        "its control and the gate or test that verifies it"
    ]


def parse_tasks(text: str) -> list[Task]:
    tasks: list[Task] = []
    current: Task | None = None
    for number, line, fenced in iter_lines(text):
        if fenced:
            continue  # spec tools may append a JSON dependency graph in a code fence
        if match := TASK_LINE.match(line):
            state_char = match.group("state")
            current = Task(
                task_id=match.group("id"),
                line=number,
                title=match.group("title").strip(),
                done=state_char in "xX",
                optional=match.group("optional") == "*",
                state=state_char,
            )
            tasks.append(current)
        elif HEADING.match(line):
            current = None  # references under `## Notes` belong to no task
        elif current is None:
            continue
        elif ref := REQUIREMENTS_REF.match(line):
            current.requirements.extend(Reference(i, number) for i in ID.findall(ref["ids"]))
        elif dep := DEPENDS_REF.match(line):
            current.depends_on.extend(Reference(i, number) for i in ID.findall(dep["ids"]))
        elif exe := EXECUTOR_REF.match(line):
            raw_value = exe.group("value").strip()
            current.executor_line = number
            current.executor_raw = raw_value
            normalized = EXECUTOR_MAP.get(raw_value.strip("_").strip().lower())
            if normalized is not None:
                current.executor = normalized
        elif demo_match := DEMO_REF.match(line):
            demo_text = demo_match.group("demo").strip()
            if (
                len(demo_text) >= 2
                and demo_text.startswith("`")
                and demo_text.endswith("`")
                and demo_text.count("`") == 2
            ):
                demo_text = demo_text[1:-1].strip()
            current.demo = demo_text or None
    return tasks


def find_cycle(graph: Mapping[str, Sequence[str]]) -> list[str] | None:
    """Return the first dependency cycle found by DFS as a closed path, e.g. ["1", "2", "1"].

    `graph` maps a node to the nodes it depends on; nodes are visited in insertion order, so the
    result is deterministic. Nodes that only appear as targets have no outgoing edges.
    """
    state: dict[str, bool] = {}  # True = on the current DFS path, False = fully explored
    for start in graph:
        if start in state:
            continue
        path = [start]
        stack: list[Iterator[str]] = [iter(graph.get(start, ()))]
        state[start] = True
        while stack:
            for target in stack[-1]:
                if state.get(target) is True:
                    return [*path[path.index(target) :], target]
                if target not in state:
                    state[target] = True
                    path.append(target)
                    stack.append(iter(graph.get(target, ())))
                    break
            else:
                state[path.pop()] = False
                stack.pop()
    return None


def dependency_graph(tasks: Sequence[Task]) -> dict[str, list[str]]:
    """Edges from a task to what it needs: its known dependencies plus its direct sub-tasks."""
    graph: dict[str, list[str]] = {}
    for task in tasks:
        graph.setdefault(task.task_id, [])
    for task in tasks:
        edges = graph[task.task_id]
        for ref in task.depends_on:
            if ref.target in graph and ref.target != task.task_id and ref.target not in edges:
                edges.append(ref.target)
        siblings = graph.get(task.parent)
        if siblings is not None and task.task_id not in siblings:
            siblings.append(task.task_id)
    return graph


def _reachable_mandatory_predecessors(
    task: Task,
    first: Mapping[str, Task],
    children: Mapping[str, Sequence[Task]],
    is_optional: Callable[[str], str | None],
) -> list[Task]:
    """Return reachable incomplete mandatory predecessor tasks for `task` in BFS order."""
    visited: set[str] = set()
    queue: list[str] = []

    def enqueue(target_id: str) -> None:
        if target_id in first and target_id != task.task_id and target_id not in visited:
            visited.add(target_id)
            queue.append(target_id)

    curr = task.task_id
    while curr:
        ancestor = first.get(curr)
        if ancestor is not None:
            for ref in ancestor.depends_on:
                enqueue(ref.target)
        curr = curr.rpartition(".")[0]

    q_idx = 0
    while q_idx < len(queue):
        dep_id = queue[q_idx]
        q_idx += 1
        anc_id = dep_id
        while anc_id:
            anc_task = first.get(anc_id)
            if anc_task is not None:
                for ref in anc_task.depends_on:
                    enqueue(ref.target)
            anc_id = anc_id.rpartition(".")[0]
        for sub in children.get(dep_id, ()):
            if is_optional(sub.task_id) is None:
                enqueue(sub.task_id)

    return [
        first[pred_id]
        for pred_id in queue
        if not first[pred_id].done and is_optional(pred_id) is None
    ]


def validate_tasks_text(
    text: str, requirement_ids: set[str] | None = None, path: str = "tasks.md"
) -> list[str]:
    """Check tasks.md; requirement references are only checked when `requirement_ids` is given."""
    tasks = parse_tasks(text)
    if not tasks:
        return [f"{path}: no tasks found; expected `- [ ] <n>. <title>` lines"]
    problems: list[str] = []
    first: dict[str, Task] = {}
    position: dict[str, int] = {}
    for index, task in enumerate(tasks):
        if task.task_id in first:
            problems.append(
                f"{path}:{task.line}: task {task.task_id}: duplicate task id "
                f"(first declared on line {first[task.task_id].line})"
            )
        else:
            first[task.task_id] = task
            position[task.task_id] = index

    def optional_marker(task_id: str) -> str | None:
        """Id of the task whose `*` makes `task_id` optional: the task itself or an ancestor."""
        while task_id:
            task = first.get(task_id)
            if task is not None and task.optional:
                return task_id
            task_id = task_id.rpartition(".")[0]
        return None

    children: dict[str, list[Task]] = {}
    for candidate in first.values():
        if candidate.parent in first:
            children.setdefault(candidate.parent, []).append(candidate)

    for index, task in enumerate(tasks):
        name = f"task {task.task_id}"
        if task.parent and task.parent not in first:
            problems.append(f"{path}:{task.line}: {name}: parent task {task.parent} is missing")
        if task.executor_raw is not None and task.executor_raw.lower() not in EXECUTOR_MAP:
            line_no = task.executor_line if task.executor_line is not None else task.line
            problems.append(
                f"{path}:{line_no}: {name}: invalid executor '{task.executor_raw}'; "
                "expected humano, human, agente or agent"
            )
        for ref in task.depends_on:
            where, dep = f"{path}:{ref.line}: {name}", ref.target
            if dep == task.task_id:
                problems.append(f"{where}: depends on itself")
            elif dep not in first:
                problems.append(f"{where}: depends on unknown task {dep}")
            elif position[dep] > index:
                problems.append(
                    f"{where}: forward dependency on task {dep} declared later "
                    f"(line {first[dep].line}); reorder or split the tasks"
                )
            elif (marker := optional_marker(dep)) and optional_marker(task.task_id) is None:
                via = "" if marker == dep else f" (optional through the `*` of task {marker})"
                problems.append(
                    f"{where}: mandatory task depends on optional task {dep}{via}; drop the "
                    f"dependency, make {dep} mandatory or mark {task.task_id} optional with `*`"
                )
        if task.done:
            for pred in _reachable_mandatory_predecessors(task, first, children, optional_marker):
                problems.append(
                    f"{path}:{task.line}: {name}: completed task depends on incomplete "
                    f"mandatory task {pred.task_id} (executor={pred.executor})"
                )
        if requirement_ids is not None:
            problems.extend(
                f"{path}:{ref.line}: {name}: references unknown requirement {ref.target}"
                for ref in task.requirements
                if ref.target not in requirement_ids
            )
    if cycle := find_cycle(dependency_graph(tasks)):
        implicit = any(b.startswith(a + ".") for a, b in pairwise(cycle))
        note = " (a parent task implicitly depends on its sub-tasks)" if implicit else ""
        problems.append(
            f"{path}:{first[cycle[0]].line}: dependency cycle: {' -> '.join(cycle)}{note}"
        )
    return problems


def read_document(path: Path) -> str:
    # utf-8-sig strips a BOM (Windows editors / PowerShell 5 add one) that would hide line 1.
    return path.read_text(encoding="utf-8-sig")


def load_json_strict(text: str, path: str = "<json>") -> object:
    """Parse JSON rejecting duplicate keys and non-finite constants (NaN/Infinity)."""

    def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj: dict[str, object] = {}
        for key, val in pairs:
            if key in obj:
                raise ValueError(f"{path}: duplicate JSON key {key!r}")
            obj[key] = val
        return obj

    def _reject_constant(token: str) -> object:
        raise ValueError(f"{path}: non-finite JSON constant {token!r}")

    return cast(
        object,
        json.loads(
            text.removeprefix(BOM),
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        ),
    )


def canonicalize_jcs(value: object) -> str:
    """Serialize a JSON value into deterministic canonical JSON (UTF-16 key sort, LF)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"cannot canonicalize non-finite float: {value!r}")
        if value == 0.0:
            return "0"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, str):
        normalized = value.replace("\r\n", "\n").replace("\r", "\n")
        return json.dumps(normalized, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        items = cast(Sequence[object], value)
        return "[" + ",".join(canonicalize_jcs(item) for item in items) + "]"
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        str_items: list[tuple[str, object]] = []
        for raw_key, raw_val in mapping.items():
            if not isinstance(raw_key, str):
                raise TypeError(f"JCS object keys must be str, got {type(raw_key).__name__}")
            str_items.append((raw_key, raw_val))
        str_items.sort(key=lambda kv: kv[0].encode("utf-16-be"))
        parts = [f"{canonicalize_jcs(k)}:{canonicalize_jcs(v)}" for k, v in str_items]
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"Unsupported type for JCS canonicalization: {type(value).__name__}")


def jcs_sha256_v1(value: object) -> str:
    """Compute the `jcs-sha256-v1:<64-hex>` canonical digest of a JSON value."""
    canonical = canonicalize_jcs(value)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"jcs-sha256-v1:{digest}"


def _scan_secrets(text: str, where: str) -> list[str]:
    problems: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in _SECRET_PATTERNS:
            if pattern.search(line):
                problems.append(f"{where}:{line_no}: secret pattern detected ({rule_name})")
                break
    return problems


def _has_symlink_between(root: Path, target: Path) -> bool:
    try:
        rel = target.relative_to(root)
    except ValueError:
        return target.is_symlink() or os.path.islink(target)
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink() or os.path.islink(current):
            return True
    return False


def _validate_rel_posix_path(raw: object, root: Path, *, check_disk: bool = False) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return "must be a non-empty relative POSIX path"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return "control characters are not allowed in path"
    if raw != raw.strip():
        return f"leading or trailing whitespace is not allowed in path `{raw}`"
    if "\\" in raw:
        return f"backslash is not allowed in path `{raw}`"
    if raw == "~" or raw.startswith("/") or raw.startswith("~/") or ABS_WIN_DRIVE_RE.match(raw):
        return f"absolute path is not allowed `{raw}`"
    parts = raw.split("/")
    if any(part in ("", ".", "..") or part.endswith((".", " ")) for part in parts):
        return f"path traversal or invalid segment in `{raw}`"
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink() or os.path.islink(current):
            return f"symlinked path component in `{raw}`"
    try:
        resolved = (root / raw).resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return f"path `{raw}` escapes repository root"
    if check_disk and not resolved.is_file():
        return f"referenced file `{raw}` does not exist"
    return None


def _validate_safe_identifier(raw: object, field_name: str) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return f"invalid `{field_name}`; expected non-empty string"
    if "\\" in raw or "/" in raw or ".." in raw or ABS_WIN_DRIVE_RE.match(raw):
        return f"unsafe `{field_name}` `{raw}`"
    return None


def _validate_anchor_ref(anchor_ref: object) -> str | None:
    if not isinstance(anchor_ref, str) or not anchor_ref or anchor_ref != anchor_ref.strip():
        return "invalid `anchor_ref`; expected non-empty string without surrounding whitespace"
    if any(ch.isspace() for ch in anchor_ref):
        return "invalid `anchor_ref`; whitespace is not allowed"
    if (
        ".." in anchor_ref
        or "\\" in anchor_ref
        or anchor_ref.startswith("/")
        or ABS_WIN_DRIVE_RE.match(anchor_ref)
    ):
        return f"unsafe `anchor_ref` `{anchor_ref}`"
    lowered = anchor_ref.lower()
    if lowered in MUTABLE_ANCHORS or lowered.startswith(("refs/heads/", "origin/")):
        return f"mutable `anchor_ref` `{anchor_ref}` is not allowed"
    if SHA40_RE.fullmatch(anchor_ref) is not None:
        return None
    if IMMUTABLE_TAG_RE.fullmatch(anchor_ref) is not None:
        return None
    return f"invalid `anchor_ref` `{anchor_ref}`; expected 40-hex commit SHA or immutable tag"


def _validate_depends_on_graph(
    depends_on: object,
    touched_edges: Sequence[str],
    correlation_id: str | None,
    where: str,
) -> list[str]:
    if not isinstance(depends_on, list):
        return [f"{where}: `depends_on` must be a list"]
    problems: list[str] = []
    graph: dict[str, list[str]] = {edge: [] for edge in touched_edges}
    if correlation_id:
        graph.setdefault(correlation_id, [])
    for idx, raw_item in enumerate(cast(list[object], depends_on)):
        item_where = f"{where}: depends_on[{idx}]"
        if isinstance(raw_item, str):
            err = _validate_safe_identifier(raw_item, "depends_on item")
            if err is not None:
                problems.append(f"{item_where}: {err}")
                continue
            for edge in touched_edges:
                graph.setdefault(edge, []).append(raw_item)
            if correlation_id and raw_item == correlation_id:
                graph.setdefault(correlation_id, []).append(raw_item)
            graph.setdefault(raw_item, [])
        elif isinstance(raw_item, dict):
            obj = cast(dict[str, object], raw_item)
            if "from" in obj or "to" in obj or "source" in obj or "target" in obj:
                src = obj.get("from", obj.get("source"))
                dst = obj.get("to", obj.get("target"))
                src_err = _validate_safe_identifier(src, "from")
                dst_err = _validate_safe_identifier(dst, "to")
                if src_err is not None or dst_err is not None:
                    problems.append(f"{item_where}: {src_err or dst_err}")
                    continue
                src_s = cast(str, src)
                dst_s = cast(str, dst)
                graph.setdefault(src_s, []).append(dst_s)
                graph.setdefault(dst_s, [])
            elif "depends_on" in obj:
                node = obj.get("id", obj.get("node", obj.get("edge", obj.get("name"))))
                node_err = _validate_safe_identifier(node, "node")
                deps_raw = obj.get("depends_on")
                if node_err is not None or not isinstance(deps_raw, list):
                    problems.append(f"{item_where}: expected node id and `depends_on` list")
                    continue
                node_s = cast(str, node)
                graph.setdefault(node_s, [])
                for dep in cast(list[object], deps_raw):
                    dep_err = _validate_safe_identifier(dep, "depends_on")
                    if dep_err is not None:
                        problems.append(f"{item_where}: {dep_err}")
                        continue
                    dep_s = cast(str, dep)
                    graph[node_s].append(dep_s)
                    graph.setdefault(dep_s, [])
            else:
                problems.append(
                    f"{item_where}: object must declare `from`/`to` or `id`/`depends_on`"
                )
        else:
            problems.append(f"{item_where}: must be a string or dependency object")
    if cycle := find_cycle(graph):
        problems.append(f"{where}: dependency cycle in `depends_on`: {' -> '.join(cycle)}")
    return problems


def _read_checked_json_file(
    path: Path, root: Path, where: str
) -> tuple[list[str], dict[str, object] | None]:
    if _has_symlink_between(root, path):
        return [f"{where}: symlinked file is not allowed"], None
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return [f"{where}: path escapes repository root"], None
    if not resolved.is_file():
        return [f"{where}: must be a regular file"], None
    try:
        raw_text = read_document(resolved)
    except (OSError, UnicodeDecodeError):
        return [f"{where}: not valid UTF-8 text; save it as UTF-8"], None
    if secret_problems := _scan_secrets(raw_text, where):
        return secret_problems, None
    try:
        parsed = load_json_strict(raw_text, where)
    except (ValueError, json.JSONDecodeError) as exc:
        return [str(exc)], None
    if not isinstance(parsed, dict):
        return [f"{where}: root JSON value must be an object"], None
    return [], cast(dict[str, object], parsed)


def validate_spec_lock(
    root: Path, lock_path: Path | None = None
) -> tuple[list[str], dict[str, object] | None]:
    """Validate `.spec-lock.json` under `root` when present."""
    target = (root / SPEC_LOCK_FILENAME) if lock_path is None else lock_path
    where = display(target, root)
    if target.is_symlink() or os.path.islink(target):
        return [f"{where}: symlinked `.spec-lock.json` is not allowed"], None
    if not target.exists():
        return [], None
    problems, obj = _read_checked_json_file(target, root, where)
    if problems or obj is None:
        return problems, None

    found: list[str] = []
    if obj.get("schema_version") != SCHEMA_VERSION_LOCK:
        found.append(f"{where}: `schema_version` must be `{SCHEMA_VERSION_LOCK}`")
    raw_edges = obj.get("edges")
    if not isinstance(raw_edges, dict):
        found.append(f"{where}: `edges` must be a JSON object")
        return found, obj
    edges = cast(dict[str, object], raw_edges)
    for edge_name, raw_entry in edges.items():
        if not edge_name or KEBAB_RE.fullmatch(edge_name) is None:
            found.append(f"{where}: invalid edge key `{edge_name}` (expected kebab-case)")
        if not isinstance(raw_entry, dict):
            found.append(f"{where}: edge `{edge_name}` must be a JSON object")
            continue
        entry = cast(dict[str, object], raw_entry)
        edge_where = f"{where}: edge `{edge_name}`"
        if owner_err := _validate_safe_identifier(entry.get("owner_repo"), "owner_repo"):
            found.append(f"{edge_where}: {owner_err}")
        ic = entry.get("interaction_class")
        if not isinstance(ic, str) or ic not in INTERACTION_CLASSES:
            found.append(f"{edge_where}: invalid `interaction_class`")
        digest = entry.get("contract_digest")
        if not isinstance(digest, str) or JCS_DIGEST_RE.fullmatch(digest) is None:
            found.append(f"{edge_where}: invalid `contract_digest`")
        stage = entry.get("sealed_stage")
        if not isinstance(stage, str) or stage not in SEALED_STAGES:
            found.append(f"{edge_where}: invalid `sealed_stage`")
        updated_at = entry.get("updated_at")
        if not isinstance(updated_at, str) or RFC3339_UTC_RE.fullmatch(updated_at) is None:
            found.append(f"{edge_where}: invalid `updated_at` (expected RFC 3339 UTC)")
        else:
            try:
                datetime.fromisoformat(updated_at)
            except ValueError:
                found.append(f"{edge_where}: invalid `updated_at` timestamp")
        anchor_ref = entry.get("anchor_ref")
        if anchor_ref is not None:
            if anchor_err := _validate_anchor_ref(anchor_ref):
                found.append(f"{edge_where}: {anchor_err}")
        elif stage == "post_merge":
            found.append(f"{edge_where}: missing `anchor_ref` for `post_merge`")
        for key, val in entry.items():
            if key.endswith(("_path", "_paths")):
                paths_to_check = cast(list[object], val) if isinstance(val, list) else [val]
                for p in paths_to_check:
                    if p_err := _validate_rel_posix_path(p, root, check_disk=False):
                        found.append(f"{edge_where}.{key}: {p_err}")
    return found, obj


def validate_spec_meta(
    spec_dir: Path, root: Path, label: str
) -> tuple[list[str], dict[str, object] | None]:
    """Validate `specs/<feature>/spec.meta.json` when present."""
    meta_path = spec_dir / SPEC_META_FILENAME
    where = f"{label}/{SPEC_META_FILENAME}"
    if meta_path.is_symlink() or os.path.islink(meta_path) or _has_symlink_between(root, meta_path):
        return [f"{where}: symlinked `{SPEC_META_FILENAME}` or parent is not allowed"], None
    if not meta_path.exists():
        return [], None
    problems, obj = _read_checked_json_file(meta_path, root, where)
    if problems or obj is None:
        return problems, None

    found: list[str] = []
    for req_key in META_REQUIRED_KEYS:
        if req_key not in obj:
            found.append(f"{where}: missing required field `{req_key}`")

    if "schema_version" in obj and obj.get("schema_version") != SCHEMA_VERSION_META:
        found.append(f"{where}: `schema_version` must be `{SCHEMA_VERSION_META}`")

    corr_id: str | None = None
    if "correlation_id" in obj:
        raw_corr = obj["correlation_id"]
        if not isinstance(raw_corr, str) or CORRELATION_ID_RE.fullmatch(raw_corr) is None:
            found.append(f"{where}: invalid `correlation_id`")
        else:
            corr_id = raw_corr

    if "role" in obj:
        role = obj["role"]
        if not isinstance(role, str) or role not in META_ROLES:
            found.append(f"{where}: invalid `role` (expected producer, consumer or hybrid)")

    ic: str | None = None
    if "interaction_class" in obj:
        raw_ic = obj["interaction_class"]
        if not isinstance(raw_ic, str) or raw_ic not in INTERACTION_CLASSES:
            found.append(f"{where}: invalid `interaction_class`")
        else:
            ic = raw_ic

    if "topology_mode" in obj:
        topo = obj["topology_mode"]
        if not isinstance(topo, str) or topo not in TOPOLOGY_MODES:
            found.append(f"{where}: invalid `topology_mode`")

    touched_edges: list[str] = []
    if "touched_edges" in obj:
        raw_touched = obj["touched_edges"]
        if not isinstance(raw_touched, list) or not raw_touched:
            found.append(f"{where}: `touched_edges` must be a non-empty list")
        else:
            for item in cast(list[object], raw_touched):
                if not isinstance(item, str) or KEBAB_RE.fullmatch(item) is None:
                    found.append(f"{where}: invalid edge `{item!r}` in `touched_edges`")
                else:
                    touched_edges.append(item)

    if "depends_on" in obj:
        found.extend(_validate_depends_on_graph(obj["depends_on"], touched_edges, corr_id, where))

    target_digest: str | None = None
    if "target_contract_digest" in obj:
        raw_digest = obj["target_contract_digest"]
        if not isinstance(raw_digest, str) or JCS_DIGEST_RE.fullmatch(raw_digest) is None:
            found.append(f"{where}: invalid `target_contract_digest`")
        else:
            target_digest = raw_digest

    if "security_threat_delta" in obj:
        delta = obj["security_threat_delta"]
        if not isinstance(delta, str) or delta not in SECURITY_THREAT_DELTAS:
            found.append(f"{where}: invalid `security_threat_delta`")

    if "base_contract_digest" in obj and obj["base_contract_digest"] is not None:
        base_digest = obj["base_contract_digest"]
        if not isinstance(base_digest, str) or JCS_DIGEST_RE.fullmatch(base_digest) is None:
            found.append(f"{where}: invalid `base_contract_digest`")

    if (
        "owner_repo" in obj
        and obj["owner_repo"] is not None
        and (owner_err := _validate_safe_identifier(obj["owner_repo"], "owner_repo"))
    ):
        found.append(f"{where}: {owner_err}")

    for path_key, check_disk in (("handoff_path", False), ("semantic_contract_path", True)):
        if (
            path_key in obj
            and obj[path_key] is not None
            and (p_err := _validate_rel_posix_path(obj[path_key], root, check_disk=check_disk))
        ):
            found.append(f"{where}: `{path_key}`: {p_err}")

    if "affected_paths" in obj and obj["affected_paths"] is not None:
        raw_affected = obj["affected_paths"]
        if not isinstance(raw_affected, list):
            found.append(f"{where}: `affected_paths` must be a list of relative POSIX paths")
        else:
            for item in cast(list[object], raw_affected):
                if p_err := _validate_rel_posix_path(item, root, check_disk=False):
                    found.append(f"{where}: `affected_paths`: {p_err}")

    if ic == "bidirectional":
        rb = obj.get("rollback_order")
        if not isinstance(rb, list) or not rb:
            found.append(f"{where}: `bidirectional` requires non-empty `rollback_order`")
        else:
            for item in cast(list[object], rb):
                if not isinstance(item, str) or KEBAB_RE.fullmatch(item) is None:
                    found.append(f"{where}: invalid kebab-case item `{item!r}` in `rollback_order`")

    elif ic == "fanout_1_to_n":
        profile = obj.get("conformance_profile")
        if not isinstance(profile, str) or KEBAB_RE.fullmatch(profile) is None:
            found.append(
                f"{where}: `fanout_1_to_n` requires non-empty kebab-case `conformance_profile`"
            )
        stage = obj.get("wave_stage")
        if not isinstance(stage, str) or stage not in WAVE_STAGES:
            found.append(f"{where}: `fanout_1_to_n` requires `wave_stage` in {{canary, rollout}}")
        elif stage == "rollout":
            canary = obj.get("canary_digest")
            if not isinstance(canary, str) or JCS_DIGEST_RE.fullmatch(canary) is None:
                found.append(f"{where}: `wave_stage == rollout` requires valid `canary_digest`")
        if "canary_digest" in obj and obj["canary_digest"] is not None and stage != "rollout":
            canary = obj["canary_digest"]
            if not isinstance(canary, str) or JCS_DIGEST_RE.fullmatch(canary) is None:
                found.append(f"{where}: invalid `canary_digest`")

    elif ic == "semantic_state":
        sem_obj: dict[str, object] | None = None
        if "semantic_contract" in obj and obj["semantic_contract"] is not None:
            if not isinstance(obj["semantic_contract"], dict):
                found.append(f"{where}: `semantic_contract` must be a JSON object")
            else:
                sem_obj = cast(dict[str, object], obj["semantic_contract"])
        elif "semantic_contract_path" in obj and obj["semantic_contract_path"] is not None:
            sem_rel = obj["semantic_contract_path"]
            if isinstance(sem_rel, str) and (
                _validate_rel_posix_path(sem_rel, root, check_disk=True) is None
            ):
                sem_problems, sem_loaded = _read_checked_json_file(
                    root / sem_rel, root, f"{where} ({sem_rel})"
                )
                found.extend(sem_problems)
                sem_obj = sem_loaded
        else:
            found.append(
                f"{where}: `semantic_state` requires `semantic_contract` "
                "or `semantic_contract_path`"
            )

        if sem_obj is not None:
            odcs = sem_obj.get("odcs_lite")
            if not isinstance(odcs, dict) or not odcs:
                found.append(f"{where}: `semantic_state` requires non-empty `odcs_lite` object")
            states = sem_obj.get("states")
            enums = sem_obj.get("enums")
            has_states = (isinstance(states, list) and len(cast(list[object], states)) > 0) or (
                isinstance(states, dict) and len(cast(dict[str, object], states)) > 0
            )
            has_enums = (isinstance(enums, list) and len(cast(list[object], enums)) > 0) or (
                isinstance(enums, dict) and len(cast(dict[str, object], enums)) > 0
            )
            if not has_states and not has_enums:
                found.append(f"{where}: `semantic_state` requires non-empty `states` or `enums`")
            scenarios = sem_obj.get("approved_scenarios")
            if not isinstance(scenarios, list) or not scenarios:
                found.append(
                    f"{where}: `semantic_state` requires non-empty `approved_scenarios` list"
                )
            elif target_digest is not None:
                actual_digest = jcs_sha256_v1(sem_obj)
                if actual_digest != target_digest:
                    found.append(
                        f"{where}: `target_contract_digest` ({target_digest}) does not match "
                        f"semantic contract digest ({actual_digest})"
                    )

    return found, obj


def _check_stale_base_digest(
    meta_obj: Mapping[str, object],
    lock_obj: Mapping[str, object],
    where: str,
) -> list[str]:
    base_digest = meta_obj.get("base_contract_digest")
    if not isinstance(base_digest, str) or not base_digest:
        return []
    raw_edges = lock_obj.get("edges")
    raw_touched = meta_obj.get("touched_edges")
    if not isinstance(raw_edges, dict) or not isinstance(raw_touched, list):
        return []
    edges = cast(dict[str, object], raw_edges)
    problems: list[str] = []
    for edge in cast(list[object], raw_touched):
        if not isinstance(edge, str) or edge not in edges:
            continue
        raw_entry = edges[edge]
        if not isinstance(raw_entry, dict):
            continue
        locked = cast(dict[str, object], raw_entry).get("contract_digest")
        if isinstance(locked, str) and locked != base_digest:
            problems.append(
                f"{where}: stale base_contract_digest for edge '{edge}' "
                f"(lock has {locked}, spec declares {base_digest})"
            )
    return problems


def _read_ecosystem_from_harness_toml(root: Path) -> dict[str, object]:
    dotdir_path = root / ".harness" / "config.toml"
    legacy_path = root / "harness.toml"
    toml_path = dotdir_path if (dotdir_path.exists() or dotdir_path.is_symlink()) else legacy_path
    if not toml_path.is_file() or toml_path.is_symlink() or os.path.islink(toml_path):
        return {}
    try:
        data = tomllib.loads(read_document(toml_path))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    eco = data.get("ecosystem")
    return cast(dict[str, object], eco) if isinstance(eco, dict) else {}


def _atomic_write_lf(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(normalized)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def seal_lock(
    spec_dir: Path,
    anchor_ref: str,
    *,
    root: Path,
    lock_file: Path | None = None,
    updated_at: str | None = None,
) -> tuple[int, str]:
    """Seal post-merge `.spec-lock.json` entries for `spec_dir`."""
    if not spec_dir.is_dir():
        return 1, f"SPEC INVALID: {display(spec_dir, root)} does not exist"
    label = display(spec_dir, root)
    meta_problems, meta_obj = validate_spec_meta(spec_dir, root, label)
    if meta_problems or meta_obj is None:
        detail = (
            "; ".join(meta_problems) if meta_problems else f"{label}: missing {SPEC_META_FILENAME}"
        )
        return 1, f"SEAL FAILED: {detail}"

    if anchor_err := _validate_anchor_ref(anchor_ref):
        return 1, f"SEAL FAILED: {anchor_err}"

    if updated_at is None:
        effective_updated_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        if RFC3339_UTC_RE.fullmatch(updated_at) is None:
            return 1, "SEAL FAILED: invalid --updated-at (expected RFC 3339 UTC)"
        try:
            datetime.fromisoformat(updated_at)
        except ValueError:
            return 1, "SEAL FAILED: invalid --updated-at timestamp"
        effective_updated_at = updated_at

    if lock_file is not None:
        if (
            lock_file.is_symlink()
            or os.path.islink(lock_file)
            or _has_symlink_between(root, lock_file)
        ):
            return 1, "SEAL FAILED: symlinked lock file is not allowed"
        try:
            lock_file.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return 1, "SEAL FAILED: lock file escapes repository root"
        target_lock = lock_file
    else:
        target_lock = root / SPEC_LOCK_FILENAME
        if (
            target_lock.is_symlink()
            or os.path.islink(target_lock)
            or _has_symlink_between(root, target_lock)
        ):
            return 1, "SEAL FAILED: symlinked lock file is not allowed"

    existing_edges: dict[str, object] = {}
    if target_lock.exists() or target_lock.is_symlink() or os.path.islink(target_lock):
        lock_problems, existing_lock = validate_spec_lock(root, target_lock)
        if lock_problems or existing_lock is None:
            return 1, f"SEAL FAILED: {'; '.join(lock_problems)}"
        stale = _check_stale_base_digest(meta_obj, existing_lock, f"{label}/{SPEC_META_FILENAME}")
        if stale:
            return 1, f"SEAL FAILED: {'; '.join(stale)}"
        raw_edges = existing_lock.get("edges")
        if isinstance(raw_edges, dict):
            existing_edges = dict(cast(dict[str, object], raw_edges))

    eco = _read_ecosystem_from_harness_toml(root)
    eco_name = eco.get("name")
    meta_owner = meta_obj.get("owner_repo")
    if isinstance(eco_name, str) and eco_name.strip():
        owner_repo = eco_name.strip()
    elif isinstance(meta_owner, str) and meta_owner.strip():
        owner_repo = meta_owner.strip()
    else:
        owner_repo = spec_dir.name

    touched = cast(list[str], meta_obj["touched_edges"])
    ic = cast(str, meta_obj["interaction_class"])
    digest = cast(str, meta_obj["target_contract_digest"])
    for edge in touched:
        existing_edges[edge] = {
            "owner_repo": owner_repo,
            "interaction_class": ic,
            "contract_digest": digest,
            "anchor_ref": anchor_ref,
            "sealed_stage": "post_merge",
            "updated_at": effective_updated_at,
        }

    lock_payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION_LOCK,
        "edges": {k: existing_edges[k] for k in sorted(existing_edges)},
    }
    if _has_symlink_between(root, target_lock):
        return 1, "SEAL FAILED: symlinked lock file is not allowed"
    _atomic_write_lf(target_lock, json.dumps(lock_payload, indent=2, ensure_ascii=False) + "\n")
    return (
        0,
        f"LOCK SEALED: {display(target_lock, root)} ({len(touched)} edge(s), anchor={anchor_ref})",
    )


def render_ecosystem_index(root: Path) -> str:
    """Project deterministic `docs/context/ecosystem-contracts.md` from [ecosystem] + lock."""
    eco = _read_ecosystem_from_harness_toml(root)
    lines: list[str] = [
        ECOSYSTEM_INDEX_MARKER,
        "# Ecosystem Contracts Index",
        "",
        "> Generated automatically from `harness.toml` (`[ecosystem]`) and `.spec-lock.json`. "
        "Do not edit manually; run `python scripts/harness/validate_spec.py "
        "--render-ecosystem-index --write`.",
        "",
        "## Topology",
        "",
    ]
    if eco:
        for key in (
            "name",
            "role",
            "control_repo",
            "peers",
            "owned_edges",
            "consumed_edges",
            "communicates_with",
            "conformance_profiles",
            "contracts",
        ):
            if key not in eco:
                continue
            val = eco[key]
            if isinstance(val, list):
                items = ", ".join(f"`{x}`" for x in cast(list[object], val)) or "_none_"
                lines.append(f"- **{key}:** {items}")
            else:
                lines.append(f"- **{key}:** `{val}`")
    else:
        lines.append("- _No `[ecosystem]` configuration found in `harness.toml`._")

    lines.extend(["", "## Sealed Edges", ""])
    lock_problems, lock_obj = validate_spec_lock(root)
    raw_edges = lock_obj.get("edges") if (not lock_problems and lock_obj is not None) else None
    if isinstance(raw_edges, dict) and raw_edges:
        lines.extend(
            [
                "| Edge | Owner Repo | Class | Contract Digest | Stage | Anchor | Updated At |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        edges = cast(dict[str, object], raw_edges)
        for edge_name in sorted(edges):
            raw_entry = edges[edge_name]
            if not isinstance(raw_entry, dict):
                continue
            entry = cast(dict[str, object], raw_entry)
            anchor = entry.get("anchor_ref") or "-"
            lines.append(
                f"| `{edge_name}` | `{entry.get('owner_repo', '')}` | "
                f"`{entry.get('interaction_class', '')}` | "
                f"`{entry.get('contract_digest', '')}` | "
                f"`{entry.get('sealed_stage', '')}` | `{anchor}` | "
                f"`{entry.get('updated_at', '')}` |"
            )
    else:
        lines.append("_No sealed edges in `.spec-lock.json`._")
    lines.append("")
    return "\n".join(lines)


def validate_ecosystem_index(root: Path) -> list[str]:
    """Fail if `docs/context/ecosystem-contracts.md` has the generated marker and drifted."""
    index_path = root / ECOSYSTEM_INDEX_REL
    rel = ECOSYSTEM_INDEX_REL.as_posix()
    if (
        index_path.is_symlink()
        or os.path.islink(index_path)
        or _has_symlink_between(root, index_path)
    ):
        return [f"{rel}: symlinked ecosystem index is not allowed"]
    if not index_path.exists():
        return []
    try:
        index_path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return [f"{rel}: path escapes repository root"]
    if not index_path.is_file():
        return [f"{rel}: must be a regular file"]
    try:
        raw_text = read_document(index_path)
    except (OSError, UnicodeDecodeError):
        return [f"{rel}: not valid UTF-8 text; save it as UTF-8"]
    if ECOSYSTEM_INDEX_MARKER not in raw_text:
        return []
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    expected = render_ecosystem_index(root)
    if normalized != expected:
        return [
            f"{rel}: generated ecosystem index is out of sync (manual edit or drift detected); "
            "regenerate automatically with `python scripts/harness/validate_spec.py "
            "--render-ecosystem-index --write` without manual edits"
        ]
    return []


def estimate_tokens(text: str) -> int:
    """Deterministic token estimate (D4) for Handoff Brief budget enforcement."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    if not norm:
        return 0
    return max((len(norm) + 3) // 4, math.ceil(len(norm.split()) * 1.35))


def _check_handoff_text(text: str, expected_digest: str, label: str) -> list[str]:
    problems: list[str] = []
    tokens = estimate_tokens(text)
    if tokens > HANDOFF_MAX_TOKENS:
        problems.append(
            f"{label}: handoff exceeds {HANDOFF_MAX_TOKENS} token limit (estimated {tokens} tokens)"
        )

    for line_no, line in enumerate(text.splitlines(), start=1):
        if HANDOFF_ABS_PATH_RE.search(line):
            problems.append(f"{label}:{line_no}: local absolute path is not allowed in handoff")
        for rule_name, pattern in _SECRET_PATTERNS:
            if pattern.search(line):
                problems.append(f"{label}:{line_no}: secret pattern detected ({rule_name})")
                break
        if HANDOFF_ECHOLEAK_RE.search(line):
            problems.append(f"{label}:{line_no}: active EchoLeak markup is not allowed in handoff")

    if expected_digest:
        found_digests = HANDOFF_DIGEST_RE.findall(text)
        if not found_digests:
            problems.append(f"{label}: missing `target_contract_digest` ({expected_digest})")
        elif any(digest != expected_digest for digest in found_digests):
            problems.append(
                f"{label}: contract digest mismatch with `{SPEC_META_FILENAME}` "
                f"(expected {expected_digest})"
            )
    return problems


def validate_handoff_file(path: Path, expected_digest: str, label: str) -> list[str]:
    """Validate one `handoff-<target_repo>.md` against digest, size and safety rules."""
    if path.is_symlink() or os.path.islink(path):
        return [f"{label}: symlinked handoff file is not allowed"]
    try:
        text = read_document(path)
    except (OSError, UnicodeDecodeError):
        return [f"{label}: not valid UTF-8 text; save it as UTF-8"]
    return _check_handoff_text(text, expected_digest, label)


def _extract_out_of_scope_lines(req_text: str) -> list[str]:
    items: list[str] = []
    in_section = False
    for _, line, fenced in iter_lines(req_text):
        if fenced:
            continue
        if OUT_OF_SCOPE_HEADING.match(line):
            in_section = True
            continue
        if in_section and HEADING.match(line):
            break
        if in_section and line.strip():
            items.append(line.strip())
    return items


def _render_handoff_markdown(
    target_repo: str,
    meta_obj: Mapping[str, object],
    delta_lines: Sequence[str],
    criteria_lines: Sequence[str],
    preserved_lines: Sequence[str],
) -> str:
    touched = ", ".join(f"`{e}`" for e in cast(list[str], meta_obj["touched_edges"]))
    header = [
        f"# Handoff Brief: {target_repo}",
        "",
        f"- **correlation_id:** `{meta_obj['correlation_id']}`",
        f"- **role:** `{meta_obj['role']}`",
        f"- **interaction_class:** `{meta_obj['interaction_class']}`",
        f"- **topology_mode:** `{meta_obj['topology_mode']}`",
        f"- **touched_edges:** {touched}",
        f"- **target_contract_digest:** `{meta_obj['target_contract_digest']}`",
        f"- **security_threat_delta:** `{meta_obj['security_threat_delta']}`",
        "",
        "## Resumo do Delta",
        "",
        *(
            delta_lines
            if delta_lines
            else [f"- Atualização de contrato `{meta_obj['correlation_id']}`."]
        ),
        "",
        "## Critérios EARS para o Consumidor",
        "",
    ]
    footer = [
        "",
        "## Superfícies Preservadas",
        "",
        *preserved_lines,
        "",
    ]

    kept = list(criteria_lines) if criteria_lines else ["- Nenhum critério EARS extraído."]
    candidate = "\n".join([*header, *kept, *footer])
    while estimate_tokens(candidate) > HANDOFF_MAX_TOKENS and len(kept) > 1:
        kept.pop()
        truncated = [*kept, "- ... (truncated to fit 1500-token budget)"]
        candidate = "\n".join([*header, *truncated, *footer])
    return candidate


def emit_handoff(
    spec_dir: Path,
    target_repo: str,
    *,
    root: Path,
    write: bool = False,
) -> tuple[int, str]:
    """Generate and validate an extractive Handoff Brief (`<= 1500` tokens)."""
    if KEBAB_RE.fullmatch(target_repo) is None:
        return 1, f"HANDOFF FAILED: invalid --target-repo `{target_repo}` (expected kebab-case)"
    if not spec_dir.is_dir():
        return 1, f"SPEC INVALID: {display(spec_dir, root)} does not exist"

    label = display(spec_dir, root)
    meta_problems, meta_obj = validate_spec_meta(spec_dir, root, label)
    if meta_problems or meta_obj is None:
        detail = (
            "; ".join(meta_problems) if meta_problems else f"{label}: missing {SPEC_META_FILENAME}"
        )
        return 1, f"HANDOFF FAILED: {detail}"

    lock_file = root / SPEC_LOCK_FILENAME
    if lock_file.exists() or lock_file.is_symlink() or os.path.islink(lock_file):
        lock_problems, lock_obj = validate_spec_lock(root)
        if lock_problems:
            return 1, f"HANDOFF FAILED: {'; '.join(lock_problems)}"
        if lock_obj is not None:
            stale = _check_stale_base_digest(meta_obj, lock_obj, f"{label}/{SPEC_META_FILENAME}")
            if stale:
                return 1, f"HANDOFF FAILED: {'; '.join(stale)}"

    delta_lines: list[str] = []
    criteria_lines: list[str] = []
    preserved_lines: list[str] = []
    req_path = spec_dir / "requirements.md"
    if req_path.is_file():
        try:
            req_text = read_document(req_path)
        except (OSError, UnicodeDecodeError):
            return 1, f"HANDOFF FAILED: {label}/requirements.md: not valid UTF-8 text"
        req_problems, _ = validate_requirements_text(req_text, f"{label}/requirements.md")
        if req_problems:
            return 1, f"HANDOFF FAILED: {'; '.join(req_problems)}"
        reqs = parse_requirements(req_text)
        for req in reqs:
            delta_lines.append(f"- {req.title}")
            for crit in req.criteria:
                num = req.number or "?"
                criteria_lines.append(f"- **{num}.{crit.number}:** {crit.text}")
        preserved_lines.extend(_extract_out_of_scope_lines(req_text))
    preserved_lines.append(
        "- Contratos e arestas não listados em `touched_edges` permanecem preservados."
    )

    rendered = _render_handoff_markdown(
        target_repo, meta_obj, delta_lines, criteria_lines, preserved_lines
    )
    target_digest = cast(str, meta_obj["target_contract_digest"])
    handoff_name = f"handoff-{target_repo}.md"
    handoff_label = f"{label}/{handoff_name}"
    mem_problems = _check_handoff_text(rendered, target_digest, handoff_label)
    if mem_problems:
        return 1, f"HANDOFF FAILED: {'; '.join(mem_problems)}"

    if not write:
        return 0, rendered

    target_path = spec_dir / handoff_name
    if (
        target_path.is_symlink()
        or os.path.islink(target_path)
        or _has_symlink_between(root, target_path)
    ):
        return 1, f"HANDOFF FAILED: {handoff_label}: symlinked handoff file is not allowed"
    _atomic_write_lf(target_path, rendered)
    disk_problems = validate_handoff_file(target_path, target_digest, handoff_label)
    if disk_problems:
        return 1, f"HANDOFF FAILED: {'; '.join(disk_problems)}"
    return 0, f"HANDOFF WRITTEN: {handoff_label}"


def _is_protected_path(raw_path: str) -> bool:
    norm = raw_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    raw_parts = [part for part in norm.split("/") if part]
    if not raw_parts:
        return False
    norm_parts = [part.rstrip(". ").lower() for part in raw_parts]
    if norm_parts[-1] in PROTECTED_BASENAMES:
        return True
    joined = "/".join(norm_parts)
    if joined in PROTECTED_EXACT_PATHS:
        return True
    return any(joined.startswith(prefix) for prefix in PROTECTED_PATH_PREFIXES)


def _design_has_security_section(spec_dir: Path, root: Path) -> tuple[bool, str]:
    design_path = spec_dir / "design.md"
    if (
        design_path.is_symlink()
        or os.path.islink(design_path)
        or _has_symlink_between(root, design_path)
    ):
        return False, "design.md is a symlink"
    if not design_path.is_file():
        return True, "design.md not present yet"
    try:
        design_text = read_document(design_path)
    except (OSError, UnicodeDecodeError):
        return False, "design.md is not valid UTF-8"
    if has_heading(design_text, SECURITY_HEADING):
        return True, "design.md includes `## Segurança`"
    return False, "design.md is missing `## Segurança` (or `## Threat Model`)"


def evaluate_risk_tier(spec_dir: Path, root: Path | None = None) -> RiskTierResult:
    """Fail-closed risk tier classifier (`TIER_1_HOTL` vs `TIER_2_HITL`)."""
    effective_root = find_repo_root(spec_dir) if root is None else root
    label = display(spec_dir, effective_root)
    design_ok, design_detail = _design_has_security_section(spec_dir, effective_root)

    meta_path = spec_dir / SPEC_META_FILENAME
    if not meta_path.exists() and not meta_path.is_symlink() and not os.path.islink(meta_path):
        return RiskTierResult(
            tier=RISK_TIER_HITL,
            preconditions=(
                RiskPrecondition("P1", False, f"missing `{SPEC_META_FILENAME}`"),
                RiskPrecondition("P2", False, "no valid `spec.meta.json`"),
                RiskPrecondition("P3", False, f"no valid `spec.meta.json` ({design_detail})"),
                RiskPrecondition("P4", False, "no valid `spec.meta.json`"),
                RiskPrecondition("P5", False, "no valid `spec.meta.json`"),
            ),
        )

    meta_problems, meta_obj = validate_spec_meta(spec_dir, effective_root, label)
    if meta_problems or meta_obj is None:
        summary = "; ".join(meta_problems) if meta_problems else "invalid `spec.meta.json`"
        return RiskTierResult(
            tier=RISK_TIER_HITL,
            preconditions=(
                RiskPrecondition("P1", False, f"invalid `{SPEC_META_FILENAME}`: {summary}"),
                RiskPrecondition("P2", False, "invalid `spec.meta.json`"),
                RiskPrecondition("P3", False, f"invalid `spec.meta.json` ({design_detail})"),
                RiskPrecondition("P4", False, "invalid `spec.meta.json`"),
                RiskPrecondition("P5", False, "invalid `spec.meta.json`"),
            ),
        )

    # P1: consumer role + sealed digest + lock consistency + fanout rollout canary_digest
    p1_issues: list[str] = []
    role = meta_obj.get("role")
    if role != "consumer":
        p1_issues.append(f"role={role!r} (requires 'consumer')")
    target_digest = meta_obj.get("target_contract_digest")
    if not isinstance(target_digest, str) or JCS_DIGEST_RE.fullmatch(target_digest) is None:
        p1_issues.append("unsealed `target_contract_digest`")
    ic = meta_obj.get("interaction_class")
    if ic == "fanout_1_to_n":
        stage = meta_obj.get("wave_stage")
        canary = meta_obj.get("canary_digest")
        if stage != "rollout":
            p1_issues.append(f"fanout_1_to_n wave_stage={stage!r} (requires 'rollout')")
        elif not isinstance(canary, str) or JCS_DIGEST_RE.fullmatch(canary) is None:
            p1_issues.append("missing sealed `canary_digest`")
        elif canary != target_digest:
            p1_issues.append("`canary_digest` does not match `target_contract_digest`")
    lock_file = effective_root / SPEC_LOCK_FILENAME
    if lock_file.exists() or lock_file.is_symlink() or os.path.islink(lock_file):
        lock_problems, lock_obj = validate_spec_lock(effective_root)
        if lock_problems or lock_obj is None:
            p1_issues.append("invalid `.spec-lock.json`")
        else:
            stale = _check_stale_base_digest(meta_obj, lock_obj, label)
            if stale:
                p1_issues.extend(stale)
            raw_edges = lock_obj.get("edges")
            touched = meta_obj.get("touched_edges")
            if isinstance(raw_edges, dict) and isinstance(touched, list):
                edges_map = cast(dict[str, object], raw_edges)
                for edge in cast(list[object], touched):
                    if isinstance(edge, str) and edge in edges_map:
                        entry = edges_map[edge]
                        if isinstance(entry, dict):
                            locked = cast(dict[str, object], entry).get("contract_digest")
                            if locked != target_digest:
                                p1_issues.append(
                                    f"edge `{edge}` digest differs from `.spec-lock.json`"
                                )
    p1 = RiskPrecondition(
        "P1",
        not p1_issues,
        "confined consumer with sealed digest" if not p1_issues else "; ".join(p1_issues),
    )

    # P2: new_public_surface == false and touches_auth_or_collections == false
    p2_issues: list[str] = []
    if meta_obj.get("new_public_surface") is not False:
        p2_issues.append("`new_public_surface` must be false")
    if meta_obj.get("touches_auth_or_collections") is not False:
        p2_issues.append("`touches_auth_or_collections` must be false")
    p2 = RiskPrecondition(
        "P2",
        not p2_issues,
        "no new public surface or auth/collections touch"
        if not p2_issues
        else "; ".join(p2_issues),
    )

    # P3: security_threat_delta == "none" and design.md ## Segurança if present
    p3_issues: list[str] = []
    if meta_obj.get("security_threat_delta") != "none":
        p3_issues.append(
            f"`security_threat_delta`={meta_obj.get('security_threat_delta')!r} (requires 'none')"
        )
    if not design_ok:
        p3_issues.append(design_detail)
    p3 = RiskPrecondition(
        "P3",
        not p3_issues,
        f"security_threat_delta='none' and {design_detail}"
        if not p3_issues
        else "; ".join(p3_issues),
    )

    # P4: affected_paths excludes protected paths and destructive_migration == false
    p4_issues: list[str] = []
    raw_affected = meta_obj.get("affected_paths")
    if not isinstance(raw_affected, list) or len(cast(list[object], raw_affected)) == 0:
        p4_issues.append("`affected_paths` must be declared as a non-empty list")
    else:
        for item in cast(list[object], raw_affected):
            if (
                not isinstance(item, str)
                or _validate_rel_posix_path(item, effective_root, check_disk=False) is not None
            ):
                p4_issues.append(f"invalid path `{item!r}` in `affected_paths`")
            elif _is_protected_path(item):
                p4_issues.append(f"touches protected path `{item}`")
    if meta_obj.get("destructive_migration") is not False:
        p4_issues.append("`destructive_migration` must be false")
    p4 = RiskPrecondition(
        "P4",
        not p4_issues,
        "affected_paths confined and destructive_migration=false"
        if not p4_issues
        else "; ".join(p4_issues),
    )

    # P5: change_type == "additive" and reversible == true
    p5_issues: list[str] = []
    if meta_obj.get("change_type") != "additive":
        p5_issues.append(f"`change_type`={meta_obj.get('change_type')!r} (requires 'additive')")
    if meta_obj.get("reversible") is not True:
        p5_issues.append("`reversible` must be true")
    p5 = RiskPrecondition(
        "P5",
        not p5_issues,
        "additive and reversible change" if not p5_issues else "; ".join(p5_issues),
    )

    preconditions = (p1, p2, p3, p4, p5)
    tier = RISK_TIER_HOTL if all(p.passed for p in preconditions) else RISK_TIER_HITL
    return RiskTierResult(tier=tier, preconditions=preconditions)


def is_not_started(spec: Path) -> bool:
    """ADR-0003: the folder exists but holds nothing yet."""
    return not any(spec.iterdir())


def has_valid_review_verdict(text: str) -> bool:
    """Return True if `progress.md` has an affirmative `VEREDITO: PASS` outside comments/fences."""
    non_fenced = "\n".join(line for _, line, fenced in iter_lines(text) if not fenced)
    cleaned = HTML_COMMENT_RE.sub(" ", non_fenced)
    for line in cleaned.splitlines():
        if not VERDICT_PASS_RE.search(line):
            continue
        if UNCHECKED_ITEM_RE.match(line):
            continue
        if NEXT_STEP_RE.match(line):
            continue
        if VERDICT_FAIL_RE.search(line):
            continue
        if PENDING_VERDICT_RE.search(line):
            continue
        return True
    return False


def validate_review_marker(
    spec_dir: Path, tasks: Sequence[Task], label: str | None = None
) -> list[str]:
    """Require `VEREDITO: PASS` in `progress.md` once all mandatory tasks are complete."""
    if not tasks or spec_dir.name in LEGACY_EXEMPT_SPECS:
        return []
    required = [task for task in tasks if not task.optional]
    if not required or any(not task.done for task in required):
        return []
    where = f"{label}/progress.md" if label else "progress.md"
    progress_path = spec_dir / "progress.md"
    if not progress_path.is_file():
        return [
            f"{where}: missing file; completed spec requires VEREDITO: PASS from independent review"
        ]
    try:
        text = read_document(progress_path)
    except UnicodeDecodeError:
        return [f"{where}: not valid UTF-8 text; save it as UTF-8"]
    if has_valid_review_verdict(text):
        return []
    return [f"{where}: missing 'VEREDITO: PASS' marker for completed spec"]


def validate_spec_dir(path: Path, label: str | None = None, root: Path | None = None) -> list[str]:
    """Validate one spec folder; problems are prefixed with `label` (default: the path)."""
    prefix = path.as_posix() if label is None else label
    if not path.is_dir():
        return [f"{prefix}: spec folder does not exist"]
    if is_not_started(path):
        return []
    repo_root = find_repo_root(path) if root is None else root
    problems: list[str] = []
    texts: dict[str, str] = {}
    for name in ("requirements.md", "design.md", "tasks.md"):
        if (path / name).is_file():
            try:
                texts[name] = read_document(path / name)
            except UnicodeDecodeError:
                problems.append(f"{prefix}/{name}: not valid UTF-8 text; save it as UTF-8")
    known: set[str] | None = None
    if (path / "requirements.md").is_file():
        if "requirements.md" in texts:
            found, known = validate_requirements_text(
                texts["requirements.md"], f"{prefix}/requirements.md"
            )
            problems += found
    elif not (path / "bugfix.md").is_file():
        problems.append(
            f"{prefix}: requirements.md is missing (bugfix specs use bugfix.md); write the "
            "Specify phase before design.md, tasks.md or progress.md"
        )
    if "design.md" in texts:
        problems += validate_design_text(texts["design.md"], f"{prefix}/design.md")
    if "tasks.md" in texts:
        tasks_problems = validate_tasks_text(texts["tasks.md"], known, f"{prefix}/tasks.md")
        problems += tasks_problems
        if not tasks_problems:
            problems += validate_review_marker(path, parse_tasks(texts["tasks.md"]), prefix)

    meta_problems, meta_obj = validate_spec_meta(path, repo_root, prefix)
    problems += meta_problems
    expected_handoff_digest = ""
    if meta_obj is not None:
        raw_td = meta_obj.get("target_contract_digest")
        if isinstance(raw_td, str) and JCS_DIGEST_RE.fullmatch(raw_td) is not None:
            expected_handoff_digest = raw_td
    for handoff_path in sorted(path.glob("handoff-*.md")):
        problems += validate_handoff_file(
            handoff_path, expected_handoff_digest, f"{prefix}/{handoff_path.name}"
        )
    lock_file = repo_root / SPEC_LOCK_FILENAME
    if lock_file.exists() or lock_file.is_symlink() or os.path.islink(lock_file):
        lock_problems, lock_obj = validate_spec_lock(repo_root)
        problems += lock_problems
        if meta_obj is not None and lock_obj is not None:
            problems += _check_stale_base_digest(
                meta_obj, lock_obj, f"{prefix}/{SPEC_META_FILENAME}"
            )
    return problems


def find_repo_root(start: Path) -> Path:
    """Nearest folder at or above `start` that contains `.git` (dir or worktree file).

    Falls back to `start` itself when no `.git` exists above it.
    """
    current = start.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return current


def display(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def report(results: Mapping[str, Sequence[str]]) -> int:
    failed = False
    for label, problems in results.items():
        if not problems:
            print(f"SPEC VALID: {label}")
            continue
        failed = True
        print(f"SPEC INVALID: {label} ({len(problems)} problem(s))")
        for problem in problems:
            print(f"  {problem}")
    if failed:
        print("--- fix hint ---")
        print(HINT)
    return 1 if failed else 0


def discover_specs(root: Path) -> list[Path]:
    specs_dir = root / SPECS_DIRNAME
    if not specs_dir.is_dir():
        return []
    return sorted(
        p for p in specs_dir.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))
    )


def _section_lines(text: str, heading_pattern: re.Pattern[str]) -> list[str]:
    """Return non-fenced lines belonging to the first section matching `heading_pattern`."""
    collected: list[str] = []
    target_level: int | None = None
    for _, line, fenced in iter_lines(text):
        if fenced:
            continue
        if target_level is None:
            if heading_pattern.match(line):
                level_match = HEADING.match(line)
                target_level = len(level_match.group("level")) if level_match else 2
            continue
        if (other := HEADING.match(line)) and len(other.group("level")) <= target_level:
            break
        collected.append(line)
    return collected


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    parts = stripped.strip("|").split("|")
    return [cell.strip() for cell in parts]


def parse_out_of_scope(text: str) -> list[str]:
    items: list[str] = []
    continuation_open = False
    for line in _section_lines(text, OUT_OF_SCOPE_HEADING):
        if item := LIST_ITEM.match(line):
            items.append(item.group("text").strip())
            continuation_open = True
        elif continuation_open and is_continuation(line):
            items[-1] += " " + line.strip()
        else:
            continuation_open = False
    return items


def parse_decisions(text: str) -> list[dict[str, str]]:
    decisions: list[dict[str, str]] = []
    seen_header = False
    for line in _section_lines(text, DECISIONS_HEADING):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if TABLE_SEPARATOR_RE.match(stripped):
            seen_header = True
            continue
        if not seen_header:
            continue
        cells = _split_table_row(stripped)
        if not cells or not cells[0]:
            continue
        while len(cells) < 5:
            cells.append("")
        decisions.append(
            {
                "id": cells[0],
                "summary": cells[1],
                "date": cells[2],
                "rationale": cells[3],
                "rejectedAlternative": cells[4],
            }
        )
    return decisions


def parse_threats(text: str) -> dict[str, object]:
    items: list[dict[str, str]] = []
    uncovered_parts: list[str] = []
    in_table = False
    seen_separator = False
    after_table = False
    for line in _section_lines(text, SECURITY_HEADING):
        stripped = line.strip()
        if stripped.startswith("|"):
            in_table = True
            if TABLE_SEPARATOR_RE.match(stripped):
                seen_separator = True
                continue
            if not seen_separator:
                continue
            cells = _split_table_row(stripped)
            if not cells or not cells[0]:
                continue
            while len(cells) < 4:
                cells.append("")
            owasp_id = re.sub(r"`([^`]+)`", r"\1", cells[0]).strip()
            items.append(
                {
                    "owaspId": owasp_id,
                    "vector": cells[1],
                    "control": cells[2],
                    "verification": cells[3],
                }
            )
            continue
        if in_table and not stripped:
            after_table = True
            continue
        if in_table and stripped:
            after_table = True
        if after_table and stripped and not stripped.startswith("#"):
            uncovered_parts.append(stripped)
    return {
        "items": items,
        "uncoveredNote": " ".join(uncovered_parts),
    }


def _clean_placeholder(value: str, default: str = "") -> str:
    cleaned = value.strip()
    if not cleaned or (cleaned.startswith("<") and cleaned.endswith(">")):
        return default
    return cleaned


def _parse_gate_human_marker(rest: str, checked: bool, sensor: str) -> str:
    if checked:
        return "approved"
    if match := re.search(r"\bhuman\s*[:=]\s*`?(approved|waiting|pending)`?", rest, re.IGNORECASE):
        marker = match.group(1).lower()
        if marker == "approved":
            return "approved"
        if marker == "waiting":
            return "waiting"
    return "waiting" if sensor == "pass" else "pending"


def parse_progress(
    text: str | None,
    *,
    gate_sensors: Mapping[int, str],
) -> tuple[dict[str, object], str | None]:
    """Parse progress.md tolerantly (supports legacy and empty/missing files)."""
    core_state: dict[str, object] = {
        "correlationId": "n/a",
        "syncMode": "none",
        "wave": "n/a",
        "handoffOrigin": "n/a",
        "peerSpec": "n/a",
        "completed": [],
        "inProgress": None,
        "nextStep": "",
    }
    anti_loop: dict[str, object] = {"count": 0, "blockerNote": None}
    recall: list[dict[str, str]] = []
    last_updated = ""
    explicit_phase: str | None = None
    gate_lines: dict[int, tuple[bool, str]] = {}

    if text is not None:
        in_gates = False
        in_recall = False
        for _, line, fenced in iter_lines(text):
            if fenced:
                continue
            if GATES_HEADING.match(line):
                in_gates, in_recall = True, False
                continue
            if RECALL_HEADING.match(line):
                in_gates, in_recall = False, True
                continue
            if HEADING.match(line):
                in_gates = in_recall = False
                continue

            if in_gates:
                if gate_match := GATE_LINE_RE.match(line):
                    gate_id = int(gate_match.group("id"))
                    gate_lines[gate_id] = (
                        gate_match.group("box") in ("x", "X"),
                        gate_match.group("rest"),
                    )
                continue

            if in_recall:
                if item := LIST_ITEM.match(line):
                    entry = item.group("text").strip()
                    if entry.startswith("<"):
                        continue
                    if date_match := RECALL_DATE_RE.match(entry):
                        recall.append(
                            {
                                "date": date_match.group("date"),
                                "summary": date_match.group("summary").strip(),
                            }
                        )
                    elif entry:
                        recall.append({"date": "", "summary": entry})
                continue

            if kv := KV_FIELD_RE.match(line):
                key = kv.group("key").strip().lower()
                raw_val = kv.group("value").strip()
                if key in ("última atualização", "ultima atualizacao", "last updated"):
                    last_updated = _clean_placeholder(raw_val, "")
                elif key in ("fase atual", "current phase"):
                    cleaned_phase = _clean_placeholder(raw_val, "")
                    if cleaned_phase:
                        explicit_phase = cleaned_phase.split()[0]
                elif key == "correlation id":
                    core_state["correlationId"] = _clean_placeholder(raw_val, "n/a")
                elif key == "sync mode":
                    cleaned_mode = _clean_placeholder(raw_val, "none")
                    core_state["syncMode"] = "none" if "|" in cleaned_mode else cleaned_mode
                elif key == "wave":
                    core_state["wave"] = _clean_placeholder(raw_val, "n/a")
                elif key in ("handoff origem", "handoff origin"):
                    cleaned_origin = _clean_placeholder(raw_val, "n/a")
                    core_state["handoffOrigin"] = (
                        "n/a"
                        if "|" in cleaned_origin or cleaned_origin.startswith("<")
                        else cleaned_origin
                    )
                elif key in ("spec par", "peer spec"):
                    cleaned_peer = _clean_placeholder(raw_val, "n/a")
                    core_state["peerSpec"] = (
                        "n/a"
                        if "|" in cleaned_peer or cleaned_peer.startswith("<")
                        else cleaned_peer
                    )
                elif key in ("concluído", "concluido", "completed"):
                    cleaned_comp = _clean_placeholder(raw_val, "")
                    if cleaned_comp and not NONE_VALUE_RE.match(cleaned_comp):
                        core_state["completed"] = [
                            part.strip() for part in cleaned_comp.split(",") if part.strip()
                        ]
                elif key in ("em andamento", "in progress"):
                    cleaned_prog = _clean_placeholder(raw_val, "")
                    if cleaned_prog and not NONE_VALUE_RE.match(cleaned_prog):
                        core_state["inProgress"] = cleaned_prog
                elif key in ("próximo passo", "proximo passo", "next step"):
                    core_state["nextStep"] = _clean_placeholder(raw_val, "")
                elif key in ("bloqueios e anti-loop", "bloqueios", "blockers"):
                    cleaned_blk = _clean_placeholder(raw_val, "")
                    if cleaned_blk and not NONE_VALUE_RE.match(cleaned_blk):
                        count = 0
                        if count_match := ANTILOOP_COUNT_RE.search(cleaned_blk):
                            num_str = count_match.group("num") or count_match.group("kv")
                            if num_str:
                                count = int(num_str)
                        anti_loop = {"count": count, "blockerNote": cleaned_blk}

    parsed_gates: list[dict[str, object]] = []
    for gate_id, _, _ in GATE_PHASE_META:
        checked, rest = gate_lines.get(gate_id, (False, ""))
        sensor = gate_sensors.get(gate_id, "pending")
        human = _parse_gate_human_marker(rest, checked, sensor)
        parsed_gates.append(
            {
                "id": gate_id,
                "checked": checked,
                "sensor": sensor,
                "human": human,
            }
        )

    return {
        "lastUpdated": last_updated,
        "coreState": core_state,
        "gates": parsed_gates,
        "antiLoop": anti_loop,
        "recall": recall,
    }, explicit_phase


def read_sync_ledger(correlation_id: str) -> dict[str, object] | None:
    """Read local spec_sync ledger safely; return None on any invalid/missing state."""
    if (
        not correlation_id
        or correlation_id == "n/a"
        or ".." in correlation_id
        or not CORRELATION_ID_RE.fullmatch(correlation_id)
    ):
        return None
    raw_dir = os.environ.get(SYNC_DIR_ENV, "").strip()
    sync_dir = Path(raw_dir).expanduser() if raw_dir else Path.home() / ".ai-harness" / "sync"
    try:
        if sync_dir.is_symlink() or not sync_dir.is_dir():
            return None
        ledger_path = sync_dir / f"{correlation_id}.json"
        if ledger_path.is_symlink() or not ledger_path.is_file():
            return None
        if ledger_path.resolve().parent != sync_dir.resolve():
            return None
        if ledger_path.stat().st_size > MAX_SYNC_LEDGER_BYTES:
            return None
        raw_bytes = ledger_path.read_bytes()
        if len(raw_bytes) > MAX_SYNC_LEDGER_BYTES:
            return None
        parsed: object = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    ledger = cast(dict[str, object], parsed)
    if ledger.get("correlation_id", correlation_id) != correlation_id:
        return None
    return ledger


def parse_validation_error(problem: str) -> dict[str, object]:
    if match := PROBLEM_RE.match(problem):
        line_raw = match.group("line")
        return {
            "file": match.group("file"),
            "line": int(line_raw) if line_raw is not None else None,
            "message": match.group("message"),
        }
    return {"file": "", "line": None, "message": problem}


def _criterion_keyword(text: str) -> str:
    prose = CODE_SPAN.sub(" ", text)
    if trig := EARS_TRIGGER_KEYWORD.search(prose):
        return trig.group(0)
    if kw := EARS_KEYWORD.search(prose):
        return kw.group(0)
    return ""


def _task_matches_in_progress(task_id: str, in_progress: str | None) -> bool:
    if not in_progress:
        return False
    return re.search(rf"(?<![\w.]){re.escape(task_id)}(?![\w.])", in_progress) is not None


def _compute_phase(
    *,
    dir_exists: bool,
    not_started: bool,
    has_req_or_bugfix: bool,
    req_has_errors: bool,
    has_design: bool,
    has_tasks: bool,
    tasks_data: Sequence[Mapping[str, object]],
    gate3_human: str,
    gate4_human: str,
    has_verdict_pass: bool,
    explicit_phase: str | None,
) -> str:
    if not dir_exists or not_started:
        return "NotStarted"
    if not has_req_or_bugfix or req_has_errors or (not has_design and not has_tasks):
        return "Specify"
    if not has_tasks:
        return "Design"
    mandatory = [t for t in tasks_data if not bool(t["optional"])]
    if mandatory and all(t["status"] == "done" for t in mandatory):
        if has_verdict_pass and gate4_human == "approved":
            return "Done"
        return "Review"
    any_started = any(t["status"] in ("done", "in_progress") for t in tasks_data)
    if not any_started and gate3_human != "approved":
        if explicit_phase == "Implement":
            return "Implement"
        return "Tasks"
    if explicit_phase == "Tasks" and not any_started and gate3_human != "approved":
        return "Tasks"
    return "Implement"


# === XREPO_SPEC_STATE_HELPERS ===
MAX_XREPO_META_BYTES = 65536
MAX_HANDOFF_BYTES = 262144
_META_PUBLIC_KEYS = (
    "schema_version",
    "correlation_id",
    "role",
    "interaction_class",
    "topology_mode",
    "touched_edges",
    "target_contract_digest",
    "base_contract_digest",
    "security_threat_delta",
    "wave_stage",
    "canary_digest",
    "conformance_profile",
    "rollback_order",
    "valid",
    "error",
)


def compute_waiting_human(
    tasks_out: Sequence[Mapping[str, object]],
    core_state: Mapping[str, object],
) -> dict[str, object]:
    """Compute waitingHuman state for mandatory ready or blocking human tasks."""
    status_by_id: dict[str, str] = {}
    slice_by_id: dict[str, str] = {}
    dependents_unfinished: set[str] = set()
    for task in tasks_out:
        tid = str(task["id"])
        status_by_id[tid] = str(task["status"])
        slice_by_id[tid] = str(task.get("sliceId", ""))
    for task in tasks_out:
        if str(task["status"]) != "done":
            for dep in cast(Sequence[object], task.get("dependsOn", ())):
                dependents_unfinished.add(str(dep))

    pending_ids: list[str] = []
    for task in tasks_out:
        if bool(task.get("optional")):
            continue
        if str(task.get("status")) == "done":
            continue
        if str(task.get("executor", "agent")) != "human":
            continue
        tid = str(task["id"])
        deps = [str(d) for d in cast(Sequence[object], task.get("dependsOn", ()))]
        deps_ready = all(status_by_id.get(d) == "done" for d in deps)
        if deps_ready or tid in dependents_unfinished:
            pending_ids.append(tid)

    active = bool(pending_ids)
    blocking_wave: str | None = None
    if active:
        first_slice = slice_by_id.get(pending_ids[0], "")
        if first_slice:
            blocking_wave = first_slice
        else:
            wave_val = str(core_state.get("wave", "n/a"))
            blocking_wave = wave_val if wave_val and wave_val != "n/a" else None
    return {
        "active": active,
        "pendingTaskIds": pending_ids,
        "blockingWave": blocking_wave,
    }


def _read_bounded_json_dict(
    path: Path,
    expected_parent: Path,
    root: Path,
    *,
    max_bytes: int = MAX_XREPO_META_BYTES,
) -> tuple[bool, dict[str, object] | None, str | None]:
    """Read JSON object without following symlinks or escaping `expected_parent`/`root`."""
    try:
        if path.is_symlink() or os.path.islink(path) or _has_symlink_between(root, path):
            return True, None, "symlink rejected"
        if not path.exists():
            return False, None, None
        if expected_parent.is_symlink() or root.is_symlink():
            return True, None, "symlink rejected"
        resolved = path.resolve()
        parent_resolved = expected_parent.resolve()
        root_resolved = root.resolve()
        if resolved.parent != parent_resolved:
            return True, None, "path traversal rejected"
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            return True, None, "path outside repository root"
        if not path.is_file():
            return True, None, "not a regular file"
        if path.stat().st_size > max_bytes:
            return True, None, f"file exceeds {max_bytes} bytes"
        raw_bytes = path.read_bytes()
        if len(raw_bytes) > max_bytes:
            return True, None, f"file exceeds {max_bytes} bytes"
        parsed: object = json.loads(raw_bytes.decode("utf-8"))
    except UnicodeDecodeError:
        return True, None, "invalid UTF-8"
    except json.JSONDecodeError:
        return True, None, "invalid JSON"
    except OSError:
        return True, None, "unreadable file"
    if not isinstance(parsed, dict):
        return True, None, "expected JSON object"
    return True, cast(dict[str, object], parsed), None


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in cast(list[object], value)]


def read_spec_meta(spec_dir: Path, root: Path) -> dict[str, object] | None:
    """Safely read `spec.meta.json`; return None when absent."""
    exists, data, err = _read_bounded_json_dict(spec_dir / "spec.meta.json", spec_dir, root)
    if not exists:
        return None
    if err is not None or data is None:
        return {
            "schema_version": None,
            "correlation_id": None,
            "role": None,
            "interaction_class": None,
            "topology_mode": None,
            "touched_edges": [],
            "target_contract_digest": None,
            "base_contract_digest": None,
            "security_threat_delta": None,
            "wave_stage": None,
            "canary_digest": None,
            "conformance_profile": None,
            "rollback_order": [],
            "valid": False,
            "error": err or "invalid spec.meta.json",
        }
    schema_version = _opt_str(data.get("schema_version"))
    valid = schema_version == "xrepo-spec-meta-v1"
    error = None if valid else "invalid schema_version"
    meta: dict[str, object] = dict(data)
    meta["schema_version"] = schema_version
    meta["correlation_id"] = _opt_str(data.get("correlation_id"))
    meta["role"] = _opt_str(data.get("role"))
    meta["interaction_class"] = _opt_str(data.get("interaction_class"))
    meta["topology_mode"] = _opt_str(data.get("topology_mode"))
    meta["touched_edges"] = _string_list(data.get("touched_edges"))
    meta["target_contract_digest"] = _opt_str(data.get("target_contract_digest"))
    meta["base_contract_digest"] = _opt_str(data.get("base_contract_digest"))
    meta["security_threat_delta"] = _opt_str(data.get("security_threat_delta"))
    meta["wave_stage"] = _opt_str(data.get("wave_stage"))
    meta["canary_digest"] = _opt_str(data.get("canary_digest"))
    meta["conformance_profile"] = _opt_str(data.get("conformance_profile"))
    meta["rollback_order"] = _string_list(data.get("rollback_order"))
    meta["valid"] = valid
    meta["error"] = error
    return meta


def _project_meta_public(meta_obj: Mapping[str, object]) -> dict[str, object]:
    return {key: meta_obj.get(key) for key in _META_PUBLIC_KEYS}


def _normalize_lock_edge(edge_name: str, raw: Mapping[str, object]) -> dict[str, object]:
    return {
        "edge": edge_name,
        "owner_repo": _opt_str(raw.get("owner_repo")),
        "interaction_class": _opt_str(raw.get("interaction_class")),
        "sealed_stage": _opt_str(raw.get("sealed_stage")),
        "contract_digest": _opt_str(raw.get("contract_digest")),
        "anchor_ref": _opt_str(raw.get("anchor_ref")),
        "updated_at": _opt_str(raw.get("updated_at")),
    }


def read_spec_lock(root: Path) -> dict[str, object] | None:
    """Safely read `.spec-lock.json` at repository root; return None when absent."""
    exists, data, err = _read_bounded_json_dict(root / ".spec-lock.json", root, root)
    if not exists:
        return None
    if err is not None or data is None:
        return {
            "schema_version": None,
            "edges": [],
            "valid": False,
            "error": err or "invalid .spec-lock.json",
        }
    schema_version = _opt_str(data.get("schema_version"))
    edges_raw = data.get("edges")
    edges_out: list[dict[str, object]] = []
    edges_valid = True
    if isinstance(edges_raw, dict):
        for edge_key, edge_val in sorted(cast(dict[object, object], edges_raw).items()):
            if not isinstance(edge_val, dict):
                edges_valid = False
                break
            edges_out.append(
                _normalize_lock_edge(str(edge_key), cast(Mapping[str, object], edge_val))
            )
    elif isinstance(edges_raw, list):
        for item in cast(list[object], edges_raw):
            if not isinstance(item, dict):
                edges_valid = False
                break
            item_map = cast(Mapping[str, object], item)
            edge_name = str(item_map.get("edge", ""))
            if not edge_name:
                edges_valid = False
                break
            edges_out.append(_normalize_lock_edge(edge_name, item_map))
    else:
        edges_valid = False

    valid = schema_version == "xrepo-lock-v1" and edges_valid
    error: str | None = None
    if schema_version != "xrepo-lock-v1":
        error = "invalid schema_version"
    elif not edges_valid:
        error = "invalid edges"
    return {
        "schema_version": schema_version,
        "edges": edges_out if edges_valid else [],
        "valid": valid,
        "error": error,
    }


def scan_handoffs(
    spec_dir: Path,
    root: Path,
    expected_digest: str | None,
) -> list[dict[str, object]]:
    """Scan direct `handoff-*.md` files safely without following symlinks or escaping."""
    if (
        not spec_dir.is_dir()
        or spec_dir.is_symlink()
        or root.is_symlink()
        or _has_symlink_between(root, spec_dir)
    ):
        return []
    try:
        spec_resolved = spec_dir.resolve()
        root_resolved = root.resolve()
        spec_resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return []

    handoffs: list[dict[str, object]] = []
    try:
        entries = sorted(spec_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []

    for candidate in entries:
        name = candidate.name
        if not (name.startswith("handoff-") and name.endswith(".md")):
            continue
        try:
            if candidate.is_symlink():
                continue
            cand_resolved = candidate.resolve()
            if cand_resolved.parent != spec_resolved:
                continue
            cand_resolved.relative_to(root_resolved)
            if not candidate.is_file():
                continue
            if candidate.stat().st_size > MAX_HANDOFF_BYTES:
                continue
            raw_bytes = candidate.read_bytes()
            if len(raw_bytes) > MAX_HANDOFF_BYTES:
                continue
            text = raw_bytes.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError, ValueError):
            continue

        norm = text.replace("\r\n", "\n").replace("\r", "\n")
        est = estimate_tokens(norm)
        digests = sorted(set(HANDOFF_DIGEST_RE.findall(norm)))
        digest_matches: bool | None
        if expected_digest:
            digest_matches = bool(digests) and all(d == expected_digest for d in digests)
        else:
            digest_matches = None
        handoffs.append(
            {
                "filename": name,
                "uri": display(candidate, root),
                "estimatedTokens": est,
                "withinBudget": est <= HANDOFF_MAX_TOKENS,
                "digests": digests,
                "digestMatches": digest_matches,
            }
        )
    return handoffs


def build_cross_repo_state(
    spec_dir: Path,
    root: Path,
    *,
    _meta: dict[str, object] | None = None,
    _lock: dict[str, object] | None = None,
    _preloaded: bool = False,
) -> dict[str, object] | None:
    """Build `crossRepo` projection or None when neither meta nor lock exists."""
    meta_obj = _meta if _preloaded else read_spec_meta(spec_dir, root)
    lock_obj = _lock if _preloaded else read_spec_lock(root)
    if meta_obj is None and lock_obj is None:
        return None
    expected_digest: str | None = None
    if meta_obj is not None and bool(meta_obj.get("valid")):
        raw_target = meta_obj.get("target_contract_digest")
        if isinstance(raw_target, str) and JCS_DIGEST_RE.fullmatch(raw_target):
            expected_digest = raw_target
    return {
        "meta": _project_meta_public(meta_obj) if meta_obj is not None else None,
        "lock": lock_obj,
        "handoffs": scan_handoffs(spec_dir, root, expected_digest),
    }


def build_risk_tier_state(spec_dir: Path, root: Path) -> dict[str, object] | None:
    """Project canonical fail-closed `evaluate_risk_tier` into `spec-state.v1`."""
    meta_path = spec_dir / SPEC_META_FILENAME
    if not meta_path.exists() and not meta_path.is_symlink() and not os.path.islink(meta_path):
        return None
    result = evaluate_risk_tier(spec_dir, root=root)
    return {
        "tier": result.tier,
        "preconditions": [
            {"id": p.id, "passed": p.passed, "detail": p.detail} for p in result.preconditions
        ],
        "collapsedGates": [1, 2, 3] if result.tier == RISK_TIER_HOTL else [],
    }


def build_spec_state(
    target: Path,
    root: Path,
    label: str | None = None,
    *,
    available_features: Sequence[str] | None = None,
    missing_raw: str | None = None,
) -> dict[str, object]:
    """Build deterministic `spec-state.v1` dictionary for one spec folder."""
    resolved_label = display(target, root) if label is None else label
    features = (
        list(available_features)
        if available_features is not None
        else [p.name for p in discover_specs(root)]
    )
    dir_exists = target.is_dir()
    not_started = dir_exists and is_not_started(target)

    files_meta: dict[str, dict[str, object]] = {
        key: {
            "filename": filename,
            "exists": dir_exists and (target / filename).is_file(),
            "uri": f"{resolved_label}/{filename}",
        }
        for key, filename in (
            ("req", "requirements.md"),
            ("des", "design.md"),
            ("tsk", "tasks.md"),
            ("prog", "progress.md"),
        )
    }

    if not dir_exists:
        raw_ref = resolved_label
        if missing_raw is not None:
            missing_path = Path(missing_raw)
            if not missing_path.is_absolute():
                missing_path = root / missing_path
            raw_ref = display(missing_path, root)
        problems = [f"{raw_ref}: spec folder does not exist"]
        empty_progress, _ = parse_progress(
            None, gate_sensors={1: "pending", 2: "pending", 3: "pending", 4: "pending"}
        )
        gates_list = [
            {"id": gid, "phase": gphase, "sensor": "pending", "human": "pending", "label": glabel}
            for gid, gphase, glabel in GATE_PHASE_META
        ]
        return {
            "schemaVersion": 1,
            "feature": target.name or Path(raw_ref).name,
            "availableFeatures": features,
            "phase": "NotStarted",
            "validatorPassed": False,
            "validationErrors": [parse_validation_error(p) for p in problems],
            "files": files_meta,
            "gates": gates_list,
            "requirements": [],
            "outOfScope": [],
            "decisions": [],
            "threats": {"items": [], "uncoveredNote": ""},
            "tasks": [],
            "progress": empty_progress,
            "waitingHuman": {"active": False, "pendingTaskIds": [], "blockingWave": None},
            "riskTier": None,
            "crossRepo": None,
            "sync": None,
            "finalChecks": {
                "mandatoryTasksTotal": 0,
                "mandatoryTasksDone": 0,
                "hasIndependentVerdictPass": False,
            },
        }

    texts: dict[str, str] = {}
    decode_errors: dict[str, str] = {}
    for filename in ("requirements.md", "design.md", "tasks.md", "progress.md"):
        file_path = target / filename
        if file_path.is_file():
            try:
                texts[filename] = read_document(file_path)
            except UnicodeDecodeError:
                decode_errors[filename] = (
                    f"{resolved_label}/{filename}: not valid UTF-8 text; save it as UTF-8"
                )

    problems: list[str] = []
    req_problems: list[str] = []
    des_problems: list[str] = []
    tsk_problems: list[str] = []
    review_problems: list[str] = []

    known_req_ids: set[str] | None = None
    parsed_reqs: list[Requirement] = []
    out_of_scope: list[str] = []
    has_req = (target / "requirements.md").is_file()
    has_bugfix = (target / "bugfix.md").is_file()

    if not not_started:
        if has_req:
            if "requirements.md" in decode_errors:
                req_problems.append(decode_errors["requirements.md"])
            elif "requirements.md" in texts:
                req_text = texts["requirements.md"]
                req_problems, known_req_ids = validate_requirements_text(
                    req_text, f"{resolved_label}/requirements.md"
                )
                parsed_reqs = parse_requirements(req_text)
                out_of_scope = parse_out_of_scope(req_text)
        elif not has_bugfix:
            req_problems.append(
                f"{resolved_label}: requirements.md is missing (bugfix specs use bugfix.md); "
                "write the Specify phase before design.md, tasks.md or progress.md"
            )
        problems.extend(req_problems)

    decisions: list[dict[str, str]] = []
    threats: dict[str, object] = {"items": [], "uncoveredNote": ""}
    has_design = (target / "design.md").is_file()
    if has_design:
        if "design.md" in decode_errors:
            des_problems.append(decode_errors["design.md"])
        elif "design.md" in texts:
            des_text = texts["design.md"]
            des_problems = validate_design_text(des_text, f"{resolved_label}/design.md")
            decisions = parse_decisions(des_text)
            threats = parse_threats(des_text)
        problems.extend(des_problems)

    parsed_tasks: list[Task] = []
    has_tasks = (target / "tasks.md").is_file()
    if has_tasks:
        if "tasks.md" in decode_errors:
            tsk_problems.append(decode_errors["tasks.md"])
        elif "tasks.md" in texts:
            tsk_text = texts["tasks.md"]
            tsk_problems = validate_tasks_text(
                tsk_text, known_req_ids, f"{resolved_label}/tasks.md"
            )
            parsed_tasks = parse_tasks(tsk_text)
            if not tsk_problems:
                review_problems = validate_review_marker(target, parsed_tasks, resolved_label)
        problems.extend(tsk_problems)
        problems.extend(review_problems)

    if not not_started:
        xrepo_meta_problems, xrepo_meta_obj = validate_spec_meta(target, root, resolved_label)
        problems.extend(xrepo_meta_problems)
        expected_handoff_digest = ""
        if xrepo_meta_obj is not None:
            raw_td = xrepo_meta_obj.get("target_contract_digest")
            if isinstance(raw_td, str) and JCS_DIGEST_RE.fullmatch(raw_td) is not None:
                expected_handoff_digest = raw_td
        for handoff_path in sorted(target.glob("handoff-*.md")):
            problems.extend(
                validate_handoff_file(
                    handoff_path, expected_handoff_digest, f"{resolved_label}/{handoff_path.name}"
                )
            )
        lock_file = root / SPEC_LOCK_FILENAME
        if lock_file.exists() or lock_file.is_symlink() or os.path.islink(lock_file):
            xrepo_lock_problems, xrepo_lock_obj = validate_spec_lock(root)
            problems.extend(xrepo_lock_problems)
            if xrepo_meta_obj is not None and xrepo_lock_obj is not None:
                problems.extend(
                    _check_stale_base_digest(
                        xrepo_meta_obj, xrepo_lock_obj, f"{resolved_label}/{SPEC_META_FILENAME}"
                    )
                )

    progress_text = texts.get("progress.md")
    has_verdict_pass = (
        has_valid_review_verdict(progress_text) if progress_text is not None else False
    )

    if not_started:
        gate1_sensor = "pending"
    elif has_req or not has_bugfix:
        gate1_sensor = "fail" if req_problems else "pass"
    else:
        gate1_sensor = "pass"

    gate2_sensor = ("fail" if des_problems else "pass") if has_design else "pending"
    gate3_sensor = ("fail" if tsk_problems else "pass") if has_tasks else "pending"

    mandatory_tasks = [t for t in parsed_tasks if not t.optional]
    if has_tasks and not tsk_problems and mandatory_tasks and all(t.done for t in mandatory_tasks):
        gate4_sensor = "fail" if review_problems else "pass"
    else:
        gate4_sensor = "pending"

    gate_sensors = {1: gate1_sensor, 2: gate2_sensor, 3: gate3_sensor, 4: gate4_sensor}
    progress_obj, explicit_phase = parse_progress(progress_text, gate_sensors=gate_sensors)
    progress_gates = cast(list[dict[str, object]], progress_obj["gates"])
    gates_out = [
        {
            "id": gid,
            "phase": gphase,
            "sensor": str(pg["sensor"]),
            "human": str(pg["human"]),
            "label": glabel,
        }
        for (gid, gphase, glabel), pg in zip(GATE_PHASE_META, progress_gates, strict=True)
    ]

    core_state = cast(dict[str, object], progress_obj["coreState"])
    in_progress_val = cast(str | None, core_state.get("inProgress"))

    top_titles: dict[str, str] = {}
    for task in parsed_tasks:
        if "." not in task.task_id and task.task_id not in top_titles:
            top_titles[task.task_id] = task.title

    tasks_out: list[dict[str, object]] = []
    criterion_coverage: dict[str, list[str]] = {}
    for task in parsed_tasks:
        slice_id = task.task_id.split(".", 1)[0]
        parent_title = top_titles.get(slice_id, "")
        slice_title = f"{slice_id}. {parent_title}" if parent_title else f"{slice_id}."
        if task.state in ("x", "X"):
            status = "done"
        elif task.state in ("-", "~") or _task_matches_in_progress(task.task_id, in_progress_val):
            status = "in_progress"
        else:
            status = "todo"

        req_refs = [ref.target for ref in task.requirements]
        for req_ref in req_refs:
            bucket = criterion_coverage.setdefault(req_ref, [])
            if task.task_id not in bucket:
                bucket.append(task.task_id)

        tasks_out.append(
            {
                "id": task.task_id,
                "sliceId": slice_id,
                "sliceTitle": slice_title,
                "title": task.title,
                "status": status,
                "optional": task.optional,
                "executor": task.executor,
                "requirements": req_refs,
                "dependsOn": [ref.target for ref in task.depends_on],
                "demo": task.demo,
            }
        )

    requirements_out: list[dict[str, object]] = []
    for req in parsed_reqs:
        req_id = req.number or "?"
        cleaned_title = REQUIREMENT_TITLE_PREFIX.sub("", req.title).strip() or req.title
        criteria_out = [
            {
                "id": f"{req_id}.{crit.number}",
                "keyword": _criterion_keyword(crit.text),
                "text": crit.text,
                "coveredByTasks": criterion_coverage.get(f"{req_id}.{crit.number}", []),
            }
            for crit in req.criteria
        ]
        requirements_out.append(
            {
                "id": req_id,
                "number": int(req.number) if req.number is not None else None,
                "title": cleaned_title,
                "story": req.story,
                "criteria": criteria_out,
            }
        )

    correlation_id = str(core_state.get("correlationId", "n/a"))
    sync_data = read_sync_ledger(correlation_id)
    waiting_human = compute_waiting_human(tasks_out, core_state)
    meta_obj = read_spec_meta(target, root)
    lock_obj = read_spec_lock(root)
    cross_repo = build_cross_repo_state(
        target,
        root,
        _meta=meta_obj,
        _lock=lock_obj,
        _preloaded=True,
    )
    risk_tier = build_risk_tier_state(target, root)

    mandatory_out = [t for t in tasks_out if not bool(t["optional"])]
    mandatory_done_count = sum(1 for t in mandatory_out if t["status"] == "done")

    phase = _compute_phase(
        dir_exists=dir_exists,
        not_started=not_started,
        has_req_or_bugfix=has_req or has_bugfix,
        req_has_errors=bool(req_problems),
        has_design=has_design,
        has_tasks=has_tasks,
        tasks_data=tasks_out,
        gate3_human=str(gates_out[2]["human"]),
        gate4_human=str(gates_out[3]["human"]),
        has_verdict_pass=has_verdict_pass,
        explicit_phase=explicit_phase,
    )

    return {
        "schemaVersion": 1,
        "feature": target.resolve().name,
        "availableFeatures": features,
        "phase": phase,
        "validatorPassed": not problems,
        "validationErrors": [parse_validation_error(p) for p in problems],
        "files": files_meta,
        "gates": gates_out,
        "requirements": requirements_out,
        "outOfScope": out_of_scope,
        "decisions": decisions,
        "threats": threats,
        "tasks": tasks_out,
        "progress": progress_obj,
        "waitingHuman": waiting_human,
        "riskTier": risk_tier,
        "crossRepo": cross_repo,
        "sync": sync_data,
        "finalChecks": {
            "mandatoryTasksTotal": len(mandatory_out),
            "mandatoryTasksDone": mandatory_done_count,
            "hasIndependentVerdictPass": has_verdict_pass,
        },
    }


def validate_all(root: Path, *, as_json: bool = False) -> int:
    specs_dir = root / SPECS_DIRNAME
    if as_json:
        specs = discover_specs(root)
        available = [spec.name for spec in specs]
        states = [
            build_spec_state(spec, root, display(spec, root), available_features=available)
            for spec in specs
        ]
        all_passed = all(bool(state["validatorPassed"]) for state in states)
        envelope: dict[str, object] = {
            "schemaVersion": 1,
            "validatorPassed": all_passed,
            "specs": states,
        }
        print(json.dumps(envelope, ensure_ascii=False))
        return 0 if all_passed else 1
    lock_file = root / SPEC_LOCK_FILENAME
    lock_problems: list[str] = []
    if lock_file.exists() or lock_file.is_symlink() or os.path.islink(lock_file):
        lock_problems, _ = validate_spec_lock(root)
    index_problems = validate_ecosystem_index(root)
    if not specs_dir.is_dir():
        if not lock_problems and not index_problems:
            print(
                f"SPECS VALID: no {SPECS_DIRNAME}/ folder under {root.as_posix()}; nothing to check"
            )
            return 0
        extra_results: dict[str, Sequence[str]] = {}
        if lock_problems:
            extra_results[SPEC_LOCK_FILENAME] = lock_problems
        if index_problems:
            extra_results[ECOSYSTEM_INDEX_REL.as_posix()] = index_problems
        return report(extra_results)
    specs = discover_specs(root)
    if not specs:
        if not lock_problems and not index_problems:
            print(f"SPECS VALID: no spec folders in {display(specs_dir, root)}; nothing to check")
            return 0
        extra_empty_results: dict[str, Sequence[str]] = {}
        if lock_problems:
            extra_empty_results[SPEC_LOCK_FILENAME] = lock_problems
        if index_problems:
            extra_empty_results[ECOSYSTEM_INDEX_REL.as_posix()] = index_problems
        return report(extra_empty_results)
    labels = {spec: display(spec, root) for spec in specs}
    results: dict[str, Sequence[str]] = {
        labels[spec]: validate_spec_dir(spec, labels[spec], root=root) for spec in specs
    }
    if lock_problems:
        results[SPEC_LOCK_FILENAME] = lock_problems
    if index_problems:
        results[ECOSYSTEM_INDEX_REL.as_posix()] = index_problems
    return report(results)


def _resolve_spec_target(raw: str, root: Path) -> Path | None:
    target = Path(raw)
    if not target.is_absolute() and not target.exists():
        target = root / target  # a relative path may be relative to the repository root
    if target.is_file():
        target = target.parent
    return target if target.is_dir() else None


def validate_one(raw: str, root: Path, *, as_json: bool = False) -> int:
    target = Path(raw)
    if not target.is_absolute() and not target.exists():
        target = root / target  # a relative path may be relative to the repository root
    if target.is_file():
        target = target.parent
    if as_json:
        state = build_spec_state(target, root, missing_raw=raw)
        print(json.dumps(state, ensure_ascii=False))
        return 0 if bool(state["validatorPassed"]) else 1
    if not target.is_dir():
        print(f"SPEC INVALID: {raw} does not exist")
        print(f"  looked in the working directory and under {root.as_posix()}")
        return 1
    label = display(target, root)
    return report({label: validate_spec_dir(target, label, root=root)})


def _consume_opt_value(args: Sequence[str], idx: int) -> tuple[str | None, int]:
    if idx + 1 >= len(args):
        return None, idx + 1
    val = args[idx + 1]
    if val.startswith("--"):
        return None, idx + 1
    return val, idx + 2


def _dispatch_seal_lock(args: Sequence[str], root: Path | None) -> int:
    spec_raw: str | None = None
    anchor_ref: str | None = None
    lock_file_raw: str | None = None
    updated_at: str | None = None
    repo_root_raw: str | None = None
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--seal-lock":
            spec_raw, idx = _consume_opt_value(args, idx)
            if spec_raw is None:
                print("SPEC USAGE ERROR: `--seal-lock` requires <spec-dir>")
                return 1
        elif tok == "--anchor-ref":
            anchor_ref, idx = _consume_opt_value(args, idx)
            if anchor_ref is None:
                print("SPEC USAGE ERROR: `--anchor-ref` requires <ref>")
                return 1
        elif tok == "--lock-file":
            lock_file_raw, idx = _consume_opt_value(args, idx)
            if lock_file_raw is None:
                print("SPEC USAGE ERROR: `--lock-file` requires PATH")
                return 1
        elif tok == "--updated-at":
            updated_at, idx = _consume_opt_value(args, idx)
            if updated_at is None:
                print("SPEC USAGE ERROR: `--updated-at` requires RFC3339 timestamp")
                return 1
        elif tok == "--repo-root":
            repo_root_raw, idx = _consume_opt_value(args, idx)
            if repo_root_raw is None:
                print("SPEC USAGE ERROR: `--repo-root` requires DIR")
                return 1
        else:
            print(f"SPEC USAGE ERROR: unexpected argument `{tok}` for `--seal-lock`")
            return 1
    if spec_raw is None or anchor_ref is None:
        print("SPEC USAGE ERROR: `--seal-lock <spec-dir> --anchor-ref <ref>` are required")
        return 1
    effective_root = (
        Path(repo_root_raw).resolve()
        if repo_root_raw is not None
        else (find_repo_root(Path.cwd()) if root is None else root)
    )
    target = _resolve_spec_target(spec_raw, effective_root)
    if target is None:
        print(f"SPEC INVALID: {spec_raw} does not exist")
        return 1
    lock_path: Path | None = None
    if lock_file_raw is not None:
        cand = Path(lock_file_raw)
        lock_path = cand if cand.is_absolute() else effective_root / cand
    code, msg = seal_lock(
        target,
        anchor_ref,
        root=effective_root,
        lock_file=lock_path,
        updated_at=updated_at,
    )
    print(msg)
    return code


def _dispatch_ecosystem_index(args: Sequence[str], root: Path | None) -> int:
    mode: str | None = None
    repo_root_raw: str | None = None
    write = False
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("--render-ecosystem-index", "--check-ecosystem-index"):
            if mode is not None:
                print("SPEC USAGE ERROR: specify only one ecosystem index action")
                return 1
            mode = tok
            idx += 1
        elif tok == "--repo-root":
            repo_root_raw, idx = _consume_opt_value(args, idx)
            if repo_root_raw is None:
                print("SPEC USAGE ERROR: `--repo-root` requires DIR")
                return 1
        elif tok == "--write":
            write = True
            idx += 1
        else:
            print(f"SPEC USAGE ERROR: unexpected argument `{tok}`")
            return 1
    effective_root = (
        Path(repo_root_raw).resolve()
        if repo_root_raw is not None
        else (find_repo_root(Path.cwd()) if root is None else root)
    )
    if mode == "--render-ecosystem-index":
        rendered = render_ecosystem_index(effective_root)
        if write:
            target = effective_root / ECOSYSTEM_INDEX_REL
            if (
                target.is_symlink()
                or os.path.islink(target)
                or _has_symlink_between(effective_root, target)
            ):
                print(f"{ECOSYSTEM_INDEX_REL.as_posix()}: symlinked ecosystem index is not allowed")
                return 1
            _atomic_write_lf(target, rendered)
            print(f"ECOSYSTEM INDEX WRITTEN: {ECOSYSTEM_INDEX_REL.as_posix()}")
        else:
            print(rendered, end="")
        return 0
    if write:
        print("SPEC USAGE ERROR: `--write` is only valid with `--render-ecosystem-index`")
        return 1
    problems = validate_ecosystem_index(effective_root)
    if problems:
        for problem in problems:
            print(problem)
        return 1
    print(f"ECOSYSTEM INDEX VALID: {ECOSYSTEM_INDEX_REL.as_posix()}")
    return 0


def _dispatch_emit_handoff(args: Sequence[str], root: Path | None) -> int:
    spec_raw: str | None = None
    target_repo: str | None = None
    repo_root_raw: str | None = None
    write = False
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--emit-handoff":
            spec_raw, idx = _consume_opt_value(args, idx)
            if spec_raw is None:
                print("SPEC USAGE ERROR: `--emit-handoff` requires <spec-dir>")
                return 1
        elif tok == "--target-repo":
            target_repo, idx = _consume_opt_value(args, idx)
            if target_repo is None:
                print("SPEC USAGE ERROR: `--target-repo` requires <slug>")
                return 1
        elif tok == "--repo-root":
            repo_root_raw, idx = _consume_opt_value(args, idx)
            if repo_root_raw is None:
                print("SPEC USAGE ERROR: `--repo-root` requires DIR")
                return 1
        elif tok == "--write":
            write = True
            idx += 1
        else:
            print(f"SPEC USAGE ERROR: unexpected argument `{tok}` for `--emit-handoff`")
            return 1
    if spec_raw is None or target_repo is None:
        print("SPEC USAGE ERROR: `--emit-handoff <spec-dir> --target-repo <slug>` are required")
        return 1
    effective_root = (
        Path(repo_root_raw).resolve()
        if repo_root_raw is not None
        else (find_repo_root(Path.cwd()) if root is None else root)
    )
    target = _resolve_spec_target(spec_raw, effective_root)
    if target is None:
        print(f"SPEC INVALID: {spec_raw} does not exist")
        return 1
    code, msg = emit_handoff(target, target_repo, root=effective_root, write=write)
    if write or code != 0:
        print(msg)
    else:
        print(msg, end="" if msg.endswith("\n") else "\n")
    return code


def _dispatch_risk_tier(args: Sequence[str], root: Path | None) -> int:
    spec_raw: str | None = None
    repo_root_raw: str | None = None
    as_json = False
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--risk-tier":
            spec_raw, idx = _consume_opt_value(args, idx)
            if spec_raw is None:
                print("SPEC USAGE ERROR: `--risk-tier` requires <spec-dir>")
                return 1
        elif tok == "--repo-root":
            repo_root_raw, idx = _consume_opt_value(args, idx)
            if repo_root_raw is None:
                print("SPEC USAGE ERROR: `--repo-root` requires DIR")
                return 1
        elif tok == "--json":
            as_json = True
            idx += 1
        else:
            print(f"SPEC USAGE ERROR: unexpected argument `{tok}` for `--risk-tier`")
            return 1
    if spec_raw is None:
        print("SPEC USAGE ERROR: `--risk-tier <spec-dir>` is required")
        return 1
    effective_root = (
        Path(repo_root_raw).resolve()
        if repo_root_raw is not None
        else (find_repo_root(Path.cwd()) if root is None else root)
    )
    target = _resolve_spec_target(spec_raw, effective_root)
    if target is None:
        print(f"SPEC INVALID: {spec_raw} does not exist")
        return 1
    label = display(target, effective_root)
    result = evaluate_risk_tier(target, root=effective_root)
    if as_json:
        payload = {
            "tier": result.tier,
            "spec": label,
            "preconditions": [
                {"id": p.id, "passed": p.passed, "detail": p.detail} for p in result.preconditions
            ],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"RISK TIER: {result.tier} ({label})")
        for p in result.preconditions:
            status = "PASS" if p.passed else "FAIL"
            print(f"  [{status}] {p.id}: {p.detail}")
    return 0


def main(argv: Sequence[str] | None = None, root: Path | None = None) -> int:
    """CLI entry point; `root` overrides the repository root found from the working directory."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    if "--seal-lock" in args:
        return _dispatch_seal_lock(args, root)
    if "--render-ecosystem-index" in args or "--check-ecosystem-index" in args:
        return _dispatch_ecosystem_index(args, root)
    if "--emit-handoff" in args:
        return _dispatch_emit_handoff(args, root)
    if "--risk-tier" in args:
        return _dispatch_risk_tier(args, root)
    as_json = False
    filtered: list[str] = []
    for arg in args:
        if arg == "--json" and not as_json:
            as_json = True
        else:
            filtered.append(arg)
    if len(filtered) != 1 or (filtered[0].startswith("-") and filtered[0] != "--all"):
        usage_err = f"SPEC USAGE ERROR: expected `--all` or one spec folder, got {args}"
        if as_json:
            print(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "validatorPassed": False,
                        "error": usage_err,
                    },
                    ensure_ascii=False,
                )
            )
            return 1
        print(usage_err)
        print(USAGE)
        return 1
    repo_root = find_repo_root(Path.cwd()) if root is None else root
    if filtered[0] == "--all":
        return validate_all(repo_root, as_json=as_json)
    return validate_one(filtered[0], repo_root, as_json=as_json)


if __name__ == "__main__":
    # Always emit UTF-8 on stdout so Windows cp1252 never corrupts `--json` PT-BR output.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
