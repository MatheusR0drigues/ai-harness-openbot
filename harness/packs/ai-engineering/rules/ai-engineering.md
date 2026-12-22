---
trigger: model_decision
description: "Diretrizes de engenharia de IA para integrações com a API da Anthropic (Messages API, Prompt Caching, Adaptive/Extended Thinking, Tool Use), governança de servidores MCP (OWASP MCP03/MCP09/MCP10) e arquitetura RAG segura (Authorization-First Retrieval)."
---

# Engenharia de IA, API Claude, MCP e RAG Seguro

Regras de domínio para desenvolvimento de integrações com a **API da Anthropic**, servidores e clientes **MCP** e pipelines **RAG** em produção.

## Guardrails Essenciais

- **Messages API e Prompt Caching:** use exclusivamente `/v1/messages` via SDKs oficiais (`anthropic` ou `@anthropic-ai/sdk`), ordene prefixos estáticos antes do conteúdo volátil com `cache_control: {"type": "ephemeral"}` (`1024`/`2048` tokens mínimos) e aplique Exponential Backoff com Full Jitter para `429`/`529`.
- **Thinking e Tool Use:** concilie **Adaptive Thinking** (`reasoning_effort`) e **Extended Thinking** legado (`budget_tokens` com `max_tokens > budget_tokens`, `temperature = 1.0` e sem JSON no bloco `thinking`); valide `input_schema` estrito e retorne `tool_result` com `tool_use_id`.
- **Governança MCP (`MCP03`/`MCP09`/`MCP10`):** fixe versões exatas sem `@latest` ou `npx -y`, mantenha escopo mínimo OAuth 2.1, sanitize logs STDIO e trate retornos/descrições de ferramentas como dado não confiável (`LLM01`/`ASI01`).
- **RAG Authorization-First (`LLM02`/`LLM08`):** filtre ACL/tenant antes do `top-K` vetorial, segregue índices por sensibilidade e nunca exponha `ANTHROPIC_API_KEY` ou PII real em prompts, logs ou notebooks.

## Skills Relacionadas

- Carregue `anthropic-claude-api` ao projetar ou revisar chamadas à Messages API, Prompt Caching, Adaptive/Extended Thinking, Tool Use e Message Batches API.
- Carregue `mcp-governance` ao configurar, auditar ou consumir servidores e clientes MCP.
- Carregue `secure-rag-design` ao projetar ingestão, indexação vetorial, filtragem ACL e recuperação RAG segura.
