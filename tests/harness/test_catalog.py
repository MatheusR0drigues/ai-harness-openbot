"""Tests for deterministic catalog discovery and recommendation (scripts/harness/catalog.py)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import catalog
import config
import pytest

REPO_ROOT = config.REPO_ROOT

FULL_CATALOG_TOML = """
[profiles.1]
name = "essential"
description = "Scripts, CLIs and small libraries."
skills = []

[profiles.2]
name = "standard"
description = "Microservices, APIs, BFFs and web apps."
skills = ["repo-map", "pr-impact-analysis"]

[profiles.3]
name = "platform"
description = "Lakehouses, modular monoliths and multi-domain platforms."
skills = ["repo-map", "pr-impact-analysis", "create-specialist"]

[packs.python]
category = "stack"

[packs.node]
category = "stack"

[packs.web-ui]
category = "stack"

[packs.web-bff]
category = "stack"

[packs.terraform]
category = "stack"

[packs.azure-cloud]
category = "stack"

[packs.research-guard]
category = "security"

[packs.data-engineering]
category = "domain"

[packs.data-contracts]
category = "domain"

[packs.bi-pbip]
category = "domain"

[packs.ai-engineering]
category = "domain"

[packs.chatbot-agents]
category = "domain"

[packs.github]
category = "ci"

[skills.spec-fast-track]
regime = "core"
min_profile = 1

[skills.spec-driven]
regime = "core"
min_profile = 1

[skills.review]
regime = "core"
min_profile = 1

[skills.fix-bug]
regime = "core"
min_profile = 1

[skills.write-tests]
regime = "core"
min_profile = 1

[skills.git-worktree-flow]
regime = "core"
min_profile = 1

[skills.repo-map]
regime = "profile"
min_profile = 2

[skills.pr-impact-analysis]
regime = "profile"
min_profile = 2

[skills.create-specialist]
regime = "profile"
min_profile = 3

[skills.dtcg-design-tokens]
regime = "constellation"
min_profile = 2
group = "web-ui"

[skills.modular-monolith-bff]
regime = "constellation"
min_profile = 2
group = "web-bff"

[skills.auth-bff-oauth]
regime = "constellation"
min_profile = 2
group = "web-bff"

[skills.terraform-iac]
regime = "constellation"
min_profile = 2
group = "terraform"

[skills.entra-fabric-oidc]
regime = "constellation"
min_profile = 2
group = "azure-cloud"

[skills.medallion-lakeflow]
regime = "constellation"
min_profile = 2
group = "data-engineering"

[skills.data-contracts-odcs]
regime = "constellation"
min_profile = 2
group = "data-contracts"

[skills.powerbi-pbip-tmdl]
regime = "constellation"
min_profile = 2
group = "bi-pbip"

[skills.pipeline-ci-cd]
regime = "constellation"
min_profile = 2
group = "github"

[skills.verify-app]
regime = "standalone"
min_profile = 1
detect_hints = ["playwright.config.ts", "playwright.config.js"]

[skills.streamlit-production]
regime = "standalone"
min_profile = 1
detect_hints = ["streamlit"]

[skills.dataops-ci-cd]
regime = "standalone"
min_profile = 2
detect_hints = ["databricks.yml", "delta-spark"]

[skills.pr-via-rest-api]
regime = "standalone"
min_profile = 1

