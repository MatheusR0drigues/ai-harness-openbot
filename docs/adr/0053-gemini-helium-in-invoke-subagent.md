# ADR-0053: Suporte a `Gemini Helium` Leve em `invoke_subagent` na Guarda `subagent_routing`

- Status: Accepted
- Date: 2026-12-19

## Contexto

No [ADR-0051](0051-gemini-helium-routing-and-guard-evolution.md), a guarda `subagent_routing` (`scripts/harness/guards.py`) passou a aceitar modelos leves da família `Gemini Helium` (até `high`) e bloquear `xhigh`/`extra` apenas em `_is_light_swarm_model` (`/swarm`). Entretanto, `_is_light_antigravity` — usada em `invoke_subagent` para subagentes nativos (`self`, `research`), `researcher` e `implementer` — continuava restrita a `flash` e `flash_lite`, bloqueando indevidamente delegações explícitas com `gemini-helium-low/medium/high`, `Gemini Helium (Low/Medium/High)` e `gemini-4-helium-*`.

## Decisão

1. **Atualizar `_is_light_antigravity` em `scripts/harness/guards.py`:**
   - Rejeitar strings vazias/em branco, `_is_heavy_model` (`inherit`, `fable`, `opus`, `pro`) e qualquer token presente em `_HEAVY_SWARM_TOKENS` (`opus`, `pro`, `fable`, `carbon`, `orchestrator`, `argon`, `xhigh`, `extra`).
   - Aceitar modelos em `_LIGHT_ANTIGRAVITY_MODELS`, com token `"flash"` ou com token `"helium"`, liberando `gemini-helium-low`, `gemini-helium-medium`, `gemini-helium-high`, `Gemini Helium (Low/Medium/High)` e `gemini-4-helium-*` em `invoke_subagent`, mantendo o bloqueio estrito de `xhigh`, `extra`, `inherit` (salvo escalada explícita de `implementer`) e modelos pesados.
2. **Atualizar mensagens de bloqueio e documentação:**
   - Incluir `gemini-helium-low/medium/high` nas mensagens de bloqueio de `invoke_subagent` (`self`/`research`, `researcher` e `implementer`), sem vazar conteúdo do prompt.
   - Atualizar `docs/agent-setup.md`, `README.md` e a regra correspondente em `tools/export_claude.py`, mantendo a cobertura determinística em `tests/harness/test_guards.py`.
3. **Atualizar `harness/baseline.json` ([ADR-0014](0014-tamper-protection-and-baseline.md)):**
   - Regenerar os hashes SHA-256 via `scripts/harness/check_tamper.py --update` após alterar `scripts/harness/guards.py`.

## Consequências

- Delegações via `invoke_subagent` (`self`, `research`, `researcher`, `implementer`) podem usar modelos leves da família `Gemini Helium` até `high` sem atrito.
- Variantes de esforço máximo (`xhigh`/`extra`), `inherit` (fora da escalada autorizada de `implementer`) e modelos pesados (`pro`, `opus`, `fable`, `carbon`, `orchestrator`, `argon`, `neon`) continuam bloqueados deterministicamente em `PreToolUse`.
- A integridade de `scripts/harness/guards.py` permanece auditada por `harness/baseline.json` e pelos testes do repositório canônico e dos exportadores Claude Code e OpenBot.
