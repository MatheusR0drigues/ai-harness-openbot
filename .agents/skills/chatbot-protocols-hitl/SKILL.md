---
name: chatbot-protocols-hitl
description: "Protocolos e seguranca para chatbots em producao: MCP stateless 2026-07-28, pilha AG-UI/A2UI/MCP Apps/A2A, riscos OWASP ASI01-ASI10, isolamento CaMeL e Human-in-the-Loop graduado por risco."
---

# Protocolos Modernos (MCP / AG-UI), Segurança CaMeL e HITL

Guia para integrar ferramentas, frontend em tempo real e controles de segurança por design em chatbots agênticos, alinhado ao **OWASP Top 10 for Agentic Applications (2026)** e à especificação **MCP `2026-07-28`**.

## 1. Pilha de Protocolos: Escolha o Mínimo Viável

Os protocolos agênticos operam em camadas complementares. Não adote camadas desnecessárias no primeiro deploy:

| Protocolo | Fronteira | Quando Adotar |
| :--- | :--- | :--- |
| **MCP (`2026-07-28`)** | Agente ↔ Ferramentas, APIs e Dados | **Obrigatório na base:** padroniza acesso a dados, SaaS, RAG e ações. |
| **AG-UI 1.0** | Backend do Agente ↔ Frontend Web/Mobile | **Pilha mínima viável (com MCP):** streaming SSE/WebSocket de tokens, deltas JSON Patch (RFC 6902), atividade de ferramentas e pausas HITL. |
| **A2UI** | Esquema declarativo de UI nativa | Somente quando o agente precisar compor cartões/formulários dinâmicos dentro de catálogo aprovado do *design system* (React, Flutter, Angular, Lit) sem JS remoto. |
| **MCP Apps (SEP-1865)** | Servidor MCP ↔ UI Web em Hosts Terceiros | Somente para distribuir widgets em *iframe* isolado com CSP estrita dentro de hosts externos. |
| **A2A (`v1.0.1+`)** | Agente ↔ Agente Externo Opaco | Somente para federar tarefas entre times/fornecedores distintos sem expor memória ou lógica interna. |

- **Detalhe crítico no frontend AG-UI 1.0:** o transporte SSE não retoma automaticamente um *stream* interrompido. Implemente re-sincronização por *snapshot* de estado na reconexão e deduplicação/idempotência em cartões de aprovação contra duplo envio.

## 2. MCP `2026-07-28` (*Stateless Core*)

Ao implementar ou auditar servidores MCP modernos (combine com `mcp-governance`):

- **Transporte *stateless*:** elimine `Mcp-Session-Id` e *handshake* obrigatório `initialize`/`initialized`; negocie versão e capacidades em `_meta` por requisição e mantenha estado de aplicação por *handles* explícitos nos argumentos.
- **Cabeçalhos e Telemetria:** exija `Mcp-Method` e `Mcp-Name` para roteamento em gateways/WAFs, `ttlMs`/`cacheScope` para cache de listagens e W3C Trace Context em `_meta`.
- **Elicitation e Tasks:** use *Multi Round-Trip Requests (MRTR)* (`InputRequiredResult` → `inputResponses`) durante requisições ativas (proibido coletar senhas/chaves em *Form mode*; OAuth de terceiros vai em *URL mode* sem *pre-fetch*). Para operações longas, use a extensão `io.modelcontextprotocol/tasks` com *polling* `tasks/get` (sem `tasks/list`, evitando vazamento entre clientes).
- **OAuth 2.1:** **DCR depreciado** — adote **Client ID Metadata Documents (CIMD)** com validação obrigatória de `iss` (RFC 9207), audiência (RFC 8707/9728) e vinculação ao emissor.

## 3. Segurança Agêntica (OWASP ASI 2026) e Padrão CaMeL

Filtros baseados apenas em LLM não impedem *indirect prompt injection* de forma confiável. Aplique defesa estrutural cobrindo **ASI01–ASI10**:

- **Padrão CaMeL (*Capabilities for Machine Learning*):**
  - Separe um **Privileged LLM (P-LLM)** — que recebe apenas o pedido confiável do usuário e planeja com referências simbólicas sem ler conteúdo externo bruto — de um **Quarantined LLM (Q-LLM)** — sem acesso a ferramentas, que extrai apenas campos tipados conforme esquema estrito de e-mails, PDFs do RAG ou retornos MCP.
  - Propague etiquetas de capacidade (proveniência e leitores autorizados) nos valores manipulados e valide políticas determinísticas em código antes de disparar qualquer ferramenta (impedindo, por exemplo, exfiltrar dados internos para endereço extraído de documento não confiável).
- **Controles complementares obrigatórios:**
  - **ASI02/ASI04 (Supply Chain e Tool Poisoning):** *allowlist* de servidores MCP internos, versões fixadas (*pinning*) e inspeção de descrições/esquemas contra instruções ocultas.
  - **ASI03 (Identidade):** tokens de curta duração por tarefa e estreitamento de escopo a cada *handoff*.
  - **ASI05 (RCE):** microVM isolada por hardware para *Code Mode* / *shell*, sem segredos em variáveis de ambiente.
  - **ASI06 (Memory Poisoning):** proveniência, TTL, segregação por usuário e filtragem de segredos antes de gravar memória.
  - **ASI07/ASI08 (Inter-agente e Cascata):** autenticação mútua entre agentes, *circuit breakers* e *kill switch* testado.

## 4. Human-in-the-Loop (HITL) Graduado por Risco

Pedir aprovação para toda ação gera fadiga de aprovação (~93% de *rubber-stamping*). Classifique cada ferramenta em 4 níveis segundo reversibilidade e raio de explosão:

| Nível | Modelo | Uso Típico | Requisito de Interface e Código |
| :--- | :--- | :--- | :--- |
| **1. Inform** | *Out-of-the-loop* | Rascunhos internos, tags de tickets, enriquecimento reversível. | Log completo para *replay* e mecanismo de desfazer (*undo*). |
| **2. Guardrailed** | *On-the-loop* | Reembolsos abaixo de teto financeiro, ações em *whitelist*. | Limites impostos em código fora do modelo; escala exceções. |
| **3. Recommend** | *In-the-loop* | E-mails externos, reembolsos altos, alterações contratuais. | Cartão conciso com **ferramenta literal, parâmetros exatos, evidência** e **rejeição por padrão em *timeout***. |
| **4. Co-pilot / Maker-Checker** | Dupla validação ou bloqueio | Exclusão de registros, IAM/privilégios, *deploys* críticos. | Aprovador nominal + segundo revisor; ações proibidas não têm ferramenta nem credencial exposta. |

- **Promoção progressiva:** lance fluxos de alto impacto em *Recommend* (100% aprovação humana) e promova para *Guardrailed* somente após sustentar **>95% de aprovação limpa** por semanas em produção.
