---
name: chatbot-agent-loop
description: "Orquestracao, loop deterministico, execucao duravel e model routing para chatbots: escolha Workflow vs Agente, handoffs tipados, deteccao de doom loops, idempotencia, Semantic Caching e Cascade Routing."
---

# Loop Agêntico, Orquestração e Roteamento de Modelos

Diretrizes práticas para desenhar a topologia de orquestração, blindar o ciclo `Modelo → Ferramenta → Observação` em código determinístico e otimizar custo/latência por turno.

## 1. Workflow vs. Agente e Topologias de Produção

- **Regra de fronteira:** use **Workflow** determinístico sempre que as etapas forem conhecidas de antemão; reserve **Agentes** para problemas abertos ou conversacionais cujos passos dependem de resultados intermediários imprevisíveis.
- **Os 7 padrões fundamentais:**
  - *Augmented LLM*: chamada única com RAG/ferramentas/memória (FAQs avançados, consultas diretas).
  - *Routing / Adaptive Router*: classificador rápido direciona intenção para especialista ou *workflow*.
  - *Prompt Chaining*: sequência fixa com *gates* determinísticos entre etapas.
  - *Parallelization (Sectioning/Voting)*: subtarefas independentes ou moderação multi-critério simultânea.
  - *Handoffs Estruturados*: transferência explícita entre pares especialistas com contexto tipado.
  - *Supervisor-Worker (Agents-as-Tools)*: orquestrador central invoca subagentes como funções mantendo posse do tom.
  - *Evaluator-Optimizer (Reflexion)*: gerador + crítico independente (use apenas com verificadores determinísticos externos, ocultação parcial de rubrica contra *rubric gaming* e revisão somente do último rascunho).
- **Critério objetivo para Multi-Agente:** não fragmente um agente único sem evidência. Migre apenas diante de: (1) saturação acima de **30–40 ações** sem *Tool Search*, (2) necessidade estrita de isolar credenciais ou contexto exploratório, ou (3) subtarefas paralelas independentes mantendo **escritas e decisões de estado *single-threaded***.
- **Handoffs em produção:** implemente transferências como contratos tipados com esquema validado, *span* próprio de observabilidade e limite rígido `max_handoff` para impedir *coordination loops* e *silent drops*.

## 2. Adaptive Thinking e Governança Determinística do Loop

- **Raciocínio intercalado / Adaptive Thinking:** parametrize pelo dial de esforço (`reasoning_effort`) em vez de `budget_tokens` legados. Preserve integralmente blocos de raciocínio (incluindo assinaturas e payloads criptografados como `redactedContent`) no histórico do turno e **nunca force `tool_choice`** quando o raciocínio estendido estiver ativo ou na chamada final.
- **Defesas contra *Doom Loops* (em código fora do modelo):**
  1. **Fingerprinting canônico:** normalize a ordem das chaves JSON dos argumentos da ferramenta e conte repetições apenas após o modelo observar o retorno anterior. Aplique escada progressiva (ex.: observar na 2ª repetição, bloquear/orientar na 3ª, encerrar ou escalar modelo na 4ª–6ª).
  2. **Tetos independentes:** imponha `max_turns`, tempo máximo e `maxCost` no *runtime*, somados a limite de crédito na própria chave de API por cliente/agente.
  3. **Conclusão e erros acionáveis:** forneça ferramenta explícita de término (`final_answer` / `task_complete`) e devolva erros estruturados explicando o que falhou e que alternativa tentar (nunca *stack traces* crus).

## 3. Execução Durável e Idempotência em Ações de Escrita

Chatbots que executam transações ou aguardam aprovação humana não devem depender de processos HTTP efêmeros:

- **Persistência por passo:** use motor durável (Temporal), *checkpointing* nativo (LangGraph / Microsoft Agent Framework) ou um *Run Store* relacional (`agent_runs`, `agent_steps`, `agent_tool_calls`) gravado antes de avançar.
- **Intent Ledger + Reconciliação:** gere chaves de idempotência determinísticas na camada do adaptador — ex.: `(tool_name, hash(canonical_args), thread_id, attempt_bucket)`. Após *timeout* em escrita, **proíba reenvio cego**: consulte o *intent ledger* e faça reconciliação em leitura (*read-only reconcile*) para confirmar se o serviço externo aplicou o efeito (validando em contrato se a API alvo honra `Idempotency-Key` de fato).
- **Resiliência de borda:** aplique *fail-fast* em `401`/erros não recuperáveis, *backoff* exponencial com *jitter* de ±10%, respeito estrito a `Retry-After` e *circuit breaker* com estado compartilhado (ex.: Redis) entre réplicas.

## 4. Semantic Caching e Cascade Routing

Para reduzir custo e latência nos 70%–80% de subtarefas simples por turno:

1. **Camada 1 — Gateway de Cache Semântico:** intercepte consultas repetitivas via índice vetorial (HNSW em Redis/Valkey com limiar típico de similaridade de cosseno `0,75–0,80`), devolvendo respostas em milissegundos com zero tokens.
2. **Camada 2 — Filtro Lógico Determinístico:** aplique regras sub-milissegundo por nível de conta, domínio regulado ou ACL.
3. **Camada 3 — Roteador Semântico / Cascade Routing:** envie casos simples de alta confiança para modelos rápidos/abertos, casos complexos para modelos de fronteira e encaminhe a faixa de confiança intermediária (`~0,3–0,8`) para verificação em cascata ou modelo forte. **Nunca alimente o roteador com texto controlado por usuário externo não confiável** para evitar desvio de rota.
