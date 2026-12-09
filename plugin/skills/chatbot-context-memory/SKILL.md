---
name: chatbot-context-memory
description: "Engenharia de contexto e memoria para chatbots em producao: KV-Cache hit rate, operacoes Write/Select/Compress/Isolate, Tool Search, Code Mode, memoria CoALA em 4 camadas, invalidacao bi-temporal e Dreaming."
---

# Engenharia de Contexto e Memória em Chatbots

Guia operacional para projetar a janela de atenção, o *KV-Cache* e a memória persistente de chatbots agênticos, combinando **Arquitetura Defensiva de Contexto** e **Memória Virtual** com padrões de produção de 2026.

## 1. As 4 Operações de Context Engineering

Toda decisão sobre o que entra na janela do modelo deve responder a uma das quatro operações:

1. **Escrever (*Write*):** persista planos (`todo.md` / estado estruturado), notas e resultados fora da janela (banco de execução ou blocos de memória) para sobreviver a reinícios de contexto.
2. **Selecionar (*Select*):** injete apenas o estritamente pertinente ao turno atual via recuperação híbrida, busca agêntica ou carregamento sob demanda de ferramentas.
3. **Comprimir (*Compress*):** aplique compactação progressiva e limpeza de saídas antigas de ferramentas (*tool result clearing*), calibrando primeiro a preservação de *recall* (ex.: compressão extrativa antes de sumarização abstrativa) para evitar perda de fatos.
4. **Isolar (*Isolate*):** delegue buscas exploratórias ruidosas para subagentes ou *sandboxes* de código que consomem dezenas de milhares de tokens internamente e devolvem apenas um resumo destilado (1.000 a 2.000 tokens).

## 2. Disciplina de KV-Cache e Atenção em Sessões Longas

Em loops agênticos, a razão entrada:saída aproxima-se de `100:1`. Preservar o *KV-Cache* reduz custo em até 90% e *Time to First Token* (TTFT) em até 85%:

- **Ordem estrita por estabilidade temporal:**
  1. Instruções de sistema (*Goldilocks zone*: claras e com exemplos, sem árvores rígidas de `IF-ELSE`).
  2. Esquemas JSON de ferramentas (com serialização determinística de chaves).
  3. Documentação estática / base fixa.
  4. Histórico conversacional estritamente *append-only* (nunca reescreva observações antigas no meio do prefixo).
  5. Variáveis dinâmicas (data/hora, IDs de sessão, estado mutável) **somente no sufixo final**.
- **Anti-padrões de prefixo:** nunca insira *timestamps* dinâmicos (especialmente ao segundo) no topo do *system prompt*, nem adicione/remova definições de ferramentas no meio da sessão. Se precisar restringir ações por estado, prefira mascaramento de *logits* por prefixo de ação (`file_`, `browser_`, `shell_`) ou carregamento diferido via *Tool Search*.
- **Higiene de atenção (>50 chamadas):**
  - Releia/reescreva um plano curto no final do contexto para combater *lost-in-the-middle*.
  - **Mantenha tentativas falhadas e erros acionáveis no contexto:** apagar erros impede o modelo de corrigir a estratégia.
  - Em tarefas repetitivas em lote, introduza pequenas variações estruturadas na formatação das observações para evitar *few-shotting* inadvertido.

## 3. Escala de Catálogos de Ferramentas

Quando o chatbot ultrapassar ~10–15 ferramentas ou >10K tokens em definições:

- **Tool Search (`defer_loading: true`):** mantenha carregadas inicialmente apenas as 3 a 5 ferramentas mais frequentes mais a ferramenta de busca (~500 tokens), expandindo sob demanda via índice BM25/regex/vetorial.
- **Tool Use Examples (`input_examples`):** anexe 1 a 5 exemplos realistas em ferramentas com parâmetros aninhados ou convenções que JSON Schema não expressa.
- **Programmatic Tool Calling / Code Mode:** exponha APIs tipadas em *sandbox* (microVM isolada, zero segredos em `env`, *egress allowlist*) para que loops, filtros e agregações ocorram sem enviar resultados intermediários gigantes à janela do modelo.

## 4. Memória em Camadas (CoALA) e Consolidação (*Dreaming*)

Evite despejar todo o histórico em um único índice vetorial. Separe quatro camadas com políticas explícitas de TTL e invalidação:

| Camada | Conteúdo e Limite | Estratégia de Operação |
| :--- | :--- | :--- |
| **Working (Core)** | Persona, preferências ativas e estado imediato (compacto: ≤ 25 KB / 200 linhas). | Sempre no contexto; atualizado com parcimônia. |
| **Episódica** | Diário cronológico de interações e desfechos passados. | Recuperação *just-in-time* filtrada por usuário/sessão e TTL. |
| **Semântica** | Fatos declarativos, entidades e relações destiladas (distinta do RAG de documentos). | **Mem0** (preferências B2C rápidas) ou **Zep/Graphiti** (grafo bi-temporal com *event time* + *ingestion time* para auditoria B2B). |
| **Procedimental** | Playbooks, regras operacionais e padrões aprendidos. | Curada via biblioteca de *skills*, motor de políticas ou **Letta** (quando o agente gerencia seus próprios blocos versionados). |

- **Consolidação Offline (*Dreaming*):** execute rotinas assíncronas em segundo plano para cruzar notas contra *logs* reais, resolver contradições e manter resumos compactos. Imponha teto explícito de tamanho para impedir inchaço sem abstração e valide que a recuperação com memória consolidada supera a busca isolada antes de promover em produção.
