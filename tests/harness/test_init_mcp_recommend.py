"""Integration tests for opt-in MCP recommendations and zero-write guarantees in init.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import init
import pytest

SOURCE = init.SOURCE_ROOT

FORBIDDEN_MCP_FILENAMES = frozenset(
    {
        "mcp_config.json",
        ".mcp.json",
        ".claude.json",
        "claude_desktop_config.json",
    }
)


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def test_init_recommend_json_includes_mcps_snippets_and_trifecta(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "polyglot-repo"
    target.mkdir()
    (target / ".git").mkdir()
    (target / "pyproject.toml").write_text(
        '[project]\nname = "polyglot"\ndependencies = ["anthropic"]\n',
        encoding="utf-8",
    )
    (target / "package.json").write_text(
        json.dumps({"name": "polyglot", "dependencies": {"react": "19.0.0"}}),
        encoding="utf-8",
    )
    wf_dir = target / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text("name: CI\non: [push]\n", encoding="utf-8")

    before_target = _snapshot_tree(target)

    code_json = init.main(
        ["--recommend", "--target", str(target), "--json"],
        source=SOURCE,
        cwd=tmp_path,
    )
    out_json = capsys.readouterr().out
    assert code_json == 0
    assert _snapshot_tree(target) == before_target

    payload = cast(dict[str, Any], json.loads(out_json))
    assert {"profile", "packs", "skills", "reasons", "suggested_command"} <= set(payload)
    assert "recommended_mcps" in payload
    assert "trifecta_audit" in payload

    recs = cast(list[dict[str, Any]], payload["recommended_mcps"])
    rec_ids = [str(item["id"]) for item in recs]
    assert len(rec_ids) == len(set(rec_ids))
    assert rec_ids[0] == "spec-board-mcp"
    assert recs[0]["source"] == "core"
    assert {
        "spec-board-mcp",
        "google-developer-knowledge",
        "playwright-qa-isolated",
        "github-readonly",
    } <= set(rec_ids)

    for entry in recs:
        snippets = cast(dict[str, Any], entry["snippets"])
        assert set(snippets.keys()) >= {"antigravity", "claude_code", "claude_desktop"}

    audit = cast(dict[str, Any], payload["trifecta_audit"])
    assert set(audit.keys()) >= {
        "reads_private_data",
        "ingests_untrusted_content",
        "external_egress_or_write",
        "lethal_trifecta",
        "contributors",
    }
    assert audit["reads_private_data"] is True
    assert audit["ingests_untrusted_content"] is True
    assert audit["external_egress_or_write"] is False
    assert audit["lethal_trifecta"] is False

    contributors = cast(dict[str, list[str]], audit["contributors"])
    assert "spec-board-mcp" in contributors["reads_private_data"]
    assert "github-readonly" in contributors["reads_private_data"]
    assert "playwright-qa-isolated" in contributors["ingests_untrusted_content"]
    assert "github-readonly" in contributors["ingests_untrusted_content"]
    assert contributors["external_egress_or_write"] == []

    code_text = init.main(
        ["--recommend", "--target", str(target)],
        source=SOURCE,
        cwd=tmp_path,
    )
    out_text = capsys.readouterr().out
    assert code_text == 0
    assert _snapshot_tree(target) == before_target
    assert "Recommended MCPs" in out_text
    assert "spec-board-mcp" in out_text
    assert "google-developer-knowledge" in out_text
    assert "Trifecta" in out_text
    assert "opt-in" in out_text.lower()


def test_init_never_writes_mcp_config_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".gemini" / "config").mkdir(parents=True)
    (fake_home / ".gemini" / "config" / "mcp_config.json").write_text(
        '{"mcpServers": {}}\n', encoding="utf-8"
    )
    (fake_home / ".claude.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
    (fake_home / "AppData" / "Roaming" / "Claude").mkdir(parents=True)
    (fake_home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json").write_text(
        '{"mcpServers": {}}\n', encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    home_before = _snapshot_tree(fake_home)

    target_rec = tmp_path / "target-rec"
    target_rec.mkdir()
    (target_rec / ".git").mkdir()
    (target_rec / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")

    for rec_args in (
        ["--recommend", "--target", str(target_rec)],
        ["--recommend", "--target", str(target_rec), "--json"],
    ):
        assert init.main(rec_args, source=SOURCE, cwd=tmp_path) == 0
        capsys.readouterr()
        assert _snapshot_tree(target_rec) == {
            "pyproject.toml": (target_rec / "pyproject.toml").read_bytes()
        }

    target_proj = tmp_path / "target-proj"
    target_proj.mkdir()
    (target_proj / ".git").mkdir()
    (target_proj / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (target_proj / ".agents").mkdir()
    (target_proj / ".agents" / "mcp_config.json").write_text(
        '{"mcpServers": {"custom": {}}}\n', encoding="utf-8"
    )
    (target_proj / ".mcp.json").write_text('{"mcpServers": {"custom": {}}}\n', encoding="utf-8")
    existing_ag = (target_proj / ".agents" / "mcp_config.json").read_bytes()
    existing_cc = (target_proj / ".mcp.json").read_bytes()

    for args in (
        ["--target", str(target_proj), "--dry-run", "--packs", "python,github", "--profile", "2"],
        ["--target", str(target_proj), "--packs", "python,github", "--profile", "2"],
        [
            "--target",
            str(target_proj),
            "--packs",
            "python,github",
            "--profile",
            "2",
            "--force",
            "--sync-config",
        ],
    ):
        assert init.main(args, source=SOURCE, cwd=tmp_path) == 0
        capsys.readouterr()

    assert (target_proj / ".agents" / "mcp_config.json").read_bytes() == existing_ag
    assert (target_proj / ".mcp.json").read_bytes() == existing_cc
    assert (target_proj / ".harness" / "mcp-catalog.toml").read_bytes() == (
        SOURCE / "harness" / "mcp-catalog.toml"
    ).read_bytes()
    assert _snapshot_tree(fake_home) == home_before

    clean_target = tmp_path / "target-clean"
    clean_target.mkdir()
    (clean_target / ".git").mkdir()
    assert init.main(["--target", str(clean_target), "--packs", "python"], source=SOURCE) == 0
    capsys.readouterr()
    written_files = set(_snapshot_tree(clean_target).keys())
    assert ".harness/mcp-catalog.toml" in written_files
    assert "harness/mcp-catalog.toml" not in written_files
    assert not any(Path(rel).name in FORBIDDEN_MCP_FILENAMES for rel in written_files)
    assert _snapshot_tree(fake_home) == home_before
