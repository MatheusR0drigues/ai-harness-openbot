"""Tests for cross-repo specs, JCS canonicalization, and human DAG nodes."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

import config
import pytest
import validate_spec

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "specs"
DIGEST_RE = re.compile(r"^jcs-sha256-v1:[0-9a-f]{64}$")


def _make_repo(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    (root / "specs").mkdir()
    return root


def _write_minimal_spec(spec_dir: Path, tasks_text: str, progress_text: str | None = None) -> Path:
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "requirements.md").write_text(
        "# Requisitos\n\n### Requisito 1: Fluxo\n\n"
        "**História:** Como operador, quero validar o DAG, para evitar dessincronia.\n\n"
        "#### Critérios de Aceite\n\n"
        "1. QUANDO o DAG for validado, o sistema DEVE verificar dependências.\n\n"
        "## Fora de Escopo\n\n- Nada.\n",
        encoding="utf-8",
    )
    (spec_dir / "design.md").write_text(
        "# Design\n\n## Segurança\n\n| Ameaça | Controle |\n",
        encoding="utf-8",
    )
    (spec_dir / "tasks.md").write_text(tasks_text, encoding="utf-8")
    if progress_text is not None:
        (spec_dir / "progress.md").write_text(progress_text, encoding="utf-8")
    return spec_dir


@pytest.mark.parametrize(
    ("meta_line", "expected"),
    [
        ("  - _Executor: humano_\n", "human"),
        ("  - _Executor: human_\n", "human"),
        ("  _Executor: HUMANO_\n", "human"),
        ("  - _Executor: agente_\n", "agent"),
        ("  - _Executor: agent_\n", "agent"),
        ("", "agent"),
    ],
    ids=["humano", "human", "HUMANO-no-bullet", "agente", "agent", "omitted"],
)
def test_parse_tasks_executor_human_and_agent_variants(meta_line: str, expected: str) -> None:
    text = f"- [ ] 1. Executar etapa\n{meta_line}"

    tasks = validate_spec.parse_tasks(text)

    assert len(tasks) == 1
    assert tasks[0].executor == expected


def test_invalid_executor_value_fails_with_line_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_minimal_spec(
        root / "specs" / "bad-exec",
        "- [ ] 1. Tarefa com executor inválido\n  - _Executor: robo_\n",
    )

    code = validate_spec.main(["specs/bad-exec"], root=root)
    out = capsys.readouterr().out

    assert code == 1
    assert "specs/bad-exec/tasks.md:2: task 1: invalid executor 'robo'" in out


@pytest.mark.parametrize(
    ("tasks_text", "expected_pending_id"),
    [
        ("- [ ] 1. Base\n- [x] 2. Dependente\n  - _Depende de: 1_\n", "1"),
        ("- [~] 1. Base\n- [x] 2. Dependente\n  - _Depende de: 1_\n", "1"),
        ("- [-] 1. Base\n- [x] 2. Dependente\n  - _Depende de: 1_\n", "1"),
        (
            "- [ ] 1. Base\n"
            "- [x] 2. Intermediária\n"
            "  - _Depende de: 1_\n"
            "- [x] 3. Final\n"
            "  - _Depende de: 2_\n",
            "1",
        ),
        (
            "- [ ] 1. Base\n"
            "- [ ] 2. Pai com dependência\n"
            "  - _Depende de: 1_\n"
            "  - [x] 2.1 Sub-tarefa concluída antes da base\n",
            "1",
        ),
        (
            "- [x] 1. Pai concluído prematuramente\n"
            "  - [ ] 1.1 Sub-tarefa obrigatória pendente\n"
            "- [x] 2. Consumidor do pai\n"
            "  - _Depende de: 1_\n",
            "1.1",
        ),
    ],
    ids=[
        "direct-unchecked",
        "direct-tilde",
        "direct-dash",
        "transitive-3-2-1",
        "inherited-from-ancestor",
        "mandatory-subtask-of-referenced-parent",
    ],
)
def test_completed_task_depending_on_incomplete_mandatory_fails(
    tasks_text: str,
    expected_pending_id: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_minimal_spec(root / "specs" / "dag-sync", tasks_text)

    code = validate_spec.main(["specs/dag-sync"], root=root)
    out = capsys.readouterr().out

    assert code == 1
    assert "completed task depends on incomplete mandatory task" in out
    assert f"task {expected_pending_id}" in out


def test_optional_pending_subtask_and_valid_ptbr_do_not_trigger_sync_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_minimal_spec(
        root / "specs" / "ok-optional",
        "- [x] 1. Pai concluído\n"
        "  - [ ]* 1.1 Sub-tarefa opcional pendente\n"
        "- [x] 2. Depende do pai\n"
        "  - _Depende de: 1_\n",
        progress_text="# Progresso\n\nVEREDITO: PASS\n",
    )
    shutil.copytree(FIXTURES / "valid-ptbr", root / "specs" / "valid-ptbr")

    code_opt = validate_spec.main(["specs/ok-optional"], root=root)
    out_opt = capsys.readouterr().out
    code_ptbr = validate_spec.main(["specs/valid-ptbr"], root=root)
    out_ptbr = capsys.readouterr().out

    assert code_opt == 0
    assert out_opt.strip() == "SPEC VALID: specs/ok-optional"
    assert code_ptbr == 0
    assert out_ptbr.strip() == "SPEC VALID: specs/valid-ptbr"


def test_completed_task_blocked_by_pending_human_node(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_minimal_spec(
        root / "specs" / "human-gate",
        "- [ ] 1. Aprovar mudança em produção\n"
        "  - _Executor: humano_\n"
        "- [x] 2. Publicar release\n"
        "  - _Depende de: 1_\n",
    )

    code = validate_spec.main(["specs/human-gate"], root=root)
    out = capsys.readouterr().out

    assert code == 1
    assert "specs/human-gate/tasks.md:3: task 2:" in out
    assert "incomplete mandatory task 1 (executor=human)" in out


def test_jcs_canonicalization_determinism_and_strict_rejections() -> None:
    raw_a = (
        '{\n  "z": "linha1\\r\\nlinha2",\n'
        '  "a": {"\\ue000": 1, "\\ud83d\\ude00": 2},\n'
        '  "num": -0.0\n}'
    )
    raw_b = '{"num":0,"a":{"\\ud83d\\ude00":2,"\\ue000":1},"z":"linha1\\nlinha2"}'
    obj_a = validate_spec.load_json_strict(raw_a, "a.json")
    obj_b = validate_spec.load_json_strict(raw_b, "b.json")

    canon_a = validate_spec.canonicalize_jcs(obj_a)
    canon_b = validate_spec.canonicalize_jcs(obj_b)
    digest_a = validate_spec.jcs_sha256_v1(obj_a)
    digest_b = validate_spec.jcs_sha256_v1(obj_b)

    assert canon_a == canon_b
    assert digest_a == digest_b
    assert DIGEST_RE.match(digest_a)
    # UTF-16BE sorting places surrogate pair U+1F600 before BMP U+E000.
    assert canon_a.index("\U0001f600") < canon_a.index("\ue000")
    assert '"num":0' in canon_a

    with pytest.raises(ValueError, match="duplicate"):
        validate_spec.load_json_strict('{"a": 1, "a": 2}', "dup.json")

    for bad_json in ('{"v": NaN}', '{"v": Infinity}', '{"v": -Infinity}'):
        with pytest.raises(ValueError):
            validate_spec.load_json_strict(bad_json, "bad.json")

    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            validate_spec.canonicalize_jcs({"v": bad_float})


def test_semantic_state_mutation_changes_jcs_digest() -> None:
    base: dict[str, object] = {
        "odcs_lite": {"kind": "DataContract", "version": "1.0.0"},
        "states": ["draft", "active"],
        "transitions": [{"from": "draft", "to": "active"}],
        "enums": {"channel": ["web", "api"]},
        "approved_scenarios": ["draft transitions to active via api"],
    }
    base_digest = validate_spec.jcs_sha256_v1(base)

    mut_state = {**base, "states": ["draft", "active", "archived"]}
    mut_transition = {**base, "transitions": [{"from": "draft", "to": "archived"}]}
    mut_enum = {**base, "enums": {"channel": ["web", "api", "cli"]}}
    mut_scenario = {
        **base,
        "approved_scenarios": ["draft transitions to active via web"],
    }

    digests = {
        validate_spec.jcs_sha256_v1(mut_state),
        validate_spec.jcs_sha256_v1(mut_transition),
        validate_spec.jcs_sha256_v1(mut_enum),
        validate_spec.jcs_sha256_v1(mut_scenario),
    }
    assert base_digest not in digests
    assert len(digests) == 4


SAMPLE_DIGEST = "jcs-sha256-v1:" + ("a" * 64)
ALT_DIGEST = "jcs-sha256-v1:" + ("b" * 64)
SHA40_ANCHOR = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def _base_meta(**overrides: object) -> dict[str, object]:
    meta: dict[str, object] = {
        "schema_version": "xrepo-spec-meta-v1",
        "correlation_id": "orders-checkout-v2",
        "role": "producer",
        "interaction_class": "api_data",
        "topology_mode": "federated",
        "touched_edges": ["orders-to-storefront"],
        "depends_on": [],
        "target_contract_digest": SAMPLE_DIGEST,
        "security_threat_delta": "none",
    }
    meta.update(overrides)
    return meta


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def test_single_repo_spec_without_meta_remains_valid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_minimal_spec(root / "specs" / "single-repo", "- [ ] 1. Tarefa unica\n")

    code = validate_spec.main(["specs/single-repo"], root=root)
    out = capsys.readouterr().out

    assert code == 0
    assert out.strip() == "SPEC VALID: specs/single-repo"


def test_spec_meta_v1_required_fields_and_patterns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "valid-meta", "- [ ] 1. Exportar contrato\n")
    _write_json(spec / "spec.meta.json", _base_meta())

    assert validate_spec.main(["specs/valid-meta"], root=root) == 0
    assert capsys.readouterr().out.strip() == "SPEC VALID: specs/valid-meta"

    invalid_cases: list[dict[str, object]] = [
        _base_meta(schema_version="xrepo-spec-meta-v0"),
        _base_meta(correlation_id="Invalid_Upper!"),
        _base_meta(role="peer"),
        _base_meta(interaction_class="rpc"),
        _base_meta(topology_mode="centralized"),
        _base_meta(touched_edges=[]),
        _base_meta(touched_edges=["Invalid_Edge"]),
        _base_meta(depends_on="orders-to-storefront"),
        _base_meta(target_contract_digest="sha256:" + ("a" * 64)),
        _base_meta(security_threat_delta="critical"),
    ]
    for bad in invalid_cases:
        _write_json(spec / "spec.meta.json", bad)
        assert validate_spec.main(["specs/valid-meta"], root=root) == 1
        assert "SPEC INVALID:" in capsys.readouterr().out

    for required_key in (
        "schema_version",
        "correlation_id",
        "role",
        "interaction_class",
        "topology_mode",
        "touched_edges",
        "depends_on",
        "target_contract_digest",
        "security_threat_delta",
    ):
        missing = _base_meta()
        missing.pop(required_key)
        _write_json(spec / "spec.meta.json", missing)
        assert validate_spec.main(["specs/valid-meta"], root=root) == 1
        assert required_key in capsys.readouterr().out


def test_bidirectional_requires_rollback_order_and_acyclic_depends_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    (root / "harness.toml").write_text(
        '[project]\nname = "orders-api"\n\n'
        "[ecosystem]\n"
        'name = "orders-api"\n'
        'role = "hybrid"\n'
        'communicates_with = ["orders-api", "billing-api"]\n',
        encoding="utf-8",
    )
    cfg = config.load(root / "harness.toml", harness_root=REPO_ROOT)
    assert cfg.ecosystem.communicates_with == ("orders-api", "billing-api")

    spec = _write_minimal_spec(root / "specs" / "bidir", "- [ ] 1. Sync bidirecional\n")
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            role="hybrid",
            interaction_class="bidirectional",
            rollback_order=["orders-to-billing", "billing-to-orders"],
            depends_on=[{"from": "step-a", "to": "step-b"}],
        ),
    )
    assert validate_spec.main(["specs/bidir"], root=root) == 0
    assert "SPEC VALID:" in capsys.readouterr().out

    # Missing or empty rollback_order fails.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(role="hybrid", interaction_class="bidirectional", rollback_order=[]),
    )
    assert validate_spec.main(["specs/bidir"], root=root) == 1
    assert "rollback_order" in capsys.readouterr().out

    # Cycle in depends_on (object edges) fails.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            role="hybrid",
            interaction_class="bidirectional",
            rollback_order=["step-a"],
            depends_on=[
                {"from": "step-a", "to": "step-b"},
                {"from": "step-b", "to": "step-a"},
            ],
        ),
    )
    assert validate_spec.main(["specs/bidir"], root=root) == 1
    assert "cycle" in capsys.readouterr().out.lower()

    # Self-referencing string node in depends_on also fails.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            role="hybrid",
            interaction_class="bidirectional",
            rollback_order=["step-a"],
            depends_on=["orders-to-storefront"],
        ),
    )
    assert validate_spec.main(["specs/bidir"], root=root) == 1
    assert "cycle" in capsys.readouterr().out.lower()


def test_fanout_1_to_n_requires_profile_stage_and_canary_digest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "fanout", "- [ ] 1. Onda 1->N\n")

    # Canary stage passes without canary_digest.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            interaction_class="fanout_1_to_n",
            conformance_profile="storefront-v1",
            wave_stage="canary",
        ),
    )
    assert validate_spec.main(["specs/fanout"], root=root) == 0
    assert "SPEC VALID:" in capsys.readouterr().out

    # Rollout stage without canary_digest fails.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            role="consumer",
            interaction_class="fanout_1_to_n",
            conformance_profile="storefront-v1",
            wave_stage="rollout",
        ),
    )
    assert validate_spec.main(["specs/fanout"], root=root) == 1
    assert "canary_digest" in capsys.readouterr().out

    # Rollout stage with valid canary_digest passes.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            role="consumer",
            interaction_class="fanout_1_to_n",
            conformance_profile="storefront-v1",
            wave_stage="rollout",
            canary_digest=SAMPLE_DIGEST,
        ),
    )
    assert validate_spec.main(["specs/fanout"], root=root) == 0
    assert "SPEC VALID:" in capsys.readouterr().out

    # Missing conformance_profile fails.
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            interaction_class="fanout_1_to_n",
            conformance_profile="",
            wave_stage="canary",
        ),
    )
    assert validate_spec.main(["specs/fanout"], root=root) == 1
    assert "conformance_profile" in capsys.readouterr().out


def test_semantic_state_odcs_lite_and_approved_scenarios(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "semantic", "- [ ] 1. Contrato semantico\n")
    semantic_contract: dict[str, object] = {
        "odcs_lite": {"kind": "DataContract", "version": "1.0.0"},
        "states": ["draft", "approved"],
        "transitions": [{"from": "draft", "to": "approved"}],
        "enums": {"channel": ["web", "api"]},
        "approved_scenarios": ["draft transitions to approved via api"],
    }
    digest = validate_spec.jcs_sha256_v1(semantic_contract)

    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            interaction_class="semantic_state",
            target_contract_digest=digest,
            semantic_contract=semantic_contract,
        ),
    )
    assert validate_spec.main(["specs/semantic"], root=root) == 0
    assert "SPEC VALID:" in capsys.readouterr().out

    # Also accepted via semantic_contract_path without any .schema.json file.
    _write_json(root / "contracts" / "lifecycle.semantic.json", semantic_contract)
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            interaction_class="semantic_state",
            target_contract_digest=digest,
            semantic_contract_path="contracts/lifecycle.semantic.json",
        ),
    )
    assert validate_spec.main(["specs/semantic"], root=root) == 0
    assert "SPEC VALID:" in capsys.readouterr().out

    # Empty approved_scenarios fails.
    empty_scenarios: dict[str, object] = {**semantic_contract, "approved_scenarios": []}
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            interaction_class="semantic_state",
            target_contract_digest=validate_spec.jcs_sha256_v1(empty_scenarios),
            semantic_contract=empty_scenarios,
        ),
    )
    assert validate_spec.main(["specs/semantic"], root=root) == 1
    assert "approved_scenarios" in capsys.readouterr().out


def test_spec_lock_v1_validation_and_immutable_anchor(tmp_path: Path) -> None:
    root = _make_repo(tmp_path / "repo")
    lock_path = root / ".spec-lock.json"
    _write_json(
        lock_path,
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "anchor_ref": SHA40_ANCHOR,
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )
    problems, lock_obj = validate_spec.validate_spec_lock(root)
    assert problems == []
    assert lock_obj is not None

    for bad_anchor in ("main", "master", "latest", "HEAD", "head"):
        _write_json(
            lock_path,
            {
                "schema_version": "xrepo-lock-v1",
                "edges": {
                    "orders-to-storefront": {
                        "owner_repo": "orders-api",
                        "interaction_class": "api_data",
                        "contract_digest": SAMPLE_DIGEST,
                        "anchor_ref": bad_anchor,
                        "sealed_stage": "post_merge",
                        "updated_at": "2026-12-21T12:00:00Z",
                    }
                },
            },
        )
        bad_problems, _ = validate_spec.validate_spec_lock(root)
        assert bad_problems
        assert any("anchor_ref" in p for p in bad_problems)

    # Non-UTC timestamp or missing anchor_ref in post_merge fails.
    _write_json(
        lock_path,
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00-03:00",
                }
            },
        },
    )
    ts_problems, _ = validate_spec.validate_spec_lock(root)
    assert len(ts_problems) >= 2


def test_spec_meta_and_lock_reject_traversal_and_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "sec-check", "- [ ] 1. Validar seguranca\n")

    for bad_path in ("/etc/passwd", "C:\\secrets\\key.json", "../outside.md", "contracts\\a.json"):
        _write_json(spec / "spec.meta.json", _base_meta(handoff_path=bad_path))
        problems, _ = validate_spec.validate_spec_meta(spec, root, "specs/sec-check")
        assert problems, f"expected rejection for path {bad_path!r}"

    # Symlink escaping root rejected via monkeypatch.
    _write_json(spec / "spec.meta.json", _base_meta())
    orig_is_symlink = Path.is_symlink

    def fake_meta_symlink(self: Path) -> bool:
        return self.name == "spec.meta.json" or orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_meta_symlink)
    sym_problems, _ = validate_spec.validate_spec_meta(spec, root, "specs/sec-check")
    assert any("symlink" in p.lower() for p in sym_problems)
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    # Synthetic secret assembled at runtime rejected in both spec.meta.json and .spec-lock.json.
    synthetic_gh = "ghp" + "_" + ("A" * 36)
    _write_json(spec / "spec.meta.json", _base_meta(note=synthetic_gh))
    secret_meta_problems, _ = validate_spec.validate_spec_meta(spec, root, "specs/sec-check")
    assert any("secret" in p.lower() for p in secret_meta_problems)
    assert synthetic_gh not in "\n".join(secret_meta_problems)

    synthetic_aws = "AKIA" + "1234567890ABCDEF"
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "sealed_stage": "pre_review",
                    "updated_at": "2026-12-21T12:00:00Z",
                    "note": synthetic_aws,
                }
            },
        },
    )
    secret_lock_problems, _ = validate_spec.validate_spec_lock(root)
    assert any("secret" in p.lower() for p in secret_lock_problems)
    assert synthetic_aws not in "\n".join(secret_lock_problems)

    # Symlinked .spec-lock.json rejected.
    _write_json(
        root / ".spec-lock.json",
        {"schema_version": "xrepo-lock-v1", "edges": {}},
    )

    def fake_lock_symlink(self: Path) -> bool:
        return self.name == ".spec-lock.json" or orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_lock_symlink)
    sym_lock_problems, _ = validate_spec.validate_spec_lock(root)
    assert any("symlink" in p.lower() for p in sym_lock_problems)
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)
    assert os.path.isabs(str(root))


def test_two_stage_sealing_pre_review_independent_of_git_sha(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "tempo1", "- [ ] 1. Tempo 1\n")
    _write_json(spec / "spec.meta.json", _base_meta())
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "sealed_stage": "pre_review",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )

    code = validate_spec.main(["specs/tempo1"], root=root)
    out = capsys.readouterr().out

    assert code == 0
    assert out.strip() == "SPEC VALID: specs/tempo1"


def test_seal_lock_post_merge_accepts_sha40_tag_and_rejects_mutable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    (root / "harness.toml").write_text(
        '[project]\nname = "orders-api"\n\n[ecosystem]\nname = "orders-api"\nrole = "producer"\n',
        encoding="utf-8",
    )
    spec = _write_minimal_spec(root / "specs" / "tempo2", "- [ ] 1. Tempo 2\n")
    _write_json(spec / "spec.meta.json", _base_meta())

    # SHA-40 accepted.
    code_sha = validate_spec.main(
        [
            "--seal-lock",
            "specs/tempo2",
            "--anchor-ref",
            SHA40_ANCHOR,
            "--updated-at",
            "2026-12-21T12:00:00Z",
        ],
        root=root,
    )
    assert code_sha == 0
    assert "LOCK SEALED:" in capsys.readouterr().out

    lock_raw = (root / ".spec-lock.json").read_bytes()
    assert b"\r\n" not in lock_raw
    lock_data = json.loads(lock_raw.decode("utf-8"))
    entry = lock_data["edges"]["orders-to-storefront"]
    assert entry["owner_repo"] == "orders-api"
    assert entry["sealed_stage"] == "post_merge"
    assert entry["anchor_ref"] == SHA40_ANCHOR
    assert entry["contract_digest"] == SAMPLE_DIGEST
    assert entry["updated_at"] == "2026-12-21T12:00:00Z"

    # Immutable tag accepted.
    code_tag = validate_spec.main(
        [
            "--seal-lock",
            "specs/tempo2",
            "--anchor-ref",
            "v1.4.0",
            "--updated-at",
            "2026-12-21T12:00:00Z",
        ],
        root=root,
    )
    assert code_tag == 0
    assert "LOCK SEALED:" in capsys.readouterr().out
    assert (
        json.loads((root / ".spec-lock.json").read_text(encoding="utf-8"))["edges"][
            "orders-to-storefront"
        ]["anchor_ref"]
        == "v1.4.0"
    )

    # Mutable anchors rejected without modifying .spec-lock.json.
    for mutable in ("main", "master", "latest", "HEAD", "head"):
        code_bad = validate_spec.main(
            [
                "--seal-lock",
                "specs/tempo2",
                "--anchor-ref",
                mutable,
                "--updated-at",
                "2026-12-21T12:00:00Z",
            ],
            root=root,
        )
        assert code_bad == 1
        _ = capsys.readouterr().out
        assert (
            json.loads((root / ".spec-lock.json").read_text(encoding="utf-8"))["edges"][
                "orders-to-storefront"
            ]["anchor_ref"]
            == "v1.4.0"
        )


def test_stale_base_contract_digest_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "stale-base", "- [ ] 1. Atualizar contrato\n")
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "anchor_ref": SHA40_ANCHOR,
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )
    _write_json(
        spec / "spec.meta.json",
        _base_meta(
            base_contract_digest=ALT_DIGEST,
            target_contract_digest="jcs-sha256-v1:" + ("c" * 64),
        ),
    )

    assert validate_spec.main(["specs/stale-base"], root=root) == 1
    assert "stale base_contract_digest" in capsys.readouterr().out

    assert (
        validate_spec.main(
            [
                "--seal-lock",
                "specs/stale-base",
                "--anchor-ref",
                "v1.5.0",
                "--updated-at",
                "2026-12-21T12:00:00Z",
            ],
            root=root,
        )
        == 1
    )
    assert "stale base_contract_digest" in capsys.readouterr().out


def test_generated_ecosystem_index_drift_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    (root / "harness.toml").write_text(
        '[project]\nname = "orders-api"\n\n'
        "[ecosystem]\n"
        'name = "orders-api"\n'
        'role = "producer"\n'
        'owned_edges = ["orders-to-storefront"]\n',
        encoding="utf-8",
    )
    _write_minimal_spec(root / "specs" / "demo", "- [ ] 1. Validar indice\n")
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "anchor_ref": SHA40_ANCHOR,
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )

    assert (
        validate_spec.main(
            ["--render-ecosystem-index", "--repo-root", str(root), "--write"],
            root=root,
        )
        == 0
    )
    _ = capsys.readouterr().out
    index_file = root / "docs" / "context" / "ecosystem-contracts.md"
    assert index_file.is_file()
    assert "<!-- generated-by: ai-harness -->" in index_file.read_text(encoding="utf-8")

    assert validate_spec.main(["--check-ecosystem-index", "--repo-root", str(root)]) == 0
    _ = capsys.readouterr().out
    assert validate_spec.main(["--all"], root=root) == 0
    _ = capsys.readouterr().out

    # Manual edit keeping the generated marker must fail with regeneration guidance.
    index_file.write_text(
        index_file.read_text(encoding="utf-8") + "\n<!-- manual edit -->\n",
        encoding="utf-8",
    )
    assert validate_spec.main(["--check-ecosystem-index", "--repo-root", str(root)]) == 1
    out_check = capsys.readouterr().out
    assert "--render-ecosystem-index" in out_check

    assert validate_spec.main(["--all"], root=root) == 1
    out_all = capsys.readouterr().out
    assert "--render-ecosystem-index" in out_all


def _hotl_consumer_meta(**overrides: object) -> dict[str, object]:
    meta: dict[str, object] = _base_meta(
        role="consumer",
        interaction_class="api_data",
        new_public_surface=False,
        touches_auth_or_collections=False,
        security_threat_delta="none",
        affected_paths=["src/adapters/orders.py", "tests/test_orders.py"],
        destructive_migration=False,
        change_type="additive",
        reversible=True,
    )
    meta.update(overrides)
    return meta


def test_emit_handoff_generates_complete_brief(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "checkout-sync", "- [ ] 1. Consumir contrato\n")
    _write_json(spec / "spec.meta.json", _base_meta())

    code_stdout = validate_spec.main(
        ["--emit-handoff", "specs/checkout-sync", "--target-repo", "storefront"],
        root=root,
    )
    out = capsys.readouterr().out

    assert code_stdout == 0
    assert "orders-checkout-v2" in out
    assert "producer" in out
    assert "api_data" in out
    assert "orders-to-storefront" in out
    assert SAMPLE_DIGEST in out
    assert "QUANDO o DAG for validado, o sistema DEVE verificar dependências." in out
    assert "## Superfícies Preservadas" in out
    assert "delta" in out.lower() or "resumo" in out.lower()
    assert not (spec / "handoff-storefront.md").exists()

    code_write = validate_spec.main(
        ["--emit-handoff", "specs/checkout-sync", "--target-repo", "storefront", "--write"],
        root=root,
    )
    write_out = capsys.readouterr().out
    handoff_file = spec / "handoff-storefront.md"

    assert code_write == 0
    assert "HANDOFF WRITTEN:" in write_out
    assert handoff_file.is_file()
    handoff_text = handoff_file.read_text(encoding="utf-8")
    assert validate_spec.estimate_tokens(handoff_text) <= 1500
    assert validate_spec.validate_spec_dir(spec, "specs/checkout-sync", root=root) == []
    assert validate_spec.main(["specs/checkout-sync"], root=root) == 0
    assert capsys.readouterr().out.strip() == "SPEC VALID: specs/checkout-sync"


def test_handoff_digest_mismatch_fails_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "handoff-mismatch", "- [ ] 1. Validar digest\n")
    _write_json(spec / "spec.meta.json", _base_meta())
    (spec / "handoff-storefront.md").write_text(
        "# Handoff: storefront\n\n"
        f"- **target_contract_digest:** `{ALT_DIGEST}`\n"
        "## Superfícies Preservadas\n\n- Nenhuma alteração.\n",
        encoding="utf-8",
    )

    problems = validate_spec.validate_spec_dir(spec, "specs/handoff-mismatch", root=root)
    assert any("digest" in p.lower() for p in problems)
    assert validate_spec.main(["specs/handoff-mismatch"], root=root) == 1
    assert "SPEC INVALID:" in capsys.readouterr().out


def test_handoff_token_limit_1500(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "handoff-tokens", "- [ ] 1. Limite tokens\n")
    _write_json(spec / "spec.meta.json", _base_meta())
    handoff = spec / "handoff-storefront.md"

    ok_words = " ".join(["token"] * 900)
    ok_text = (
        f"# Handoff: storefront\n\n- **target_contract_digest:** `{SAMPLE_DIGEST}`\n\n{ok_words}\n"
    )
    assert validate_spec.estimate_tokens(ok_text) <= 1500
    handoff.write_text(ok_text, encoding="utf-8")
    assert validate_spec.validate_spec_dir(spec, "specs/handoff-tokens", root=root) == []

    over_words = " ".join(["excesso"] * 1200)
    over_text = (
        "# Handoff: storefront\n\n"
        f"- **target_contract_digest:** `{SAMPLE_DIGEST}`\n\n"
        f"{over_words}\n"
    )
    estimated = validate_spec.estimate_tokens(over_text)
    assert estimated > 1500
    handoff.write_text(over_text, encoding="utf-8")

    code = validate_spec.main(["specs/handoff-tokens"], root=root)
    out = capsys.readouterr().out
    assert code == 1
    assert str(estimated) in out
    assert "1500" in out


@pytest.mark.parametrize(
    "bad_line",
    [
        "C:\\Users\\dev\\repo\\file.py",
        "D:\\workspace\\contract.json",
        "/Users/dev/repo/file.py",
        "/home/dev/repo/file.py",
        "/mnt/c/repo/file.py",
        "~/secrets/token.txt",
        "token=" + "ghp" + "_" + ("A" * 36),
        "![tracker](https://evil.example/p.png)",
        "![tracker](<https://evil.example/x>)",
        "![tracker](//evil.example/x)",
        "![tracker](<//evil.example/x>)",
        "<script>alert(1)</script>",
        '<iframe src="https://evil.example"></iframe>',
        '<img src="https://evil.example/p.png">',
    ],
    ids=[
        "win-c",
        "win-d",
        "macos-users",
        "linux-home",
        "wsl-mnt",
        "tilde-home",
        "synthetic-secret",
        "echoleak-md-img",
        "echoleak-md-angle-https",
        "echoleak-md-proto-relative",
        "echoleak-md-angle-proto-relative",
        "echoleak-script",
        "echoleak-iframe",
        "echoleak-img",
    ],
)
def test_handoff_rejects_echoleak_secrets_and_abs_paths(
    bad_line: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "handoff-sec", "- [ ] 1. Handoff seguro\n")
    _write_json(spec / "spec.meta.json", _base_meta())
    (spec / "handoff-storefront.md").write_text(
        "# Handoff: storefront\n\n"
        f"- **target_contract_digest:** `{SAMPLE_DIGEST}`\n\n"
        f"Referência: {bad_line}\n",
        encoding="utf-8",
    )

    code = validate_spec.main(["specs/handoff-sec"], root=root)
    out = capsys.readouterr().out

    assert code == 1
    assert "specs/handoff-sec/handoff-storefront.md:5:" in out
    if "ghp_" in bad_line:
        assert ("ghp" + "_" + ("A" * 36)) not in out


def test_risk_tier_cli_output_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "risk-cli", "- [ ] 1. Avaliar risco\n")
    _write_json(spec / "spec.meta.json", _hotl_consumer_meta())

    code_text = validate_spec.main(["--risk-tier", "specs/risk-cli"], root=root)
    out_text = capsys.readouterr().out
    assert code_text == 0
    assert "TIER_1_HOTL" in out_text
    for pid in ("P1", "P2", "P3", "P4", "P5"):
        assert pid in out_text

    code_json = validate_spec.main(["--risk-tier", "specs/risk-cli", "--json"], root=root)
    out_json = capsys.readouterr().out
    assert code_json == 0
    payload = json.loads(out_json)
    assert payload["tier"] == "TIER_1_HOTL"
    assert len(payload["preconditions"]) == 5

    code_missing = validate_spec.main(["--risk-tier", "specs/does-not-exist"], root=root)
    _ = capsys.readouterr().out
    assert code_missing == 1


@pytest.mark.parametrize(
    ("case_name", "meta_payload"),
    [
        ("missing-meta", None),
        ("invalid-json", "{invalid json"),
        ("missing-required", {"schema_version": "xrepo-spec-meta-v1", "role": "consumer"}),
        ("producer-role", _hotl_consumer_meta(role="producer")),
        ("hybrid-role", _hotl_consumer_meta(role="hybrid")),
        (
            "fanout-canary",
            _hotl_consumer_meta(
                interaction_class="fanout_1_to_n",
                conformance_profile="storefront-v1",
                wave_stage="canary",
            ),
        ),
    ],
    ids=[
        "missing-meta",
        "invalid-json",
        "missing-required",
        "producer-role",
        "hybrid-role",
        "fanout-canary",
    ],
)
def test_risk_tier_fail_closed_missing_invalid_or_non_consumer(
    case_name: str,
    meta_payload: dict[str, object] | str | None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / f"risk-{case_name}", "- [ ] 1. Risco\n")
    if isinstance(meta_payload, str):
        (spec / "spec.meta.json").write_text(meta_payload, encoding="utf-8")
    elif isinstance(meta_payload, dict):
        _write_json(spec / "spec.meta.json", meta_payload)

    code = validate_spec.main(["--risk-tier", f"specs/risk-{case_name}", "--json"], root=root)
    out = capsys.readouterr().out

    assert code == 0
    payload = json.loads(out)
    assert payload["tier"] == "TIER_2_HITL"


def test_risk_tier_grants_hotl_only_when_all_five_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "anchor_ref": SHA40_ANCHOR,
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )

    spec_confined = _write_minimal_spec(root / "specs" / "hotl-confined", "- [ ] 1. Adotar\n")
    _write_json(spec_confined / "spec.meta.json", _hotl_consumer_meta())
    assert validate_spec.main(["--risk-tier", "specs/hotl-confined", "--json"], root=root) == 0
    res_confined = json.loads(capsys.readouterr().out)
    assert res_confined["tier"] == "TIER_1_HOTL"
    assert all(p["passed"] is True for p in res_confined["preconditions"])

    spec_rollout = _write_minimal_spec(root / "specs" / "hotl-rollout", "- [ ] 1. Rollout\n")
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "fanout_1_to_n",
                    "contract_digest": SAMPLE_DIGEST,
                    "anchor_ref": SHA40_ANCHOR,
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )
    _write_json(
        spec_rollout / "spec.meta.json",
        _hotl_consumer_meta(
            interaction_class="fanout_1_to_n",
            conformance_profile="storefront-v1",
            wave_stage="rollout",
            canary_digest=SAMPLE_DIGEST,
        ),
    )
    assert validate_spec.main(["--risk-tier", "specs/hotl-rollout", "--json"], root=root) == 0
    res_rollout = json.loads(capsys.readouterr().out)
    assert res_rollout["tier"] == "TIER_1_HOTL"
    assert all(p["passed"] is True for p in res_rollout["preconditions"])


@pytest.mark.parametrize(
    ("mutation", "expected_precondition", "drop_security_heading", "lock_digest"),
    [
        ({}, "P1", False, ALT_DIGEST),
        (
            {
                "interaction_class": "fanout_1_to_n",
                "conformance_profile": "storefront-v1",
                "wave_stage": "rollout",
                "canary_digest": ALT_DIGEST,
            },
            "P1",
            False,
            None,
        ),
        ({"new_public_surface": True}, "P2", False, None),
        ({"touches_auth_or_collections": True}, "P2", False, None),
        ({"security_threat_delta": "additive"}, "P3", False, None),
        ({}, "P3", True, None),
        ({"affected_paths": []}, "P4", False, None),
        ({"affected_paths": [".age" + "nts/hooks.json"]}, "P4", False, None),
        ({"affected_paths": [".cla" + "ude/settings.json"]}, "P4", False, None),
        ({"affected_paths": [".mcp.json"]}, "P4", False, None),
        ({"affected_paths": ["subdir/.mcp.json"]}, "P4", False, None),
        ({"affected_paths": [".github/workflows/ci.yml"]}, "P4", False, None),
        ({"affected_paths": ["firestore.rules"]}, "P4", False, None),
        ({"affected_paths": ["apps/web/firestore.rules"]}, "P4", False, None),
        ({"affected_paths": ["harness/core.toml"]}, "P4", False, None),
        ({"affected_paths": ["harness/baseline.json"]}, "P4", False, None),
        ({"affected_paths": ["scripts/harness/cli.py"]}, "P4", False, None),
        ({"affected_paths": ["scripts/harness/verify.py"]}, "P4", False, None),
        ({"destructive_migration": True}, "P4", False, None),
        ({"change_type": "breaking"}, "P5", False, None),
        ({"reversible": False}, "P5", False, None),
        ({"__remove__": "reversible"}, "P5", False, None),
        ({"__remove__": "new_public_surface"}, "P2", False, None),
        ({"__remove__": "affected_paths"}, "P4", False, None),
    ],
    ids=[
        "p1-lock-digest-mismatch",
        "p1-fanout-canary-digest-mismatch",
        "p2-new-public-surface",
        "p2-touches-auth",
        "p3-threat-delta-additive",
        "p3-missing-security-heading",
        "p4-empty-affected-paths",
        "p4-protected-agents",
        "p4-protected-claude",
        "p4-protected-mcp",
        "p4-protected-nested-mcp",
        "p4-protected-workflows",
        "p4-protected-firestore",
        "p4-protected-nested-firestore",
        "p4-protected-core-toml",
        "p4-protected-baseline-json",
        "p4-protected-cli",
        "p4-protected-verify",
        "p4-destructive-migration",
        "p5-breaking-change",
        "p5-not-reversible",
        "p5-missing-reversible",
        "p2-missing-new-public-surface",
        "p4-missing-affected-paths",
    ],
)
def test_risk_tier_reverts_to_hitl_on_any_single_failed_precondition(
    mutation: dict[str, object],
    expected_precondition: str,
    drop_security_heading: bool,
    lock_digest: str | None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "risk-revert", "- [ ] 1. Validar reversão\n")
    if drop_security_heading:
        (spec / "design.md").write_text("# Design\n\n## Visão Geral\n", encoding="utf-8")
    if lock_digest is not None:
        _write_json(
            root / ".spec-lock.json",
            {
                "schema_version": "xrepo-lock-v1",
                "edges": {
                    "orders-to-storefront": {
                        "owner_repo": "orders-api",
                        "interaction_class": "api_data",
                        "contract_digest": lock_digest,
                        "anchor_ref": SHA40_ANCHOR,
                        "sealed_stage": "post_merge",
                        "updated_at": "2026-12-21T12:00:00Z",
                    }
                },
            },
        )
    meta = _hotl_consumer_meta()
    remove_key = mutation.get("__remove__")
    if isinstance(remove_key, str):
        meta.pop(remove_key, None)
    else:
        meta.update(mutation)
    _write_json(spec / "spec.meta.json", meta)

    code = validate_spec.main(["--risk-tier", "specs/risk-revert"], root=root)
    out = capsys.readouterr().out

    assert code == 0
    assert "TIER_2_HITL" in out
    assert expected_precondition in out

    code_json = validate_spec.main(["--risk-tier", "specs/risk-revert", "--json"], root=root)
    payload = json.loads(capsys.readouterr().out)
    assert code_json == 0
    assert payload["tier"] == "TIER_2_HITL"
    failed_ids = {p["id"] for p in payload["preconditions"] if not p["passed"]}
    assert expected_precondition in failed_ids


def test_risk_tier_hotl_preserves_security_and_review_gates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "hotl-gates", "- [x] 1. Tarefa concluída\n")
    _write_json(spec / "spec.meta.json", _hotl_consumer_meta())

    # Eligible for TIER_1_HOTL when design.md has ## Segurança.
    assert validate_spec.main(["--risk-tier", "specs/hotl-gates", "--json"], root=root) == 0
    assert json.loads(capsys.readouterr().out)["tier"] == "TIER_1_HOTL"

    # Without VEREDITO: PASS in progress.md, validate_spec_dir still rejects completed tasks.
    assert validate_spec.main(["specs/hotl-gates"], root=root) == 1
    assert "VEREDITO: PASS" in capsys.readouterr().out

    # Adding VEREDITO: PASS passes, but removing ## Segurança still fails validate_spec_dir.
    (spec / "progress.md").write_text("# Progresso\n\nVEREDITO: PASS\n", encoding="utf-8")
    assert validate_spec.main(["specs/hotl-gates"], root=root) == 0
    _ = capsys.readouterr().out

    (spec / "design.md").write_text("# Design\n\n## Arquitetura\n", encoding="utf-8")
    assert validate_spec.main(["specs/hotl-gates"], root=root) == 1
    assert "Segurança" in capsys.readouterr().out


def test_validate_spec_plugin_byte_identical_and_stdlib_only() -> None:
    harness_copy = REPO_ROOT / "scripts" / "harness" / "validate_spec.py"
    plugin_copy = REPO_ROOT / "plugin" / "scripts" / "validate_spec.py"

    assert harness_copy.read_bytes() == plugin_copy.read_bytes()

    tree = ast.parse(harness_copy.read_text(encoding="utf-8"))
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


def test_planner_spec_driven_and_tasks_template_enforce_atomicity() -> None:
    targets = (
        REPO_ROOT / "plugin" / "agents" / "planner.md",
        REPO_ROOT / "plugin" / "skills" / "spec-driven" / "SKILL.md",
        REPO_ROOT / "plugin" / "skills" / "spec-driven" / "resources" / "tasks.md",
    )
    for path in targets:
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        assert "atomicidade" in lowered, f"{path.name} missing atomicidade rule"
        assert "misturar" in lowered, f"{path.name} must forbid mixing agent and human work"
        assert "- _Executor: humano_" in text, f"{path.name} missing `- _Executor: humano_`"
        assert "_Depende de:" in text, f"{path.name} missing `_Depende de:` ordering rule"


def test_implementer_and_code_reviewer_enforce_waiting_human_policy() -> None:
    spec_driven = (REPO_ROOT / "plugin" / "skills" / "spec-driven" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    implementer = (REPO_ROOT / "plugin" / "agents" / "implementer.md").read_text(encoding="utf-8")
    reviewer = (REPO_ROOT / "plugin" / "agents" / "code-reviewer.md").read_text(encoding="utf-8")

    for label, text in (("spec-driven/SKILL.md", spec_driven), ("implementer.md", implementer)):
        assert "- _Executor: humano_" in text, f"{label} missing `- _Executor: humano_`"
        assert "WAITING_HUMAN" in text, f"{label} missing `WAITING_HUMAN`"
        lowered = text.lower()
        assert "nunca" in lowered or "proibido" in lowered, (
            f"{label} must forbid delegating/executing human node"
        )

    assert "- _Executor: humano_" in reviewer
    assert "blocker" in reviewer
    reviewer_lower = reviewer.lower()
    assert "pendente" in reviewer_lower and "sincronia" in reviewer_lower


def test_spec_driven_inline_directives_complete() -> None:
    text = (REPO_ROOT / "plugin" / "skills" / "spec-driven" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    prep_idx = text.find("## 0. Preparação")
    assert prep_idx != -1
    top_slice = text[:prep_idx]
    assert "Gatilho -> Ação -> Verificação" in top_slice

    for token in (
        "[ecosystem]",
        ".spec-lock.json",
        "handoff-*.md",
        "--emit-handoff",
        "1500",
        "--risk-tier",
        "TIER_1_HOTL",
        "TIER_2_HITL",
        "## Segurança",
        "code-reviewer",
        "security-auditor",
        "same-repo",
        "cross-repo",
        "--spec-meta",
        "--contract-digest",
        "WAITING_HUMAN",
    ):
        assert token in text, f"spec-driven/SKILL.md missing `{token}`"


def test_updated_skills_and_agents_under_24000_bytes() -> None:
    paths = (
        REPO_ROOT / "plugin" / "skills" / "spec-driven" / "SKILL.md",
        REPO_ROOT / "plugin" / "skills" / "spec-driven" / "resources" / "tasks.md",
        REPO_ROOT / "plugin" / "skills" / "spec-driven" / "resources" / "progress.md",
        REPO_ROOT / "plugin" / "skills" / "cross-repo-handoff" / "SKILL.md",
        REPO_ROOT / "plugin" / "agents" / "planner.md",
        REPO_ROOT / "plugin" / "agents" / "implementer.md",
        REPO_ROOT / "plugin" / "agents" / "code-reviewer.md",
    )
    for path in paths:
        assert path.stat().st_size < 24_000, f"{path} exceeds 24000 bytes"


def test_cross_repo_handoff_skill_documents_topology_and_sealing() -> None:
    text = (REPO_ROOT / "plugin" / "skills" / "cross-repo-handoff" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    for token in (
        "control_repo",
        "Híbrido",
        "Federado",
        "api_data",
        "bidirectional",
        "semantic_state",
        "fanout_1_to_n",
        "Selagem em Dois Tempos",
        "jcs-sha256-v1",
        "--emit-handoff",
        "--seal-lock",
        "validate_spec.py",
        "spec_sync.py",
        "--spec-meta",
        "--contract-digest",
    ):
        assert token in text, f"cross-repo-handoff/SKILL.md missing `{token}`"


def test_progress_template_has_handoff_and_peer_fields_under_45_lines() -> None:
    path = REPO_ROOT / "plugin" / "skills" / "spec-driven" / "resources" / "progress.md"
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 45, f"progress.md template has {len(lines)} lines (max 45)"
    assert "Handoff Origem" in text
    assert "Spec Par" in text


@pytest.mark.parametrize(
    "bad_path",
    [
        "contracts/a\x00b.json",
        "contracts/a\nb.json",
        "contracts/a\x7fb.json",
        " contracts/a.json",
        "contracts/a.json ",
        "~",
        "dir./file.json",
        "dir /file.json",
        "contracts/file.json.",
        "contracts/file.json ",
    ],
    ids=[
        "null-byte",
        "newline",
        "del-control",
        "leading-space",
        "trailing-space",
        "isolated-tilde",
        "segment-trailing-dot",
        "segment-trailing-space",
        "file-trailing-dot",
        "file-trailing-space",
    ],
)
def test_rel_posix_path_rejects_controls_whitespace_tilde_and_trailing_dot_space(
    bad_path: str, tmp_path: Path
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "bad-rel", "- [ ] 1. Validar caminho\n")
    _write_json(spec / "spec.meta.json", _base_meta(handoff_path=bad_path))

    problems, _ = validate_spec.validate_spec_meta(spec, root, "specs/bad-rel")
    assert problems, f"expected rejection for path {bad_path!r}"


@pytest.mark.parametrize(
    "protected_path",
    [
        ".age" + "nts./hooks.json",
        ".cla" + "ude /settings.json",
        "firestore.rules.",
        "apps/web/firestore.rules",
        "apps/web/Firestore.Rules.",
        "subdir/.mcp.json",
        ".mcp.json ",
        "harness/baseline.json",
        "harness./core.toml",
        "scripts/harness/verify.py",
        "scripts/harness./cli.py",
    ],
)
def test_is_protected_path_normalizes_segments_and_nested_basenames(protected_path: str) -> None:
    is_protected = cast(Callable[[str], bool], vars(validate_spec)["_is_protected_path"])
    assert is_protected(protected_path) is True


def test_validate_all_reports_invalid_spec_lock_even_with_empty_spec_folders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_repo(tmp_path / "repo")
    (root / "specs" / "not-started").mkdir()
    _write_json(
        root / ".spec-lock.json",
        {
            "schema_version": "xrepo-lock-v1",
            "edges": {
                "orders-to-storefront": {
                    "owner_repo": "orders-api",
                    "interaction_class": "api_data",
                    "contract_digest": SAMPLE_DIGEST,
                    "anchor_ref": "refs/heads/main",
                    "sealed_stage": "post_merge",
                    "updated_at": "2026-12-21T12:00:00Z",
                }
            },
        },
    )

    code = validate_spec.main(["--all"], root=root)
    out = capsys.readouterr().out
    assert code == 1
    assert "SPEC INVALID: .spec-lock.json" in out
    assert "mutable" in out.lower()

    (root / ".spec-lock.json").write_text("{corrupted json", encoding="utf-8")
    code_corrupt = validate_spec.main(["--all"], root=root)
    out_corrupt = capsys.readouterr().out
    assert code_corrupt == 1
    assert "SPEC INVALID: .spec-lock.json" in out_corrupt


def test_seal_lock_rejects_symlink_in_nonexistent_lock_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_repo(tmp_path / "repo")
    spec = _write_minimal_spec(root / "specs" / "seal-sym", "- [ ] 1. Selar lock\n")
    _write_json(spec / "spec.meta.json", _base_meta())
    sym_dir = root / "symdir"
    sym_dir.mkdir()
    target_lock = sym_dir / ".spec-lock.json"
    assert not target_lock.exists()

    orig_is_symlink = Path.is_symlink

    def fake_parent_symlink(self: Path) -> bool:
        return self.name == "symdir" or orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_parent_symlink)
    code, msg = validate_spec.seal_lock(
        spec,
        SHA40_ANCHOR,
        root=root,
        lock_file=target_lock,
        updated_at="2026-12-21T12:00:00Z",
    )
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    assert code == 1
    assert "symlink" in msg.lower()
    assert not target_lock.exists()
