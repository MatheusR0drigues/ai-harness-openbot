# ADR-0060: Aposentadoria dos Subagentes Especialistas Globais e Migração para Skills com Regras de Pack

- Status: Accepted
- Date: 2026-12-22

## Contexto

O catálogo global do `ai-harness` distribuía `10` subagentes nativos em `plugin/agents/`: `5` subagentes core de papel estrutural (`researcher`, `planner`, `implementer`, `code-reviewer` e `security-auditor`) e `5` subagentes especialistas por tecnologia (`azure-architect`, `claude-architect`, `databricks-architect`, `github-architect` e `powerbi-architect`).

Pela arquitetura de seleção de primitivas em harnesses de IA, conhecimento de domínio, sintaxe de APIs, URLs oficiais e guardrails técnicos pertencem a **Skills** sob demanda com subpastas `references/`, apoiadas por **Regras de Pack** (`trigger: glob` ou `trigger: model_decision`) com ponteiros curtos explícitos para mitigar a taxa basal de recall de skills (`46%`–`56%`). Subagentes globais existem apenas para separação estrutural de contexto, isolamento de ferramentas ou revisão independente. Manter `5` especialistas globais em `GLOBAL_AGENT_NAMES` inflava o catálogo global, duplicava conhecimento e impedia que repositórios criassem especialistas locais `*-architect` em `.agents/agents/` sem declararem `allow_override` no `harness.toml`.

Esta decisão complementa [ADR-0009](0009-lock-the-bootstrap-root.md) (raiz de recuperação `scripts/harness/cli.py` intocada), [ADR-0014](0014-tamper-detection-baseline.md) (baseline de integridade em `harness/baseline.json`) e [ADR-0049](0049-release-version-bump-gate.md) (bump SemVer sincronizado).

## Decisão

1. **Aposentadoria dos `5` especialistas globais e convergência de `GLOBAL_AGENT_NAMES`:**
   - Remover `azure-architect.md`, `claude-architect.md`, `databricks-architect.md`, `github-architect.md` e `powerbi-architect.md` de `plugin/agents/`, mantendo exclusivamente os `5` subagentes core estruturais (`researcher`, `planner`, `implementer`, `code-reviewer`, `security-auditor`).
   - Alterar `scripts/harness/config.py` para definir `GLOBAL_AGENT_NAMES = CORE_AGENT_NAMES` (`5` agentes) e remover `agents = [...]` dos manifestos `pack.toml` (`azure-cloud`, `ai-engineering`, `data-engineering`, `bi-pbip`, `github`), mantendo `"agents"` em `PACK_META_KEYS` por retrocompatibilidade estrutural.
   - Com a redução de `GLOBAL_AGENT_NAMES`, `check_structure.local_agent_collisions` deixa de acusar colisão para `.agents/agents/<dominio>-architect.md`.

2. **Migração com zero perda técnica para Skills (`49` skills) e Regras de Pack:**
   - Criar `2` novas skills de constelação com subpastas `references/`: `azure-terraform-waf` (pack `azure-cloud`) e `anthropic-claude-api` (pack `ai-engineering`), elevando o catálogo (`harness/catalog.toml`) para **`49` skills** (`6` `core`, `3` `profile`, `24` `constellation`, `15` `standalone`, `1` `meta`) e **`5` subagentes**.
   - Migrar integralmente o conteúdo exclusivo de `databricks-architect`, `powerbi-architect` e `github-architect` (incluindo URLs oficiais, canais de Release Notes, Modo Estático PBIP, split `ASI03` de ferramentas consultivas no `powerbi-modeling-mcp` e FinOps 2026) para `medallion-lakeflow`, `spark-delta-optimization`, `dataops-ci-cd`, `powerbi-pbip-tmdl` e `pipeline-ci-cd` com subpastas `references/` e gatilhos positivos/negativos em `description`.
   - Adicionar `4` novas regras de pack (`azure-cloud.md`, `github.md`, `ai-engineering.md`, `data-contracts.md`) e atualizar `3` regras (`bi-pbip.md`, `data-engineering.md`, `chatbot-agents.md`) com ponteiros curtos explícitos para as skills de cada pack, preservando o teto `< 24000` bytes.
   - Reorientar `create-specialist` exclusivamente para criação local em `.agents/agents/<dominio>-architect.md` após triagem objetiva em `4` critérios, usando exemplar interno anônimo em `plugin/skills/create-specialist/resources/specialist-example.md`.

3. **Guia de migração para `[agents].allow_override` em projetos adotantes:**
   - Repositórios que declaravam `azure-architect`, `claude-architect`, `databricks-architect`, `github-architect` ou `powerbi-architect` em `[agents].allow_override` no `harness.toml` passam a receber `ConfigError` de `config.parse`, que lista apenas os `5` subagentes permitidos.
   - Para migrar, remova os nomes aposentados de `[agents].allow_override` no `harness.toml` (se não restarem overrides core, mantenha `allow_override = []` ou omita a seção). Subagentes locais em `.agents/agents/<dominio>-architect.md` passam a funcionar sem declaração de override.

4. **Paridade, bump `0.17.0` e integridade (`ADR-0009`, `ADR-0014`, `ADR-0049`):**
   - Atualizar `tools/export_claude.py`, `tools/_claude_templates.py`, `tools/export_openbot.py`, `tools/_openbot_templates.py`, `plugin/plugin.json`, `plugin/rules/AGENTS.md`, `harness/templates/AGENTS.md`, `README.md`, `docs/CATALOG.md`, `CONTRIBUTING.md` e `harness-setup` para `49` skills, `5` subagentes e versão `0.17.0`.
   - Executar bump `MINOR` sincronizado `0.16.0 -> 0.17.0` em `pyproject.toml`, `uv.lock`, `plugin/plugin.json`, `README.md`, `CHANGELOG.md`, `tools/_claude_templates.py`, `tools/export_openbot.py` e `scripts/harness/doctor.py` (`KIT_VERSION = "0.17.0"`).
   - Preservar `scripts/harness/cli.py` intocado ([ADR-0009](0009-lock-the-bootstrap-root.md)). Como `scripts/harness/config.py` e `scripts/harness/doctor.py` integram a lista monitorada, é necessário que o mantenedor humano execute o refresh de `harness/baseline.json` via `python scripts/harness/check_tamper.py --update` ([ADR-0014](0014-tamper-detection-baseline.md)) após revisar as mudanças.

## Consequências

- O catálogo global fica enxuto (`5` subagentes core estruturais e `49` skills sob demanda com `24` `constellation` e `15` `standalone`), melhorando o recall contextual via regras de pack e desbloqueando especialistas locais `*-architect` em `.agents/agents/` sem atrito de configuração.
- Projetos adotantes que listavam especialistas aposentados em `[agents].allow_override` recebem erro explícito na validação do `harness.toml` até removerem as entradas obsoletas.
- Enquanto o mantenedor humano não rodar `python scripts/harness/check_tamper.py --update`, `scripts/harness/check_tamper.py` apontará apenas as alterações esperadas em `scripts/harness/config.py` e `scripts/harness/doctor.py` contra `harness/baseline.json`.
