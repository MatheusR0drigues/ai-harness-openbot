# ADR-0051: Evolução da Guarda `subagent_routing` para `Gemini Helium`, Validação `model:` e Roteamento Híbrido

- Status: Accepted
- Date: 2026-12-18

## Contexto

Com a evolução do Google Antigravity para a família `Gemini Helium` (incluindo os planos de esforço `low`, `medium`, `high` e `xhigh`, este último exibido na interface como `Extra`), o modo `Orchestrator` (`Neon` + `Helium`) e o suporte nativo ao campo `model:` no frontmatter YAML de subagentes, três lacunas surgiram no `ai-harness`:

1. **Bloqueio indevido e brecha de custo em `/swarm` (`scripts/harness/guards.py`):** a função `_is_light_swarm_model` aceitava apenas `flash`, `hydrogen`, `neon` (`low`/`medium`), `haiku` e `sonnet` (`low`/`medium`), bloqueando modelos `gemini-helium-*` até `high`. Ao mesmo tempo, `_HEAVY_SWARM_TOKENS` listava `"xhigh"`, mas não `"extra"` (rótulo da UI para variantes de esforço máximo como `Gemini Helium (Extra)` e `Gemini 4 Hydrogen (Extra)`).
2. **Falta de validação estática do campo `model:` em subagentes (`scripts/harness/check_structure.py`):** os 4 subagentes de tier fixo (`researcher`, `planner`, `code-reviewer`, `security-auditor`) precisam declarar `model:` no frontmatter YAML (enquanto `implementer.md` mantém escalonamento dinâmico sem `model:` fixo), exigindo validação estrita em `_check_plugin_agent` contra valores arbitrários sem quebrar os exportadores Claude Code e OpenBot.
3. **Governança desatualizada ("Roteamento Hydrogen" vs. "Roteamento Híbrido"):** as regras e skills ainda não orientavam explicitamente o uso de `Gemini Helium` em `/swarm` nem reforçavam que o `Orchestrator` (`Neon` + `Helium`) compartilha a mesma sessão e histórico — não substituindo a revisão independente em contexto novo (`code-reviewer` + `security-auditor`) no Tier 2.

## Decisão

1. **Atualização da guarda `subagent_routing` em `scripts/harness/guards.py`:**
   - Adicionar `"extra"` a `_HEAVY_SWARM_TOKENS` (junto de `"opus"`, `"pro"`, `"fable"`, `"carbon"`, `"orchestrator"`, `"argon"` e `"xhigh"`), preservando sua checagem prioritária em `_is_light_swarm_model`.
   - Adicionar `if "helium" in tokens: return True` em `_is_light_swarm_model` após a checagem de `_HEAVY_SWARM_TOKENS`, liberando `gemini-helium-*` (até `high`) e bloqueando variantes `xhigh`/`extra` e `gemini-pro-orchestrator-neon` (fail-closed, sem rede e em `< 100 ms`), mantendo compatibilidade total com `gemini-4-hydrogen-*`.
   - Promover `gemini-helium-medium` e `gemini-helium-low` na mensagem de bloqueio de `swarm`, preservando `gemini-4-hydrogen-medium`, `gemini-4-hydrogen-low`, `claude-sonnet-5-5-medium` e `flash`, sem ecoar `event.content`.
2. **Validação opcional de `model:` em `scripts/harness/check_structure.py`:**
   - Definir `AGENT_MODELS = frozenset({"inherit", "flash", "flash_lite", "pro"})` após `AUDITOR_AGENTS` e validar `meta["model"] in AGENT_MODELS` em `_check_plugin_agent` quando `"model" in meta` (entre `mainAgent` e `_check_agent_tools`), permitindo omissão de `model:` (como em `plugin/agents/implementer.md`) e mantendo sincronização com os blocos substituídos por `tools/export_claude.py` e `tools/export_openbot.py`.
3. **Evolução para Roteamento Híbrido e isolamento nos exportadores:**
   - Atualizar regras, skills e documentação operacional (`docs/agent-setup.md`, `docs/harness-principles.md`, `README.md`) para "Roteamento Híbrido" (`Gemini Helium` + consciência de limites do `Orchestrator`), preservando revisão independente no Tier 2 e adaptando os exportadores `tools/export_claude.py` e `tools/export_openbot.py` com traduções contextuais sem afetar domínios legítimos (`Neon` em `postgres-ci-integration`, `gemini-3.8-flash-tts` em `product-video-tutorial`).
4. **Regeneração de `harness/baseline.json`:**
   - Executar `scripts/harness/check_tamper.py --update` após as alterações nos módulos monitorados (`scripts/harness/guards.py` e `scripts/harness/check_structure.py`) para manter os hashes SHA-256 sincronizados e o gate `controls` verde ([ADR-0014](0014-tamper-protection-and-baseline.md), [ADR-0019](0019-subagent-routing-guard.md), [ADR-0046](0046-session-audit-guard-hook-and-worktree-hardening.md)).

## Consequências

- Workers `/swarm` com modelos `Gemini Helium` (`low`, `medium`, `high`) passam a operar sem atrito, enquanto qualquer variante `xhigh`/`extra` ou orquestrador pesado (`gemini-pro-orchestrator-neon`) continua bloqueada deterministicamente antes da execução.
- Subagentes com frontmatter `model:` inválido falham no gate `structure` antes de empacotamento ou exportação, sem conflitar com as matrizes de modelos de Claude Code e OpenBot.
- Toda modificação em `scripts/harness/guards.py` e `scripts/harness/check_structure.py` permanece auditável via `harness/baseline.json` e protegida pelo gate `controls`.
