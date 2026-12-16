# ADR-0048: Pack `release-craft`, Skill `product-video-tutorial` e `external_requirements`

Status: Accepted  
Date: 2026-12-15

## Contexto

Com a consolidação do catálogo modular em `harness/catalog.toml` ([ADR-0042](0042-modular-core-and-catalog-manifest.md), [ADR-0045](0045-api-contracts-pack-and-multi-repo-ecosystem.md)), surgiram três necessidades complementares para fluxos de engenharia e comunicação de produto:

1. Padronizar a anatomia de commits (Conventional Commits 1.0.0), Pull Requests auditáveis, `CHANGELOG.md` (Keep a Changelog + SemVer) e Patch Notes factuais sem acoplar dependências pesadas de mídia a repositórios que só precisam de governança de entrega.
2. Generalizar em duas camadas (Motor Universal + Adapters Multi-Superfície e perfil `.video-harness/`) o pipeline determinístico de produção de vídeos tutoriais e patch notes ("carimbo de produto, não espetáculo"), validado em produção para React/Web SPA, Streamlit e Power BI sem acoplamento de marca.
3. Tornar explícitos no catálogo os pré-requisitos externos de execução (ex.: `ffmpeg`, `playwright>=1.66`, `edge-tts>=7.4` no estágio gratuito `--mode draft` e `gcp-vertex-ai-adc` no `--mode studio`), preservando o `scripts/harness/doctor.py` 100% offline e `stdlib-only` ([ADR-0007](0007-allowlisted-environment-doctor.md)).

## Decisão

1. **Campo opcional `external_requirements` no catálogo (`scripts/harness/config.py`, `scripts/harness/catalog.py`, `harness/catalog.toml`):**
   - `CATALOG_SKILL_KEYS` e `SkillEntry` passam a aceitar `external_requirements: tuple[str, ...] = ()` (lista deduplicada de strings não vazias, opcional).
   - `catalog.py list` exibe `, req=<itens>` apenas nas skills que declaram pré-requisitos externos, e `catalog.py list --json` expõe `"external_requirements"` em todas as entradas. `doctor.py` permanece estritamente offline, sem consultar rede ou CLI externa.
2. **Novo pack `release-craft` (`15` packs no catálogo):**
   - Adiciona `harness/packs/release-craft/` (`pack.toml`, regra `rules/release-craft.md` com `trigger: model_decision`, gate rápido `changelog-sanity` via `scripts/check_changelog.py` `stdlib-only` com `requires_glob = "CHANGELOG.md"` e skills `conventional-commits-pr` + `changelog-patch-notes`).
   - `catalog.py` recomenda `release-craft` ao detectar `CHANGELOG.md` e o classifica em `AUXILIARY_PACKS` para não elevar repositórios Perfil `1` para Perfil `2`.
3. **Nova skill `standalone` `product-video-tutorial` (`44` skills no catálogo):**
   - Estruturada em `plugin/skills/product-video-tutorial/SKILL.md` (roteador enxuto) + `references/architecture-and-adapters.md` + `references/motion-audio-and-qa.md`, zero `.py` internos, sem marca privada e composta via `composes_with` com `changelog-patch-notes`, `dtcg-design-tokens`, `verify-app`, `playwright-edge-synthetic`, `streamlit-production` e `powerbi-pbip-tmdl`.
   - `detect_hints = [".video-harness/"]` permite recomendação automática apenas quando o repositório consumidor adota o contrato `.video-harness/`.

## Consequências

- **Zero impacto no Core Bundle (`always_on`):** permanecem `4` regras core, `5` subagentes core e `6` skills universais.
- **Atualização da baseline de integridade (`harness/baseline.json`):** como `scripts/harness/config.py` e `scripts/harness/catalog.py` integram a superfície monitorada por `check_tamper.py` ([ADR-0014](0014-tamper-detection-baseline.md)), o mantenedor humano deve executar `uv run python scripts/harness/check_tamper.py --update` após revisar o diff antes do merge, restaurando `CONTROLS INTACT` no gate `controls`.
- **Paridade entre dialetos:** `tools/export_claude.py`, `tools/export_openbot.py`, `docs/CATALOG.md`, `README.md`, `AGENTS.md`, `INSTALL_WITH_AGENT.md` e `plugin/plugin.json` permanecem sincronizados com `15` packs e `44` skills.
