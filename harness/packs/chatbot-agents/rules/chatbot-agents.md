---
trigger: model_decision
description: "Diretrizes de engenharia para chatbots agênticos em produção: context engineering, KV-Cache, loop determinístico, RAG híbrido com ACL, protocolos MCP/AG-UI, segurança CaMeL e evals pass^k."
---

# Agentes de Chatbot em Produção

Regras específicas do projeto para desenvolvimento de chatbots baseados em agentes de IA, integrando *Context Engineering*, *Harness Engineering* determinístico, protocolos modernos e avaliação contínua.

## Contexto, KV-Cache e Ferramentas

- **Prefixo estável e *append-only*:** ordene o prompt em estabilidade decrescente (instruções do sistema → esquemas JSON de ferramentas → documentação estática → histórico *append-only* → variáveis dinâmicas no sufixo). Nunca injete *timestamps* dinâmicos (especialmente ao segundo) no início do *system prompt* e serialize chaves JSON de forma determinística para preservar a taxa de acerto do *KV-Cache*.
- **Erros no contexto:** mantenha tentativas falhadas e mensagens de erro acionáveis no histórico recente para o modelo atualizar sua estratégia; limpe apenas resultados obsoletos e volumosos (*tool result clearing*).
- **Escala de ferramentas:** acima de ~10–15 ferramentas ou >10K tokens de definições, adote *Tool Search* (`defer_loading: true`) e `input_examples` (1 a 5 exemplos). Use *Code Mode* em microVM isolada (sem segredos em variáveis de ambiente e com *egress allowlist*) quando resultados intermediários forem grandes.
- **Memória em camadas (CoALA):** separe *Working Memory* (compacta, ≤ 25 KB / 200 linhas), *Episódica*, *Semântica* e *Procedimental*, com política explícita de TTL, invalidação bi-temporal ou consolidação offline controlada (*Dreaming*).

## Orquestração, Loop Agêntico e Roteamento

- **Simplicidade primeiro:** use *workflows* determinísticos sempre que as etapas forem conhecidas; reserve loops agênticos para problemas abertos e só adote multi-agente sob pressão real (saturação acima de 30–40 ações, isolamento estrito de credenciais/contexto ou subtarefas paralelas independentes com escrita *single-threaded*).
- **Handoffs tipados:** nunca transfira controle entre agentes via texto livre; use contratos tipados com esquema validado, *span* próprio de observabilidade e limite `max_handoff`.
- **Governança externa do loop:** imponha em código fora do modelo `max_turns`, `maxCost`, teto de crédito na chave de API, ferramenta explícita de conclusão (`final_answer`) e detector determinístico de *doom loops* por *fingerprinting* canônico de chamadas.
- **Adaptive Thinking:** preserve blocos de raciocínio (inclusive assinaturas/payloads criptografados) no histórico do turno e nunca force `tool_choice` com raciocínio estendido ativo ou na chamada final.
- **Execução durável e idempotência:** proteja ferramentas de escrita com *Run Store* / *checkpointing*, *intent ledger* e chaves de idempotência determinísticas; em *timeout*, faça reconciliação em leitura antes de reenviar.
- **Roteamento híbrido e cache semântico:** antes de chamar modelos de fronteira, aplique *Semantic Caching* no gateway (limiar típico de similaridade 0,75–0,80) e *Cascade Routing* mantendo conteúdo controlado por usuários externos fora dos sinais de decisão do roteador.

## Acesso a Conhecimento e RAG

- **Decisão econômica:** abaixo de ~20K tokens de documentação estática sem ACLs por usuário, prefira *Long Context* com *Prompt Caching*; acima desse patamar ou com permissões diferenciadas, implemente *Hybrid Search* (embeddings densos + BM25 no idioma correto + RRF) + *Contextual Retrieval* + *Reranking*.
- **Authorization-First Retrieval:** aplique filtragem de ACL/tenant **antes** do cálculo de `top-K`, nunca após a recuperação vetorial.

## Protocolos, Segurança (OWASP ASI 2026 / CaMeL) e HITL

- **Pilha mínima:** priorize **MCP (`2026-07-28`, *stateless*)** com CIMD (sem DCR) e **AG-UI 1.0** para streaming de eventos no frontend (com re-sincronização por *snapshot* em quedas de SSE).
- **Separação controle vs. dados (CaMeL):** trate conteúdo recuperado (RAG, e-mails, retornos MCP) como dado não confiável; impeça em código que dados externos dirijam parâmetros sensíveis de ferramentas.
- **HITL graduado por risco:** calibre aprovações por reversibilidade e raio de explosão (*Inform*, *Guardrailed*, *Recommend*, *Co-pilot/Maker-Checker*), exibindo ferramenta e parâmetros literais com rejeição por padrão em caso de *timeout*.

## Avaliação (`pass^k`) e Observabilidade

- **Métrica de produção:** meça **`pass^k`** (consistência em $k$ tentativas consecutivas, calculada tarefa a tarefa) e avalie primeiro o estado final no ambiente (*outcome*) antes da fluência textual ou trajetória.
- **Telemetria OTel GenAI:** emita *spans* `invoke_agent`, `plan`, `chat` e `execute_tool` propagando W3C Trace Context em `_meta` nas chamadas MCP; converta incidentes de produção em testes de regressão no gate de CI.

## Skills Relacionadas

- Carregue `chatbot-context-memory` para KV-Cache, engenharia de contexto, Tool Search, Code Mode e memória em camadas CoALA/Dreaming.
- Carregue `chatbot-agent-loop` para orquestração *workflow* vs. agente, handoffs tipados, *doom loops*, idempotência e roteamento em cascata.
- Carregue `chatbot-protocols-hitl` para MCP `2026-07-28`, AG-UI/A2UI/A2A, isolamento CaMeL e HITL graduado por risco.
- Carregue `chatbot-evals-llmops` para avaliação contínua (`pass^k`), evals em 4 camadas, observabilidade OTel GenAI e *eval harness*.
- Carregue `mcp-governance` para auditoria OWASP `MCP03`/`MCP09`/`MCP10`, pinagem exata sem `@latest`/`npx -y` e higiene STDIO.
- Carregue `secure-rag-design` para arquitetura RAG com *Authorization-First Retrieval*, proveniência e mitigação `LLM01`/`LLM02`/`LLM08`.
