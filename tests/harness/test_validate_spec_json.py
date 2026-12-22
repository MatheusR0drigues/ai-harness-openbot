"""Tests for `validate_spec.py --json` (`spec-state.v1`) and backward compatibility."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import check_structure
import pytest
import validate_spec

REPO_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_SCRIPT = REPO_ROOT / "scripts" / "harness" / "validate_spec.py"
PLUGIN_SCRIPT = REPO_ROOT / "plugin" / "scripts" / "validate_spec.py"


def _make_repo(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    (root / "specs").mkdir()
    return root


def _write_full_spec(
    spec_dir: Path,
    *,
    requirements_text: str | None = None,
    design_text: str | None = None,
    tasks_text: str | None = None,
    progress_text: str | None = None,
) -> Path:
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "requirements.md").write_text(
        requirements_text
        if requirements_text is not None
        else (
            "# Requisitos: demo-spec\n\n"
            "## Requisitos\n\n"
            "### Requisito 1: Emissão JSON\n\n"
            "**História:** Como consumidor, quero JSON estruturado, para ler o estado.\n\n"
            "#### Critérios de Aceite\n\n"
            "1. QUANDO `--json` for informado, o sistema DEVE emitir `spec-state.v1`.\n"
            "2. O sistema DEVE preservar o modo texto sem `--json`.\n\n"
            "## Fora de Escopo\n\n"
            "- Chamadas de rede em tempo de validação.\n"
            "- Mutação de arquivos de configuração.\n"
        ),
        encoding="utf-8",
    )
    (spec_dir / "design.md").write_text(
        design_text
        if design_text is not None
        else (
            "# Design: demo-spec\n\n"
            "## Decisões\n\n"
            "| ID | Decisão (uma frase) | Data | Motivo | Alternativa descartada |\n"
            "| :--- | :--- | :--- | :--- | :--- |\n"
            "| D1 | Emitir JSON UTF-8. | 2026-12-21 | Determinismo. | Arquivo temp. |\n\n"
            "## Segurança\n\n"
            "| Ameaça (ID OWASP) | Vetor | Controle | Gate ou teste |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| LLM05 | Entrada malformada. | Parser sem eval. | `test_validate_spec_json.py` |\n\n"
            "Considerado e não coberto: verificação online de hashes remotos.\n"
        ),
        encoding="utf-8",
    )
    (spec_dir / "tasks.md").write_text(
        tasks_text
        if tasks_text is not None
        else (
            "# Plano: demo-spec\n\n"
            "- [x] 1. Fatia 1 — Contrato base\n"
            "  - [x] 1.1 Escrever testes do contrato\n"
            "    - _Requisitos: 1.1_\n"
            "  - [-] 1.2 Implementar emissor JSON\n"
            "    - Demo: `uv run pytest tests/harness/test_validate_spec_json.py -q`\n"
            "    - _Requisitos: 1.1, 1.2_\n"
            "    - _Depende de: 1.1_\n"
            "- [ ] 2. Fatia 2 — Integração\n"
            "  - [~] 2.1 Validar consumidor\n"
            "    - _Requisitos: 1.2_\n"
            "    - _Depende de: 1.2_\n"
            "  - [ ] 2.2 Publicar documentação\n"
            "    - _Requisitos: 1.2_\n"
            "  - [ ]* 2.3 Tarefa opcional de apoio\n"
            "    - _Requisitos: 1.1_\n"
        ),
        encoding="utf-8",
    )
    if progress_text is not None:
        (spec_dir / "progress.md").write_text(progress_text, encoding="utf-8")
    return spec_dir


def _standard_progress(*, correlation_id: str = "n/a", in_progress: str = "2.2") -> str:
    return (
        "# Progresso: demo-spec\n\n"
        "- **Feature:** `demo-spec` em `specs/demo-spec/`\n"
        "- **Fase atual:** Implement\n"
        "- **Última atualização:** 2026-12-21\n\n"
        "## Core State (Estado Ativo)\n\n"
        f"- **Correlation ID:** {correlation_id}\n"
        "- **Sync Mode:** cross-repo\n"
        "- **Wave:** 1\n"
        "- **Concluído:** Gate 1, Gate 2, 1.1\n"
        f"- **Em andamento:** {in_progress}\n"
        "- **Bloqueios e anti-loop:** nenhum\n"
        "- **Próximo passo:** concluir tarefa 2.2\n\n"
        "## Gates\n\n"
        "- [x] Gate 1 (Specify): sensor=`pass` | human=`approved` — validado\n"
        "- [x] Gate 2 (Design): sensor=`pass` | human=`approved` — validado\n"
        "- [ ] Gate 3 (Tasks): sensor=`pass` | human=`waiting` — aguardando humano\n"
        "- [ ] Gate 4 (Implement): sensor=`pending` | human=`pending` — em execução\n\n"
        "## Recall (Decisões Recentes)\n\n"
        "- 2026-12-21 - D1 aprovada - foco em stdlib-only\n"
    )


def test_text_mode_preserved(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_full_spec(root / "specs" / "alpha", progress_text=_standard_progress())
    _write_full_spec(
        root / "specs" / "broken",
        design_text="# Design\n\nSem seção de segurança.\n",
        progress_text=_standard_progress(),
    )

    assert validate_spec.main(["specs/alpha"], root=root) == 0
    assert capsys.readouterr().out == "SPEC VALID: specs/alpha\n"

    assert validate_spec.main(["specs/broken"], root=root) == 1
    out_invalid = capsys.readouterr().out
    assert "SPEC INVALID: specs/broken (1 problem(s))" in out_invalid
    assert "missing section `## Segurança`" in out_invalid

    assert validate_spec.main(["--all"], root=root) == 1
    out_all = capsys.readouterr().out
    assert "SPEC VALID: specs/alpha" in out_all
    assert "SPEC INVALID: specs/broken (1 problem(s))" in out_all

    empty_root = _make_repo(tmp_path / "empty-repo")
    assert validate_spec.main(["--all"], root=empty_root) == 0
    assert "SPECS VALID: no spec folders in specs; nothing to check" in capsys.readouterr().out

    for bad_argv in ([], ["--all", "specs/x"], ["--verbose"]):
        assert validate_spec.main(bad_argv, root=root) == 1
        err_lines = capsys.readouterr().out.splitlines()
        assert err_lines == [
            f"SPEC USAGE ERROR: expected `--all` or one spec folder, got {bad_argv}",
            validate_spec.USAGE,
        ]


@pytest.mark.parametrize(
    "json_first",
    [False, True],
    ids=["path-then-json", "json-then-path"],
)
def test_json_mode_emits_spec_state_v1_valid_and_invalid(
    json_first: bool,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def make_argv(spec_path: str) -> list[str]:
        return ["--json", spec_path] if json_first else [spec_path, "--json"]

    root = _make_repo(tmp_path / "repo")
    (root / "specs" / "_template").mkdir()
    (root / "specs" / ".hidden").mkdir()
    _write_full_spec(root / "specs" / "alpha", progress_text=_standard_progress())
    _write_full_spec(
        root / "specs" / "zeta-invalid",
        requirements_text=(
            "# Requisitos\n\n### Requisito 1: Falho\n\n"
            "**História:** Como usuário, quero erro, para testar.\n\n"
            "#### Critérios de Aceite\n\n"
            "1. O sistema faz algo sem palavra EARS.\n\n"
            "## Fora de Escopo\n\n- Nada.\n"
        ),
        tasks_text="- [ ] 1. Tarefa única\n  - _Requisitos: 1.1_\n",
        progress_text=_standard_progress(),
    )

    code_valid = validate_spec.main(make_argv("specs/alpha"), root=root)
    assert code_valid == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["schemaVersion"] == 1
    assert payload["feature"] == "alpha"
    assert payload["availableFeatures"] == ["alpha", "zeta-invalid"]
    assert payload["phase"] == "Implement"
    assert payload["validatorPassed"] is True
    assert payload["validationErrors"] == []

    assert payload["files"] == {
        "req": {
            "filename": "requirements.md",
            "exists": True,
            "uri": "specs/alpha/requirements.md",
        },
        "des": {"filename": "design.md", "exists": True, "uri": "specs/alpha/design.md"},
        "tsk": {"filename": "tasks.md", "exists": True, "uri": "specs/alpha/tasks.md"},
        "prog": {"filename": "progress.md", "exists": True, "uri": "specs/alpha/progress.md"},
    }

    gates = {g["id"]: g for g in payload["gates"]}
    assert set(gates) == {1, 2, 3, 4}
    assert gates[1] == {
        "id": 1,
        "phase": "Specify",
        "sensor": "pass",
        "human": "approved",
        "label": "Gate 1 (Specify)",
    }
    assert gates[2]["sensor"] == "pass"
    assert gates[2]["human"] == "approved"
    assert gates[3]["sensor"] == "pass"
    assert gates[3]["human"] == "waiting"
    assert gates[4]["sensor"] == "pending"
    assert gates[4]["human"] == "pending"

    assert len(payload["requirements"]) == 1
    req1 = payload["requirements"][0]
    assert req1["id"] == "1"
    assert req1["number"] == 1
    assert "Emissão JSON" in req1["title"]
    assert req1["story"].startswith("Como consumidor")
    crit_by_id = {c["id"]: c for c in req1["criteria"]}
    assert crit_by_id["1.1"]["keyword"] == "QUANDO"
    assert crit_by_id["1.1"]["coveredByTasks"] == ["1.1", "1.2", "2.3"]
    assert crit_by_id["1.2"]["keyword"] == "DEVE"
    assert crit_by_id["1.2"]["coveredByTasks"] == ["1.2", "2.1", "2.2"]

    assert payload["outOfScope"] == [
        "Chamadas de rede em tempo de validação.",
        "Mutação de arquivos de configuração.",
    ]
    assert payload["decisions"] == [
        {
            "id": "D1",
            "summary": "Emitir JSON UTF-8.",
            "date": "2026-12-21",
            "rationale": "Determinismo.",
            "rejectedAlternative": "Arquivo temp.",
        }
    ]
    assert len(payload["threats"]["items"]) == 1
    assert payload["threats"]["items"][0]["owaspId"].startswith("LLM05")
    assert "verificação online" in payload["threats"]["uncoveredNote"]

    tasks_by_id = {t["id"]: t for t in payload["tasks"]}
    assert tasks_by_id["1.1"]["status"] == "done"
    assert tasks_by_id["1.2"]["status"] == "in_progress"
    assert tasks_by_id["1.2"]["demo"] == "uv run pytest tests/harness/test_validate_spec_json.py -q"
    assert tasks_by_id["1.2"]["dependsOn"] == ["1.1"]
    assert tasks_by_id["1.2"]["sliceId"] == "1"
    assert tasks_by_id["1.2"]["sliceTitle"].startswith("1.")
    assert tasks_by_id["2.1"]["status"] == "in_progress"
    # `[ ] 2.2` matches Core State -> Em andamento (`2.2`) so it promotes to `in_progress`.
    assert tasks_by_id["2.2"]["status"] == "in_progress"
    assert tasks_by_id["2.3"]["optional"] is True
    assert tasks_by_id["2.3"]["status"] == "todo"

    assert payload["progress"]["lastUpdated"] == "2026-12-21"
    assert payload["progress"]["coreState"] == {
        "correlationId": "n/a",
        "syncMode": "cross-repo",
        "wave": "1",
        "handoffOrigin": "n/a",
        "peerSpec": "n/a",
        "completed": ["Gate 1", "Gate 2", "1.1"],
        "inProgress": "2.2",
        "nextStep": "concluir tarefa 2.2",
    }
    assert payload["progress"]["antiLoop"] == {"count": 0, "blockerNote": None}
    assert payload["progress"]["recall"] == [
        {"date": "2026-12-21", "summary": "D1 aprovada - foco em stdlib-only"}
    ]
    assert payload["sync"] is None
    assert payload["finalChecks"] == {
        "mandatoryTasksTotal": 6,
        "mandatoryTasksDone": 2,
        "hasIndependentVerdictPass": False,
    }

    code_invalid = validate_spec.main(make_argv("specs/zeta-invalid"), root=root)
    assert code_invalid == 1
    invalid_payload = json.loads(capsys.readouterr().out)
    assert invalid_payload["schemaVersion"] == 1
    assert invalid_payload["validatorPassed"] is False
    assert invalid_payload["validationErrors"] == [
        {
            "file": "specs/zeta-invalid/requirements.md",
            "line": 9,
            "message": invalid_payload["validationErrors"][0]["message"],
        }
    ]
    assert "EARS keyword" in invalid_payload["validationErrors"][0]["message"]


def test_json_mode_all_envelope(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_full_spec(root / "specs" / "a-ok", progress_text=_standard_progress())
    _write_full_spec(
        root / "specs" / "b-fail",
        design_text="# Design\n\nSem ameaças.\n",
        progress_text=_standard_progress(),
    )

    code = validate_spec.main(["--all", "--json"], root=root)
    assert code == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["schemaVersion"] == 1
    assert envelope["validatorPassed"] is False
    assert [s["feature"] for s in envelope["specs"]] == ["a-ok", "b-fail"]
    assert envelope["specs"][0]["validatorPassed"] is True
    assert envelope["specs"][1]["validatorPassed"] is False

    empty_root = _make_repo(tmp_path / "empty")
    assert validate_spec.main(["--json", "--all"], root=empty_root) == 0
    empty_env = json.loads(capsys.readouterr().out)
    assert empty_env == {"schemaVersion": 1, "validatorPassed": True, "specs": []}


def test_json_mode_reads_local_sync_ledger_or_null(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _make_repo(tmp_path / "repo")
    sync_dir = tmp_path / "sync-state"
    sync_dir.mkdir()
    monkeypatch.setenv("AI_HARNESS_SYNC_DIR", str(sync_dir))

    ledger: dict[str, object] = {
        "schema_version": 1,
        "correlation_id": "wave-sync-01",
        "mode": "cross-repo",
        "feature": "alpha",
        "global_status": "PRODUCER_READY",
        "participants": {},
    }
    (sync_dir / "wave-sync-01.json").write_text(json.dumps(ledger), encoding="utf-8")

    _write_full_spec(
        root / "specs" / "alpha",
        progress_text=_standard_progress(correlation_id="wave-sync-01"),
    )
    assert validate_spec.main(["specs/alpha", "--json"], root=root) == 0
    payload_ok = json.loads(capsys.readouterr().out)
    assert payload_ok["validatorPassed"] is True
    assert payload_ok["sync"] == ledger

    for bad_corr in ("n/a", "../escape", "bad..id", "missing-ledger"):
        _write_full_spec(
            root / "specs" / "alpha",
            progress_text=_standard_progress(correlation_id=bad_corr),
        )
        assert validate_spec.main(["specs/alpha", "--json"], root=root) == 0
        payload_null = json.loads(capsys.readouterr().out)
        assert payload_null["validatorPassed"] is True
        assert payload_null["sync"] is None

    # Oversized ledger (> 65536 bytes) must be ignored safely -> sync: None
    (sync_dir / "oversized-id.json").write_text(
        json.dumps({"correlation_id": "oversized-id", "pad": "x" * 70000}),
        encoding="utf-8",
    )
    _write_full_spec(
        root / "specs" / "alpha",
        progress_text=_standard_progress(correlation_id="oversized-id"),
    )
    assert validate_spec.main(["specs/alpha", "--json"], root=root) == 0
    assert json.loads(capsys.readouterr().out)["sync"] is None

    # Symlink ledger must be rejected safely -> sync: None (when platform supports symlinks)
    symlink_target = tmp_path / "outside.json"
    symlink_target.write_text(json.dumps({"correlation_id": "sym-id"}), encoding="utf-8")
    symlink_path = sync_dir / "sym-id.json"
    try:
        os.symlink(symlink_target, symlink_path)
    except OSError:
        pass
    else:
        _write_full_spec(
            root / "specs" / "alpha",
            progress_text=_standard_progress(correlation_id="sym-id"),
        )
        assert validate_spec.main(["specs/alpha", "--json"], root=root) == 0
        assert json.loads(capsys.readouterr().out)["sync"] is None


def test_json_mode_tolerates_legacy_progress_md(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    legacy_progress = (
        "# Progresso: legacy\n\n"
        "- [x] Gate 1 (Specify): aprovado\n"
        "- [ ] Gate 2 (Design): pendente\n\n"
        "Anotação livre sem Core State.\n"
    )
    _write_full_spec(root / "specs" / "legacy", progress_text=legacy_progress)
    assert validate_spec.main(["specs/legacy", "--json"], root=root) == 0
    payload_legacy = json.loads(capsys.readouterr().out)
    assert payload_legacy["progress"]["lastUpdated"] == ""
    assert payload_legacy["progress"]["coreState"] == {
        "correlationId": "n/a",
        "syncMode": "none",
        "wave": "n/a",
        "handoffOrigin": "n/a",
        "peerSpec": "n/a",
        "completed": [],
        "inProgress": None,
        "nextStep": "",
    }
    assert payload_legacy["progress"]["antiLoop"] == {"count": 0, "blockerNote": None}
    assert payload_legacy["progress"]["recall"] == []
    assert payload_legacy["sync"] is None

    _write_full_spec(root / "specs" / "no-progress", progress_text=None)
    assert validate_spec.main(["specs/no-progress", "--json"], root=root) == 0
    payload_missing = json.loads(capsys.readouterr().out)
    assert payload_missing["files"]["prog"]["exists"] is False
    assert payload_missing["progress"]["coreState"]["correlationId"] == "n/a"
    assert payload_missing["sync"] is None


def test_validate_spec_parity_and_platform_neutral() -> None:
    canonical_bytes = CANONICAL_SCRIPT.read_bytes()
    plugin_bytes = PLUGIN_SCRIPT.read_bytes()
    assert canonical_bytes == plugin_bytes

    text = canonical_bytes.decode("utf-8")
    tree = ast.parse(text)
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert sorted(imported - sys.stdlib_module_names) == []

    lowered = text.lower()
    forbidden = (
        ".gem" + "ini",
        "anti" + "gravity",
        "conversation" + "service",
    )
    for term in forbidden:
        assert term not in lowered


def test_progress_template_parses_deterministically() -> None:
    template_path = REPO_ROOT / "plugin" / "skills" / "spec-driven" / "resources" / "progress.md"
    text = template_path.read_text(encoding="utf-8")

    for gate_id in (1, 2, 3, 4):
        assert re.search(
            rf"^- \[ \] Gate {gate_id} \([^)]+\):[^\n]*sensor=`pending`[^\n]*human=`pending`",
            text,
            re.MULTILINE,
        ), f"progress.md template missing standardized double-lock Gate {gate_id}"

    parsed, explicit_phase = validate_spec.parse_progress(
        text,
        gate_sensors={1: "pending", 2: "pending", 3: "pending", 4: "pending"},
    )
    assert explicit_phase == "Specify"
    assert parsed["lastUpdated"] == ""
    assert parsed["coreState"] == {
        "correlationId": "n/a",
        "syncMode": "none",
        "wave": "n/a",
        "handoffOrigin": "n/a",
        "peerSpec": "n/a",
        "completed": [],
        "inProgress": None,
        "nextStep": "",
    }
    assert parsed["antiLoop"] == {"count": 0, "blockerNote": None}
    assert parsed["recall"] == []
    assert parsed["gates"] == [
        {"id": 1, "checked": False, "sensor": "pending", "human": "pending"},
        {"id": 2, "checked": False, "sensor": "pending", "human": "pending"},
        {"id": 3, "checked": False, "sensor": "pending", "human": "pending"},
        {"id": 4, "checked": False, "sensor": "pending", "human": "pending"},
    ]


def test_implementer_agent_documents_in_progress_marker() -> None:
    implementer_path = REPO_ROOT / "plugin" / "agents" / "implementer.md"
    text = implementer_path.read_text(encoding="utf-8")
    lowered = text.lower()

    assert "`[-]`" in text
    assert "`[x]`" in text
    assert "`tasks.md`" in text
    assert "verify.py --fast" in text or "verify --fast" in text
    assert "código `0`" in lowered or "codigo `0`" in lowered or "exit 0" in lowered
    assert re.search(r"inici\w*[^\n]*`\[-\]`|`\[-\]`[^\n]*inici\w*", lowered)
    assert re.search(r"`\[x\]`[^\n]*(?:somente|após|apos)[^\n]*verify", lowered) or re.search(
        r"(?:somente|após|apos)[^\n]*verify[^\n]*`\[x\]`", lowered
    )


def test_spec_driven_skill_documents_optional_spec_board() -> None:
    skill_path = REPO_ROOT / "plugin" / "skills" / "spec-driven" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    lowered = text.lower()

    assert "spec-board-mcp" in text
    assert "open_spec_board" in text
    assert "opcional" in lowered
    assert "gate" in lowered
    assert any(term in lowered for term in ("1 a 4", "1` a `4", "1..4", "cada gate"))
    assert "sem erro" in lowered or "sem degradação" in lowered
    assert check_structure.check_leaks(REPO_ROOT) == []


def test_json_subprocess_emits_utf8_without_pythonutf8_and_relative_missing_path(
    tmp_path: Path,
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_full_spec(
        root / "specs" / "ptbr-spec",
        requirements_text=(
            "# Requisitos: Catálogo e Segurança\n\n"
            "### Requisito 1: Catálogo de Segurança\n\n"
            "**História:** Como auditor, quero validar Catálogo e Segurança, "
            "para preservar acentuação UTF-8.\n\n"
            "#### Critérios de Aceite\n\n"
            "1. QUANDO `--json` rodar no Windows sem `PYTHONUTF8`, "
            "o sistema DEVE emitir Catálogo e Segurança em UTF-8.\n"
            "2. O sistema DEVE preservar acentos sem corrupção.\n\n"
            "## Fora de Escopo\n\n"
            "- Codificação legada cp1252.\n"
        ),
        progress_text=_standard_progress(),
    )

    clean_env = {
        k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING")
    }

    ok_proc = subprocess.run(
        [sys.executable, str(CANONICAL_SCRIPT), "--json", "specs/ptbr-spec"],
        cwd=root,
        env=clean_env,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert ok_proc.returncode == 0
    decoded_ok = ok_proc.stdout.decode("utf-8")
    assert "\ufffd" not in decoded_ok
    payload_ok = json.loads(decoded_ok)
    assert payload_ok["validatorPassed"] is True
    assert "Catálogo" in payload_ok["requirements"][0]["title"]
    assert "Segurança" in payload_ok["requirements"][0]["title"]

    # Missing spec folder passed both as relative and absolute path under root
    for missing_arg in (
        "specs/nonexistent-spec-check",
        str(root / "specs" / "nonexistent-spec-check"),
    ):
        miss_proc = subprocess.run(
            [sys.executable, str(CANONICAL_SCRIPT), "--json", missing_arg],
            cwd=root,
            env=clean_env,
            capture_output=True,
            check=False,
            timeout=15,
        )
        assert miss_proc.returncode == 1
        decoded_miss = miss_proc.stdout.decode("utf-8")
        assert "\ufffd" not in decoded_miss
        payload_miss = json.loads(decoded_miss)
        assert payload_miss["validatorPassed"] is False
        assert payload_miss["validationErrors"]
        err_file = payload_miss["validationErrors"][0]["file"]
        assert err_file == "specs/nonexistent-spec-check"
        assert str(root) not in err_file
        assert not Path(err_file).is_absolute()


def _valid_meta_dict(digest_a: str | None = None, digest_b: str | None = None) -> dict[str, object]:
    da = digest_a or ("jcs-sha256-v1:" + "a" * 64)
    db = digest_b or da
    return {
        "schema_version": "xrepo-spec-meta-v1",
        "correlation_id": "orders-checkout-v2",
        "role": "consumer",
        "interaction_class": "api_data",
        "topology_mode": "federated",
        "touched_edges": ["orders-to-storefront"],
        "depends_on": [],
        "target_contract_digest": da,
        "base_contract_digest": db,
        "new_public_surface": False,
        "touches_auth_or_collections": False,
        "security_threat_delta": "none",
        "affected_paths": ["src/client.py"],
        "destructive_migration": False,
        "change_type": "additive",
        "reversible": True,
        "wave_stage": "rollout",
        "canary_digest": None,
        "conformance_profile": "storefront-v1",
        "rollback_order": [],
    }


def _valid_lock_dict(digest: str | None = None) -> dict[str, object]:
    d = digest or ("jcs-sha256-v1:" + "a" * 64)
    return {
        "schema_version": "xrepo-lock-v1",
        "edges": {
            "orders-to-storefront": {
                "owner_repo": "orders-api",
                "interaction_class": "api_data",
                "sealed_stage": "post_merge",
                "contract_digest": d,
                "anchor_ref": "a" * 40,
                "updated_at": "2026-12-21T12:00:00Z",
            }
        },
    }


def test_parse_executor_human_and_agent_defaults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    tasks_md = (
        "# Plano: exec\n\n"
        "- [ ] 1. Fatia 1\n"
        "  - [ ] 1.1 Tarefa humano PT\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.1_\n"
        "  - [ ] 1.2 Tarefa human EN\n"
        "    - _Executor: human_\n"
        "    - _Requisitos: 1.1_\n"
        "  - [ ] 1.3 Tarefa humano sem italico\n"
        "    - Executor: HUMANO\n"
        "    - _Requisitos: 1.1_\n"
        "  - [ ] 1.4 Tarefa agente PT\n"
        "    - _Executor: agente_\n"
        "    - _Requisitos: 1.2_\n"
        "  - [ ] 1.5 Tarefa agent EN\n"
        "    - _Executor: agent_\n"
        "    - _Requisitos: 1.2_\n"
        "  - [ ] 1.6 Tarefa padrao omitida\n"
        "    - _Requisitos: 1.2_\n"
    )
    _write_full_spec(root / "specs" / "exec-spec", tasks_text=tasks_md)
    assert validate_spec.main(["specs/exec-spec", "--json"], root=root) == 0
    payload = json.loads(capsys.readouterr().out)
    exec_by_id = {t["id"]: t["executor"] for t in payload["tasks"]}
    assert exec_by_id == {
        "1": "agent",
        "1.1": "human",
        "1.2": "human",
        "1.3": "human",
        "1.4": "agent",
        "1.5": "agent",
        "1.6": "agent",
    }


def test_waiting_human_activation_and_blocking_wave(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    tasks_active = (
        "# Plano: wh\n\n"
        "- [ ] 1. Fatia 1\n"
        "  - [x] 1.1 Concluida humana\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.1_\n"
        "  - [ ] 1.2 Humana pronta obrigatoria\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.1_\n"
        "  - [ ] 1.3 Depende de pendente sem dependentes\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.1_\n"
        "    - _Depende de: 1.2_\n"
        "  - [ ] 1.4 Depende de pendente mas bloqueia 2.1\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.1_\n"
        "    - _Depende de: 1.2_\n"
        "- [ ] 2. Fatia 2\n"
        "  - [ ] 2.1 Depende de 1.4\n"
        "    - _Requisitos: 1.2_\n"
        "    - _Depende de: 1.4_\n"
        "  - [ ]* 2.2 Opcional humana pronta\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.2_\n"
    )
    _write_full_spec(
        root / "specs" / "wh-active",
        tasks_text=tasks_active,
        progress_text=_standard_progress(),
    )
    assert validate_spec.main(["specs/wh-active", "--json"], root=root) == 0
    payload_active = json.loads(capsys.readouterr().out)
    assert payload_active["waitingHuman"] == {
        "active": True,
        "pendingTaskIds": ["1.2", "1.4"],
        "blockingWave": "1",
    }

    tasks_clear = (
        "# Plano: wh-clear\n\n"
        "- [x] 1. Fatia 1\n"
        "  - [x] 1.1 Humana concluida\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.1_\n"
        "- [ ] 2. Fatia 2\n"
        "  - [ ] 2.1 Agente pendente\n"
        "    - _Requisitos: 1.2_\n"
        "  - [ ] 2.2 Humana com dep pendente e sem dependentes\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.2_\n"
        "    - _Depende de: 2.1_\n"
        "  - [ ]* 2.3 Opcional humana pronta\n"
        "    - _Executor: humano_\n"
        "    - _Requisitos: 1.2_\n"
    )
    _write_full_spec(
        root / "specs" / "wh-clear",
        tasks_text=tasks_clear,
        progress_text=_standard_progress(),
    )
    assert validate_spec.main(["specs/wh-clear", "--json"], root=root) == 0
    payload_clear = json.loads(capsys.readouterr().out)
    assert payload_clear["waitingHuman"] == {
        "active": False,
        "pendingTaskIds": [],
        "blockingWave": None,
    }


def test_risk_tier_null_for_single_repo_spec(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_full_spec(root / "specs" / "single", progress_text=_standard_progress())
    assert validate_spec.main(["specs/single", "--json"], root=root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["validatorPassed"] is True
    assert payload["validationErrors"] == []
    assert payload["riskTier"] is None


def test_risk_tier_fail_closed_p1_to_p5_hotl_vs_hitl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec_dir = _write_full_spec(root / "specs" / "xrepo-tier", progress_text=_standard_progress())
    (root / ".spec-lock.json").write_text(json.dumps(_valid_lock_dict()), encoding="utf-8")
    meta_path = spec_dir / "spec.meta.json"
    meta_path.write_text(json.dumps(_valid_meta_dict()), encoding="utf-8")

    assert validate_spec.main(["specs/xrepo-tier", "--json"], root=root) == 0
    hotl = json.loads(capsys.readouterr().out)["riskTier"]
    assert hotl["tier"] == "TIER_1_HOTL"
    assert hotl["collapsedGates"] == [1, 2, 3]
    assert [p["id"] for p in hotl["preconditions"]] == ["P1", "P2", "P3", "P4", "P5"]
    assert all(p["passed"] is True for p in hotl["preconditions"])

    # fanout_1_to_n passes with rollout + matching canary_digest, fails without canary_digest
    fanout_ok = _valid_meta_dict()
    fanout_ok["interaction_class"] = "fanout_1_to_n"
    fanout_ok["canary_digest"] = fanout_ok["target_contract_digest"]
    meta_path.write_text(json.dumps(fanout_ok), encoding="utf-8")
    assert validate_spec.main(["specs/xrepo-tier", "--json"], root=root) == 0
    assert json.loads(capsys.readouterr().out)["riskTier"]["tier"] == "TIER_1_HOTL"

    fanout_bad = dict(fanout_ok)
    fanout_bad["canary_digest"] = None
    meta_path.write_text(json.dumps(fanout_bad), encoding="utf-8")
    assert validate_spec.main(["specs/xrepo-tier", "--json"], root=root) == 1
    payload_fanout = json.loads(capsys.readouterr().out)
    assert payload_fanout["validatorPassed"] is False
    assert payload_fanout["validationErrors"]
    rt_fanout = payload_fanout["riskTier"]
    assert rt_fanout["tier"] == "TIER_2_HITL"
    assert rt_fanout["collapsedGates"] == []
    assert next(p for p in rt_fanout["preconditions"] if p["id"] == "P1")["passed"] is False

    # Individual precondition failures P1..P5
    mutations: list[tuple[str, dict[str, object]]] = [
        ("P1", {"role": "producer"}),
        ("P1", {"target_contract_digest": "jcs-sha256-v1:" + "f" * 64}),
        ("P2", {"new_public_surface": True}),
        ("P2", {"touches_auth_or_collections": True}),
        ("P3", {"security_threat_delta": "additive"}),
        ("P4", {"affected_paths": [".agents/hooks.json"]}),
        ("P4", {"affected_paths": ["scripts/harness/cli.py"]}),
        ("P4", {"affected_paths": [".github/workflows/ci.yml"]}),
        ("P4", {"destructive_migration": True}),
        ("P5", {"change_type": "breaking"}),
        ("P5", {"reversible": False}),
    ]
    for expected_failed_id, patch in mutations:
        mutated = _valid_meta_dict()
        mutated.update(patch)
        meta_path.write_text(json.dumps(mutated), encoding="utf-8")
        assert validate_spec.main(["specs/xrepo-tier", "--json"], root=root) == 0
        rt = json.loads(capsys.readouterr().out)["riskTier"]
        assert rt["tier"] == "TIER_2_HITL"
        assert rt["collapsedGates"] == []
        failed_p = next(p for p in rt["preconditions"] if p["id"] == expected_failed_id)
        assert failed_p["passed"] is False

    # Malformed spec.meta.json fails closed to TIER_2_HITL AND marks validatorPassed=False
    meta_path.write_text("{not-json", encoding="utf-8")
    assert validate_spec.main(["specs/xrepo-tier", "--json"], root=root) == 1
    payload_bad = json.loads(capsys.readouterr().out)
    assert payload_bad["validatorPassed"] is False
    assert payload_bad["validationErrors"]
    rt_bad = payload_bad["riskTier"]
    assert rt_bad["tier"] == "TIER_2_HITL"
    assert rt_bad["collapsedGates"] == []
    assert next(p for p in rt_bad["preconditions"] if p["id"] == "P1")["passed"] is False

    # Symlink spec.meta.json fails closed to TIER_2_HITL AND marks validatorPassed=False
    meta_path.write_text(json.dumps(_valid_meta_dict()), encoding="utf-8")
    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self.name == "spec.meta.json":
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    assert validate_spec.main(["specs/xrepo-tier", "--json"], root=root) == 1
    payload_sym = json.loads(capsys.readouterr().out)
    assert payload_sym["validatorPassed"] is False
    assert payload_sym["validationErrors"]
    assert payload_sym["riskTier"]["tier"] == "TIER_2_HITL"
    assert payload_sym["riskTier"]["collapsedGates"] == []
    p1_sym = next(p for p in payload_sym["riskTier"]["preconditions"] if p["id"] == "P1")
    assert p1_sym["passed"] is False
    assert payload_sym["crossRepo"]["meta"]["valid"] is False


def test_cross_repo_meta_lock_handoffs_budget_and_symlink_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec_dir = _write_full_spec(root / "specs" / "xr", progress_text=_standard_progress())

    assert validate_spec.main(["specs/xr", "--json"], root=root) == 0
    assert json.loads(capsys.readouterr().out)["crossRepo"] is None

    target_digest = "jcs-sha256-v1:" + "a" * 64
    other_digest = "jcs-sha256-v1:" + "d" * 64
    (spec_dir / "spec.meta.json").write_text(
        json.dumps(_valid_meta_dict(digest_a=target_digest)), encoding="utf-8"
    )
    (root / ".spec-lock.json").write_text(
        json.dumps(_valid_lock_dict(digest=target_digest)), encoding="utf-8"
    )
    (spec_dir / "handoff-ok.md").write_text(
        f"# Handoff OK\n\nDigest: {target_digest}\n", encoding="utf-8"
    )
    over_budget_text = f"# Handoff Large\n\nDigest: {other_digest}\n\n" + ("word " * 1300)
    (spec_dir / "handoff-large.md").write_text(over_budget_text, encoding="utf-8")
    (spec_dir / "nested").mkdir()
    (spec_dir / "nested" / "handoff-ignored.md").write_text("ignored\n", encoding="utf-8")

    assert validate_spec.estimate_tokens("") == 0
    assert validate_spec.estimate_tokens("hello world") == 3

    # handoff-large.md exceeds 1500 tokens & mismatched digest -> exit 1 + validatorPassed=False
    assert validate_spec.main(["specs/xr", "--json"], root=root) == 1
    payload_xr = json.loads(capsys.readouterr().out)
    assert payload_xr["validatorPassed"] is False
    assert payload_xr["validationErrors"]
    xr = payload_xr["crossRepo"]
    assert xr is not None
    assert xr["meta"]["valid"] is True
    assert xr["meta"]["role"] == "consumer"
    assert xr["lock"]["valid"] is True
    assert len(xr["lock"]["edges"]) == 1
    assert xr["lock"]["edges"][0]["edge"] == "orders-to-storefront"
    assert xr["lock"]["edges"][0]["sealed_stage"] == "post_merge"

    handoffs = {h["filename"]: h for h in xr["handoffs"]}
    assert set(handoffs) == {"handoff-ok.md", "handoff-large.md"}
    assert handoffs["handoff-ok.md"]["withinBudget"] is True
    assert handoffs["handoff-ok.md"]["estimatedTokens"] <= 1500
    assert handoffs["handoff-ok.md"]["digests"] == [target_digest]
    assert handoffs["handoff-ok.md"]["digestMatches"] is True
    assert handoffs["handoff-large.md"]["withinBudget"] is False
    assert handoffs["handoff-large.md"]["estimatedTokens"] > 1500
    assert handoffs["handoff-large.md"]["digests"] == [other_digest]
    assert handoffs["handoff-large.md"]["digestMatches"] is False

    # Symlink handoff-* and .spec-lock.json must be rejected without leaking paths
    outside = tmp_path / "secret-outside.md"
    outside.write_text("secret data\n", encoding="utf-8")
    sym_handoff = spec_dir / "handoff-sym.md"
    try:
        os.symlink(outside, sym_handoff)
    except OSError:
        sym_handoff.write_text("simulated symlink\n", encoding="utf-8")

    orig_is_symlink = Path.is_symlink

    def fake_symlink(self: Path) -> bool:
        if self.name in ("handoff-sym.md", ".spec-lock.json"):
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_symlink)
    assert validate_spec.main(["specs/xr", "--json"], root=root) == 1
    payload_xr_sym = json.loads(capsys.readouterr().out)
    assert payload_xr_sym["validatorPassed"] is False
    xr_sym = payload_xr_sym["crossRepo"]
    assert "handoff-sym.md" not in {h["filename"] for h in xr_sym["handoffs"]}
    assert xr_sym["lock"]["valid"] is False
    assert str(root) not in (xr_sym["lock"]["error"] or "")


def test_progress_handoff_origin_peer_spec_and_template_line_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    progress_with_xrepo = (
        "# Progresso: xrepo\n\n"
        "- **Feature:** `xrepo` em `specs/xrepo/`\n"
        "- **Fase atual:** Implement\n"
        "- **Última atualização:** 2026-12-22\n\n"
        "## Core State (Estado Ativo)\n\n"
        "- **Correlation ID:** corr-1\n"
        "- **Sync Mode:** cross-repo\n"
        "- **Wave:** 2\n"
        "- **Handoff Origem:** orders-api@jcs-sha256-v1:"
        + ("0" * 64)
        + " (specs/orders/handoff-storefront.md)\n"
        "- **Spec Par:** orders-api:specs/orders-v2\n"
        "- **Concluído:** Gate 1\n"
        "- **Em andamento:** 1.1\n"
        "- **Bloqueios e anti-loop:** nenhum\n"
        "- **Próximo passo:** continuar\n"
    )
    _write_full_spec(root / "specs" / "xrepo-prog", progress_text=progress_with_xrepo)
    assert validate_spec.main(["specs/xrepo-prog", "--json"], root=root) == 0
    cs = json.loads(capsys.readouterr().out)["progress"]["coreState"]
    assert cs["handoffOrigin"].startswith("orders-api@jcs-sha256-v1:")
    assert cs["peerSpec"] == "orders-api:specs/orders-v2"

    template_path = REPO_ROOT / "plugin" / "skills" / "spec-driven" / "resources" / "progress.md"
    template_text = template_path.read_text(encoding="utf-8")
    assert "Handoff Origem:" in template_text
    assert "Spec Par:" in template_text
    assert len(template_text.splitlines()) <= 45


def test_single_repo_backward_compatibility_and_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_full_spec(root / "specs" / "legacy-single", progress_text=_standard_progress())
    assert validate_spec.main(["specs/legacy-single"], root=root) == 0
    assert "SPEC VALID" in capsys.readouterr().out

    assert validate_spec.main(["specs/legacy-single", "--json"], root=root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["waitingHuman"] == {
        "active": False,
        "pendingTaskIds": [],
        "blockingWave": None,
    }
    assert payload["riskTier"] is None
    assert payload["crossRepo"] is None
    assert all(t["executor"] == "agent" for t in payload["tasks"])
    assert payload["progress"]["coreState"]["handoffOrigin"] == "n/a"
    assert payload["progress"]["coreState"]["peerSpec"] == "n/a"

    canonical_bytes = CANONICAL_SCRIPT.read_bytes()
    assert canonical_bytes == PLUGIN_SCRIPT.read_bytes()
    lowered = canonical_bytes.decode("utf-8").lower()
    for term in (".gem" + "ini", "anti" + "gravity", "conversation" + "service"):
        assert term not in lowered
