# ADR-0041: Pack Opcional `chatbot-agents` e Skills para Agentes de Chatbot

- Date: 2026-12-09
- Status: Accepted

## Context

Projetos de chatbots agênticos em produção exigem um conjunto integrado de diretrizes que vão além de RAG isolado ou governança pontual de MCP (`ai-engineering`). É necessário consolidar práticas de *Context Engineering*, preservação de *KV-Cache*, memória em camadas (CoALA), loops determinísticos e duráveis, protocolos modernos (MCP `2026-07-28`, AG-UI 1.0, A2UI), segurança por capacidades (OWASP ASI 2026 / CaMeL) e avaliação contínua (`pass^k` e OpenTelemetry GenAI), alinhadas às notas de engenharia do vault de conhecimento da Devinato (`Arquitetura Defensiva de Contexto`, `RAG Corporativo com Controle de Acesso`, `Roteamento Híbrido de Modelos` e `LLMOps`).

## Decision

- **Quatro novas skills globais em `plugin/skills/`:**
  - `chatbot-context-memory/SKILL.md`: operações *Write/Select/Compress/Isolate*, disciplina de prefixo para *KV-Cache*, *Tool Search* (`defer_loading`), *Code Mode*, memória CoALA em 4 camadas, invalidação bi-temporal e consolidação offline (*Dreaming*).
  - `chatbot-agent-loop/SKILL.md`: fronteira *Workflow vs. Agente*, 7 padrões fundamentais, critérios para multi-agente (30–40 ações, escrita *single-threaded*), *Adaptive Thinking*, detecção determinística de *doom loops*, execução durável (*Run Store* / *intent ledger* / idempotência), *Semantic Caching* e *Cascade Routing*.
  - `chatbot-protocols-hitl/SKILL.md`: pilha mínima (MCP `2026-07-28` *stateless* + AG-UI 1.0), camadas opcionais (A2UI, MCP Apps, A2A), riscos OWASP ASI01–ASI10, padrão CaMeL (*Privileged LLM* vs. *Quarantined LLM*) e HITL graduado em 4 níveis.
  - `chatbot-evals-llmops/SKILL.md`: métrica `pass^k`, avaliação em 4 camadas de *tool calling*, *outcome-first*, telemetria OpenTelemetry GenAI e playbook de adoção em 5 marcos.
- **Pack opcional `chatbot-agents` (`harness/packs/chatbot-agents/`):**
  - `pack.toml` declarando `rules = ["rules/chatbot-agents.md"]` e as 6 skills (`chatbot-context-memory`, `chatbot-agent-loop`, `chatbot-protocols-hitl`, `chatbot-evals-llmops`, `mcp-governance`, `secure-rag-design`).
  - `rules/chatbot-agents.md` (`trigger: always_on`, `< 24000` bytes, em PT-BR) resumindo os invariantes operacionais do pack.
- **Registro no harness:** `"chatbot-agents"` adicionado a `SUPPORTED_PACKS` em `scripts/harness/config.py`, com cobertura em `tests/harness/test_config.py` e `tests/harness/test_profiles.py`, além da atualização da documentação em `README.md`.

## Consequences

- `cli.py init --packs chatbot-agents` projeta `.agents/rules/chatbot-agents.md` e as 6 skills relacionadas em `<alvo>/.agents/`.
- Como `scripts/harness/config.py` pertence ao conjunto protegido do harness, este ADR registra a alteração intencional de controle e mantém `harness/baseline.json` sincronizado caso aplicável.