[skills.harness-setup]
regime = "meta"
min_profile = 1
detect_hints = ["harness.toml", "AGENTS.md"]
"""


def make_full_source(tmp_path: Path) -> Path:
    source = tmp_path / "full-source"
    (source / "harness").mkdir(parents=True)
    (source / "harness" / "catalog.toml").write_text(FULL_CATALOG_TOML, encoding="utf-8")
    return source


def make_target(tmp_path: Path, name: str = "target-repo") -> Path:
    target = tmp_path / name
    target.mkdir(parents=True)
    return target


def write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def snapshot_files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def make_web_bff_target(tmp_path: Path) -> Path:
    target = make_target(tmp_path, "web-bff-app")
    package_json = json.dumps(
        {
            "name": "web-bff-app",
            "dependencies": {
                "react": "19.0.0",
                "next": "15.0.0",
                "next-auth": "5.0.0",
            },
        }
    )
    write_files(
        target,
        {
            "package.json": package_json,
            "playwright.config.ts": "export default {};\n",
            ".github/workflows/ci.yml": "name: CI\non: [push]\n",
        },
    )
    return target


def make_lakehouse_pbip_target(tmp_path: Path) -> Path:
    target = make_target(tmp_path, "lakehouse-platform")
    write_files(
        target,
        {
            "pyproject.toml": (
                '[project]\nname = "lakehouse"\ndependencies = ["pyspark", "delta-spark"]\n'
            ),
            "contracts/orders.odcs.yaml": "version: 1.0\nkind: DataContract\n",
            "reports/sales.pbip": '{"version": "1.0"}\n',
            "docs/context/catalog.md": "# Data Catalog\n",
        },
    )
    return target


def make_terraform_azure_target(tmp_path: Path) -> Path:
    target = make_target(tmp_path, "infra-azure")
    write_files(
        target,
        {
            "main.tf": ('provider "azurerm" {\n  features {}\n}\nprovider "azuread" {}\n'),
        },
    )
    return target


def test_list_text_includes_all_profiles_packs_and_skills_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    expected = config.load_catalog(REPO_ROOT)

    code = catalog.main(["list"], source=REPO_ROOT, cwd=tmp_path)
    captured = capsys.readouterr()

    assert code == 0
    assert list(tmp_path.iterdir()) == []
    assert captured.out == catalog.render_catalog(REPO_ROOT)
    for level, profile in expected.profiles.items():
        assert str(level) in captured.out
        assert profile.name in captured.out
    for pack_name in expected.packs:
        assert pack_name in captured.out
    for slug, skill in expected.skills.items():
        assert slug in captured.out
        assert skill.regime in captured.out


def test_list_json_matches_loaded_catalog_exactly(
    capsys: pytest.CaptureFixture[str],
) -> None:
    expected = config.load_catalog(REPO_ROOT)

    code = catalog.main(["list", "--json"], source=REPO_ROOT)
    captured = capsys.readouterr()

    assert code == 0
    assert captured.out == catalog.render_catalog(REPO_ROOT, as_json=True)
    payload = cast(dict[str, Any], json.loads(captured.out))
    assert set(payload["profiles"].keys()) == {"1", "2", "3"}
    assert set(payload["packs"].keys()) == set(expected.packs.keys())
    assert set(payload["skills"].keys()) == set(expected.skills.keys())
    for slug, skill in expected.skills.items():
        assert payload["skills"][slug]["regime"] == skill.regime


def test_recommend_simple_python_repo_returns_profile_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = make_target(tmp_path, "simple-py")
    (target / ".git").mkdir()
    write_files(target, {"pyproject.toml": '[project]\nname = "tiny-cli"\nversion = "0.1.0"\n'})
    before = snapshot_files(target)

    rec = catalog.inspect_target(REPO_ROOT, target)

    assert rec.profile == 1
    assert "python" in rec.packs
    assert "--packs python" in rec.suggested_command
    assert "cli.py init" in rec.suggested_command
    assert "pr-via-rest-api" not in rec.skills
    assert rec.reasons["python"]
    assert snapshot_files(target) == before

    code = catalog.main(["recommend", "--target", str(target)], source=REPO_ROOT)
    captured = capsys.readouterr()
    assert code == 0
    assert "python" in captured.out
    assert rec.suggested_command in captured.out


def test_recommend_web_bff_github_on_repo_and_full_catalog(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = make_web_bff_target(tmp_path)

    rec_repo = catalog.inspect_target(REPO_ROOT, target)
    assert rec_repo.profile >= 2
    assert {"node", "web-ui", "github"} <= set(rec_repo.packs)
    assert "verify-app" in rec_repo.skills
    for item in (*rec_repo.packs, *rec_repo.skills):
        assert rec_repo.reasons.get(item)

    full_source = make_full_source(tmp_path)
    rec_full = catalog.inspect_target(full_source, target)
    assert rec_full.profile >= 2
    assert {"node", "web-ui", "web-bff", "github"} <= set(rec_full.packs)
    assert "verify-app" in rec_full.skills
    for item in (*rec_full.packs, *rec_full.skills):
        assert rec_full.reasons.get(item)

    code = catalog.main(["recommend", "--target", str(target), "--json"], source=full_source)
    captured = capsys.readouterr()
    assert code == 0
    payload = cast(dict[str, Any], json.loads(captured.out))
    assert payload["profile"] == rec_full.profile
    assert set(payload["packs"]) == set(rec_full.packs)
    assert set(payload["skills"]) == set(rec_full.skills)
    assert payload["suggested_command"] == rec_full.suggested_command
    for item in (*rec_full.packs, *rec_full.skills):
        assert payload["reasons"][item]


def test_recommend_lakehouse_contracts_pbip_returns_profile_three(tmp_path: Path) -> None:
    target = make_lakehouse_pbip_target(tmp_path)

    rec_repo = catalog.inspect_target(REPO_ROOT, target)
    assert rec_repo.profile == 3
    assert {"python", "data-engineering", "bi-pbip"} <= set(rec_repo.packs)

    full_source = make_full_source(tmp_path)
    rec_full = catalog.inspect_target(full_source, target)
    assert rec_full.profile == 3
    assert {"python", "data-engineering", "data-contracts", "bi-pbip"} <= set(rec_full.packs)
    for item in (*rec_full.packs, *rec_full.skills):
        assert rec_full.reasons.get(item)


def test_recommend_terraform_azure_detects_iac_and_cloud_packs(tmp_path: Path) -> None:
    target = make_terraform_azure_target(tmp_path)

    rec_repo = catalog.inspect_target(REPO_ROOT, target)
    assert "terraform" in rec_repo.packs
    assert rec_repo.reasons.get("terraform")

    full_source = make_full_source(tmp_path)
    rec_full = catalog.inspect_target(full_source, target)
    assert {"terraform", "azure-cloud"} <= set(rec_full.packs)
    assert rec_full.reasons.get("terraform")
    assert rec_full.reasons.get("azure-cloud")


def test_recommend_deduplicates_items_and_excludes_meta_skills(tmp_path: Path) -> None:
    target = make_target(tmp_path, "streamlit-repo")
    write_files(
        target,
        {
            "pyproject.toml": '[project]\nname = "dash"\ndependencies = ["streamlit"]\n',
            "harness.toml": '[project]\nname = "dash"\n',
            "AGENTS.md": "# Repo\n",
        },
    )

    rec = catalog.inspect_target(REPO_ROOT, target)

    assert len(rec.packs) == len(set(rec.packs))
    assert len(rec.skills) == len(set(rec.skills))
    assert "python" in rec.packs
    assert "streamlit-production" in rec.skills
    assert "harness-setup" not in rec.skills


def test_recommend_resolves_relative_target_against_cwd(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = make_target(tmp_path, "rel-app")
    write_files(target, {"package.json": '{"name": "rel-app"}\n'})

    code = catalog.main(
        ["recommend", "--target", "rel-app", "--json"], source=REPO_ROOT, cwd=tmp_path
    )
    captured = capsys.readouterr()

    assert code == 0
    payload = cast(dict[str, Any], json.loads(captured.out))
    assert "node" in payload["packs"]


def test_recommend_fails_for_missing_or_file_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "does-not-exist"
    file_target = tmp_path / "plain.txt"
    file_target.write_text("not a directory\n", encoding="utf-8")

    with pytest.raises(catalog.CatalogError):
        catalog.inspect_target(REPO_ROOT, missing)
    with pytest.raises(catalog.CatalogError):
        catalog.inspect_target(REPO_ROOT, file_target)

    assert catalog.main(["recommend", "--target", str(missing)], source=REPO_ROOT) == 1
    out_missing = capsys.readouterr()
    assert "HARNESS CATALOG FAILED" in out_missing.out + out_missing.err

    assert catalog.main(["recommend", "--target", str(file_target)], source=REPO_ROOT) == 1
    out_file = capsys.readouterr()
    assert "HARNESS CATALOG FAILED" in out_file.out + out_file.err


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["invalid-subcommand"],
        ["list", "--unknown-flag"],
        ["recommend"],
        ["recommend", "--target", ".", "--bogus"],
    ],
)
def test_main_rejects_invalid_cli_arguments(
    argv: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = catalog.main(argv, source=REPO_ROOT, cwd=tmp_path)
    captured = capsys.readouterr()

    assert code == 1
    assert "HARNESS CATALOG FAILED" in captured.out + captured.err


@pytest.mark.parametrize("manifest_name", ["pyproject.toml", "package.json"])
def test_recommend_rejects_symlinked_manifest(
    manifest_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = make_target(tmp_path, "symlink-repo")
    manifest = target / manifest_name
    manifest.write_text("name = 'demo'\n", encoding="utf-8")

    orig_is_symlink = Path.is_symlink
    orig_islink = os.path.islink

    def fake_is_symlink(self: Path) -> bool:
        return self == manifest or orig_is_symlink(self)

    def fake_islink(path: str | os.PathLike[str]) -> bool:
        return Path(path) == manifest or orig_islink(path)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr(os.path, "islink", fake_islink)

    with pytest.raises(catalog.CatalogError, match=r"(?i)symlink"):
        catalog.inspect_target(REPO_ROOT, target)

    code = catalog.main(["recommend", "--target", str(target)], source=REPO_ROOT)
    captured = capsys.readouterr()
    assert code == 1
    assert "HARNESS CATALOG FAILED" in captured.out + captured.err


def test_recommend_truncates_oversized_manifest_at_262144_bytes(tmp_path: Path) -> None:
    assert catalog.MAX_MANIFEST_BYTES == 262_144

    target = make_target(tmp_path, "huge-manifest")
    prefix = '[project]\nname = "bounded"\n'
    padding = "#" * (catalog.MAX_MANIFEST_BYTES + 128)
    tail = '\ndependencies = ["pyspark", "delta-spark"]\n'
    write_files(target, {"pyproject.toml": f"{prefix}{padding}\n{tail}"})

    rec = catalog.inspect_target(REPO_ROOT, target)

    assert rec.profile == 1
    assert "python" in rec.packs
    assert "data-engineering" not in rec.packs


def test_recommend_api_contracts_and_new_standalone_skills(tmp_path: Path) -> None:
    target = make_target(tmp_path, "contracts-pg-e2e")
    write_files(
        target,
        {
            "pyproject.toml": '[project]\nname = "api"\ndependencies = ["alembic", "pgvector"]\n',
            "package.json": (
                '{"devDependencies": '
                '{"@playwright/test": "1.49.0", "openapi-typescript": "7.4.0"}}\n'
            ),
            "playwright.config.ts": "export default {};\n",
            "contracts/item.v1.schema.json": '{"type": "object"}\n',
            "contracts/item.v1.schema.sha256": "a" * 64 + "  contracts/item.v1.schema.json\n",
        },
    )

    rec = catalog.inspect_target(REPO_ROOT, target)

    assert "api-contracts" in rec.packs
    assert "data-contracts" not in rec.packs
    assert "postgres-ci-integration" in rec.skills
    assert "playwright-edge-synthetic" in rec.skills


def test_render_catalog_includes_external_requirements_in_json_and_text(tmp_path: Path) -> None:
    catalog_path = tmp_path / "harness" / "catalog.toml"
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(
        "[skills.video-demo]\n"
        'regime = "standalone"\n'
        "min_profile = 1\n"
        'external_requirements = ["ffmpeg", "playwright>=1.66", "ffmpeg"]\n\n'
        "[skills.plain-demo]\n"
        'regime = "constellation"\n'
        "min_profile = 2\n"
        'group = "python"\n',
        encoding="utf-8",
    )

    rendered_json = catalog.render_catalog(tmp_path, as_json=True)
    payload = cast(dict[str, Any], json.loads(rendered_json))
    assert payload["skills"]["video-demo"]["external_requirements"] == [
        "ffmpeg",
        "playwright>=1.66",
    ]
    assert payload["skills"]["plain-demo"]["external_requirements"] == []

    rendered_text = catalog.render_catalog(tmp_path, as_json=False)
    lines = rendered_text.splitlines()
    video_line = next(line for line in lines if "video-demo" in line)
    plain_line = next(line for line in lines if "plain-demo" in line)
    assert "[standalone, min_profile=1, req=ffmpeg, playwright>=1.66]" in video_line
    assert "[constellation, min_profile=2, group=python]" in plain_line
    assert "req=" not in plain_line


def test_recommend_release_craft_from_changelog_keeps_profile_one(tmp_path: Path) -> None:
    target = make_target(tmp_path, "changelog-only")
    write_files(
        target,
        {
            "CHANGELOG.md": "# Changelog\n\n## [1.0.0] - 2026-12-15\n\n### Added\n\n- Initial.\n",
        },
    )

    rec = catalog.inspect_target(REPO_ROOT, target)

    assert rec.profile == 1
    assert "release-craft" in rec.packs
    assert "CHANGELOG.md" in rec.reasons["release-craft"]


def test_recommend_product_video_tutorial_from_video_harness_dir(tmp_path: Path) -> None:
    target = make_target(tmp_path, "web-video")
    write_files(
        target,
        {
            "package.json": '{"dependencies": {"react": "19.0.0"}}\n',
            ".video-harness/brand.profile.yaml": 'surface: "react-spa"\n',
        },
    )

    rec = catalog.inspect_target(REPO_ROOT, target)

    assert "product-video-tutorial" in rec.skills
    assert ".video-harness/" in rec.reasons["product-video-tutorial"]


def test_recommend_ecosystem_skills_only_when_ecosystem_contracts_exist(tmp_path: Path) -> None:
    eco_target = make_target(tmp_path, "ecosystem-repo")
    write_files(
        eco_target,
        {
            "docs/context/ecosystem-contracts.md": "# Ecosystem Contracts\n",
            ".github/workflows/ci.yml": "name: CI\non: [push]\n",
        },
    )

    eco_rec = catalog.inspect_target(REPO_ROOT, eco_target)
    assert "ecosystem-audit-triage" in eco_rec.skills
    assert "ecosystem-delivery-orchestrator" in eco_rec.skills
    assert "docs/context/ecosystem-contracts.md" in eco_rec.reasons["ecosystem-audit-triage"]
    assert (
        "docs/context/ecosystem-contracts.md" in eco_rec.reasons["ecosystem-delivery-orchestrator"]
    )

    single_target = make_target(tmp_path, "single-github-repo")
    write_files(
        single_target,
        {
            ".github/workflows/ci.yml": "name: CI\non: [push]\n",
            "pyproject.toml": '[project]\nname = "single-svc"\nversion = "0.1.0"\n',
        },
    )

    single_rec = catalog.inspect_target(REPO_ROOT, single_target)
    assert "ecosystem-audit-triage" not in single_rec.skills
    assert "ecosystem-delivery-orchestrator" not in single_rec.skills
