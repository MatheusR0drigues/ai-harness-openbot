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
CHANGELOG_SKILL_MD = REPO_ROOT / "plugin" / "skills" / "changelog-patch-notes" / "SKILL.md"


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
    forbidden = (
        "sakura",
        "vitrine",
        "orcamentos",
        "{{",
        "AIza",
        "sk-",
        "antigravity",
        ".gemini",
        "flash_lite",
        "helium",
        "neon",
        "orchestrator",
        "hydrogen",
    )
    for path in (SKILL_MD, ARCH_MD, MOTION_MD, CHANGELOG_SKILL_MD):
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


def test_product_video_skill_documents_motion_graphics_m3e_and_native_svg() -> None:
    skill_text = SKILL_MD.read_text(encoding="utf-8")
    arch_text = ARCH_MD.read_text(encoding="utf-8")
    motion_text = MOTION_MD.read_text(encoding="utf-8")

    for label, text in (("SKILL.md", skill_text), ("architecture-and-adapters.md", arch_text)):
        assert "HTML/CSS/SVG" in text, f"{label} missing `HTML/CSS/SVG`"
        assert "intro_slate" in text, f"{label} missing `intro_slate`"
        assert "outro_slate" in text, f"{label} missing `outro_slate`"
        assert "fallback" in text.lower(), f"{label} missing PNG fallback guidance"
        assert "PNG" in text, f"{label} missing `PNG`"
        assert "1920x972" in text, f"{label} missing `1920x972`"
        assert "1280x648" in text, f"{label} missing `1280x648`"

    assert "2025.10" in arch_text and "4,5:1" in arch_text
    assert "2025.10" in motion_text and "4,5:1" in motion_text

    for token in (
        "Spatial Springs",
        "Standard",
        "0,9",
        "0,15%",
        "Expressive",
        "0,6–0,8",
        "1,52%–9,48%",
        "Effects Springs",
        "1,0",
        "shimmer",
        "transform-origin",
        "cubic-bezier",
        "28–60 ms",
        "41–76 ms",
        "2025.10",
        "4,5:1",
        "HTML/CSS/SVG",
        "stagger",
        "4–6",
        "60–100 ms",
        "Bento",
        "4–12",
        "1` conceito",
        "Simplified UI",
        "SUI",
        "gatilho -> feedback -> resultado",
        "eixos",
        "marcas de dados",
        "rótulos diretos",
        "<= 6",
        "título interpretativo",
        "stroke-dashoffset",
        "clip-path",
        "badges",
        "callouts",
        "contadores numéricos",
        "antes/depois",
        "at_word",
        "<= 3–4",
        "geometricPrecision",
        "non-scaling-stroke",
        ">= 2 px",
        "device_scale_factor=2",
    ):
        assert token in motion_text, f"motion-audio-and-qa.md missing `{token}`"

    assert re.search(r"proib\w*.*`?linear`?|nunca.*`?linear`?", motion_text, flags=re.IGNORECASE), (
        "motion-audio-and-qa.md must forbid `linear` curves for UI motion"
    )


def test_product_video_skill_documents_optional_cfr_modules_and_multicut() -> None:
    skill_text = SKILL_MD.read_text(encoding="utf-8")
    arch_text = ARCH_MD.read_text(encoding="utf-8")
    motion_text = MOTION_MD.read_text(encoding="utf-8")

    for token in (
        "Remotion",
        "Code Hike v1",
        "@shikijs/magic-move",
        "HyperFrames",
        "Revideo",
        "Mermaid",
        "Markdy",
        "Dashmotion",
        "Excalidraw CLI",
        "Manim CE",
        "3` pessoas",
        ">= 4` pessoas",
        "Motion Canvas",
        "VFR",
        "CFR",
        "-an",
        "-c:v copy",
        "OpenTimelineIO",
        ".otio",
    ):
        assert token in arch_text, f"architecture-and-adapters.md missing `{token}`"

    assert re.search(r"proib\w*.*VFR|proib\w*sobrepor.*VFR", arch_text, flags=re.IGNORECASE), (
        "architecture-and-adapters.md must forbid overlaying programmatic scenes on VFR"
    )

    for token in ("Kit Multi-Cut", "Teste Mudo", "CFR", ".otio"):
        assert token in skill_text, f"SKILL.md missing `{token}`"

    for token in (
        "clareza vence ornamento",
        "carimbo de produto, não espetáculo",
        ">= 1 s",
        "pattern interrupt",
        "2–4 s",
        "J-cuts",
        "L-cuts",
        "16 bpc",
        "Kit Multi-Cut",
        "45–60 s",
        "25–30 s",
        "9:16",
        "15 s",
        "400 px",
        "870x1360",
        "center-crop",
        "6–10 s",
        "480p",
        "< 5 MB",
        "Teste Mudo",
    ):
        assert token in motion_text, f"motion-audio-and-qa.md missing `{token}`"


def test_changelog_patch_notes_composes_with_native_motion_graphics() -> None:
    text = CHANGELOG_SKILL_MD.read_text(encoding="utf-8")
    match = re.search(r"^## 3\..*$", text, flags=re.MULTILINE | re.DOTALL)
    assert match is not None, "changelog-patch-notes/SKILL.md missing section `## 3`"
    section_3 = match.group(0)

    for token in (
        "product-video-tutorial",
        "Modo B",
        "25–45 s",
        "HTML/CSS/SVG",
        "stagger",
        "4–6",
        "60–100 ms",
        "Bento Grid",
        "Simplified UI",
        "SUI",
        "`3` entregas",
        "user_facing",
        "held_back",
    ):
        assert token in section_3, f"changelog-patch-notes section ## 3 missing `{token}`"
