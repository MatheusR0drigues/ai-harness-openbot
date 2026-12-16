"""Testes de contrato e integridade para a skill universal product-video-tutorial."""

from __future__ import annotations

import re

import check_structure
import config

REPO_ROOT = config.REPO_ROOT
SKILL_DIR = REPO_ROOT / "plugin" / "skills" / "product-video-tutorial"
SKILL_MD = SKILL_DIR / "SKILL.md"
ARCH_MD = SKILL_DIR / "references" / "architecture-and-adapters.md"
MOTION_MD = SKILL_DIR / "references" / "motion-audio-and-qa.md"


def test_product_video_skill_files_layout_and_frontmatter() -> None:
    assert SKILL_MD.is_file(), "missing SKILL.md"
    assert ARCH_MD.is_file(), "missing references/architecture-and-adapters.md"
    assert MOTION_MD.is_file(), "missing references/motion-audio-and-qa.md"
    assert list(SKILL_DIR.rglob("*.py")) == []

    errors = check_structure.check_skill_folder(SKILL_DIR, REPO_ROOT)
    assert errors == []

    skill_text = SKILL_MD.read_text(encoding="utf-8")
    assert len(skill_text.splitlines()) <= 120
    assert "./references/architecture-and-adapters.md" in skill_text
    assert "./references/motion-audio-and-qa.md" in skill_text


def test_product_video_skill_is_brand_agnostic_and_clean() -> None:
    forbidden = ("sakura", "vitrine", "orcamentos", "{{", "AIza", "sk-")
    for path in (SKILL_MD, ARCH_MD, MOTION_MD):
        content = path.read_text(encoding="utf-8")
        lowered = content.lower()
        for token in forbidden:
            assert token.lower() not in lowered, f"{path.name} leaked `{token}`"


def test_product_video_skill_catalog_entry_and_composition() -> None:
    cat = config.load_catalog(REPO_ROOT)
    assert "product-video-tutorial" in cat.skills
    entry = cat.skills["product-video-tutorial"]
    assert entry.regime == "standalone"
    assert entry.min_profile == 2
    assert entry.detect_hints == (".video-harness/",)
    assert entry.external_requirements == (
        "ffmpeg",
        "playwright>=1.66",
        "edge-tts>=7.4",
        "gcp-vertex-ai-adc (--mode studio)",
    )
    for target in (
        "changelog-patch-notes",
        "dtcg-design-tokens",
        "verify-app",
        "playwright-edge-synthetic",
        "streamlit-production",
        "powerbi-pbip-tmdl",
    ):
        assert target in entry.composes_with
    assert "product-video-tutorial" in cat.skills["changelog-patch-notes"].composes_with


def test_product_video_skill_documents_two_layers_and_core_invariants() -> None:
    skill_text = SKILL_MD.read_text(encoding="utf-8")
    arch_text = ARCH_MD.read_text(encoding="utf-8")
    motion_text = MOTION_MD.read_text(encoding="utf-8")

    for token in (
        "--mode draft",
        "--mode studio",
        "edge-tts",
        "WordBoundary",
        "validate -> probe -> audio-dag -> capture -> post -> qa",
        ".video-harness/",
    ):
        assert token in skill_text, f"SKILL.md missing `{token}`"

    for token in (
        ".video-harness/",
        "2025.10",
        "React / Web SPA",
        "Streamlit",
        "Power BI",
        "**/api/v1/**",
        "stStatusWidget",
        "visualRendered",
        "with_quota_project",
        "gemini-3.8-flash-tts",
        "gemini-transcribe-1",
        "gemini-3.5-transcribe",
        "lyria-3-pro-preview",
        "interactions.create",
        "voices.create",
        "PrebuiltVoiceConfig",
        "FAILED_PRECONDITION",
        "Semaphore(4)",
        "Semaphore(5)",
        "page.screencast",
        "waitBoxStable",
        "10_000_000.0",
        "12 Anti-Padrões",
    ):
        assert token in arch_text, f"architecture-and-adapters.md missing `{token}`"

    antipattern_rows = re.findall(r"^\|\s*(\d+)\.", arch_text, flags=re.MULTILINE)
    assert len(antipattern_rows) == 12

    for token in (
        "SequenceMatcher",
        "Arrival-Anchored",
        "t_depart",
        "drift_ms",
        "silentSpillSec",
        "nativeInputValueSetter",
        "showModal",
        "showPopover",
        "180 px",
        "opacity 150ms ease-out",
        "spotlight_multi_rect",
        "1280x648",
        "1280x72",
        "1920x972",
        "1920x108",
        "PlayResX: 1920",
        "level=disabled",
        "ebur128=peak=true",
        "-14,0",
        "-1,0 dBTP",
        "scdet",
        "450 ms",
    ):
        assert token in motion_text, f"motion-audio-and-qa.md missing `{token}`"
