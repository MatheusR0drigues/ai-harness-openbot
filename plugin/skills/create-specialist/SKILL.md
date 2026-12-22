---
name: create-specialist
description: "Cria e padroniza subagentes especialistas consultivos somente leitura em .agents/agents/<dominio>-architect.md após triagem objetiva, com grounding híbrido em skills, MCP, docs oficiais e release notes. Use ao criar especialista local em repositório com MCP exclusivo, bulk_data, paralelismo read-only ou verificação non-author. Não use para criar subagentes globais nem quando Skills e regras de pack bastarem."
---

# Criação de Subagentes Especialistas Locais (`<dominio>-architect`)

Padroniza a criação de subagentes especialistas locais **consultivos somente leitura** (`tools: [read_file, search_web]`) em `.agents/agents/<dominio>-architect.md`, voltados à higiene de contexto (*Prefix Caching* & *Observation Masking*) quando uma Skill e uma regra de pack não forem suficientes.

Use [resources/specialist-example.md](resources/specialist-example.md) como **exemplar canônico interno** (domínio sintético `billing-ledger-architect`) e [resources/specialist-template.md](resources/specialist-template.md) como molde estrutural.

## Destino Único e Triagem Obrigatória Pré-Criação

- **Destino único permitido:** `.agents/agents/<dominio>-architect.md` no repositório alvo (nunca crie especialistas no catálogo global do plugin, que preserva apenas os `5` subagentes estruturais core).
- **Regra de decisão (Triagem):** antes de criar um subagente local, comprove a presença de **pelo menos `1` dos `4` critérios objetivos** abaixo:
  1. **Ferramenta ou servidor MCP exclusivo** que o agente pai/coordenador não possui ou não deve manter carregado no contexto principal.
  2. **Isolamento dedicado de `bulk_data`** para absorver leitura pesada de schemas, catálogos, ontologias ou logs volumosos sem poluir o contexto principal.
  3. **Paralelismo somente leitura (*read-only*) independente** para investigar frentes técnicas separadas em janelas isoladas.
  4. **Verificação limpa por agente não-autor (*non-author*)** sobre domínio especializado, separada do contexto de quem implementou.
- **Quando nenhum dos `4` critérios se aplicar:** não crie subagente local; documente o conhecimento em **Skill** (`SKILL.md` + `references/`), adicione ponteiros em **Regra de Pack** (`glob` ou `model_decision`) e use o subagente core `researcher` para leituras de código.

## Roteiro de Criação (4 Passos)

### 1. Mapear os 4 Eixos do Especialista Local

Se houver ambiguidade sobre escopo, MCP ou regras locais, entreviste o humano antes de gerar o arquivo para fechar os 4 eixos:

1. **Eixo 1 — Base de Engenharia (`ai-harness` + Regras Locais):**
   - Liste as skills do harness (`../<skill>/SKILL.md` ou `.agents/skills/<skill>/SKILL.md`) e as regras locais do projeto (`.agents/rules/tech.md`, `.agents/rules/structure.md` e regras de packs ativos) que regem o domínio.
2. **Eixo 2 — Grounding Híbrido (MCP + Contratos do Repositório):**
   - Defina os servidores MCP do domínio e os contratos locais (`contracts/`, `docs/context/`) aplicáveis.
   - Estruture o protocolo em **Modo Híbrido**: consulta direta ao MCP quando acessível no subagente, ou lista objetiva do que o coordenador deve confirmar no MCP antes de enviar ao `implementer`.
3. **Eixo 3 — Mapa de Documentação Oficial e Canal de Release / Patch Notes:**
   - Restrinja `search_web` a domínios oficiais explícitos (`domain="<dominio-oficial>"`).
   - Mapeie explicitamente ao menos 1 URL de **Release Notes / Patch Notes / Changelog** para checar versões vigentes, recursos em Preview vs. GA, depreciações e breaking changes pós-corte de treinamento.
4. **Eixo 4 — Invariantes Inegociáveis e Guia para o `implementer`:**
   - Escreva 4 a 6 invariantes técnicas objetivas e verificáveis do domínio (sem prosa genérica) e defina como o especialista orienta o `implementer` em código modular e testes determinísticos.

### 2. Instanciar o Template Canônico

1. Leia [resources/specialist-template.md](resources/specialist-template.md) e o exemplar [resources/specialist-example.md](resources/specialist-example.md).
2. Salve o novo arquivo exclusivamente em `.agents/agents/<dominio>-architect.md`.
3. Mantenha o frontmatter estritamente aderente ao contrato do harness:
   - `name`: igual ao nome do arquivo sem `.md`, em kebab-case (`<dominio>-architect`), nunca colidindo com nomes reservados (`self`, `browser`, `research`, `deepagent`, `review-agent`) nem com os `5` subagentes core (`researcher`, `planner`, `implementer`, `code-reviewer`, `security-auditor`).
   - `description`: entre 30 e 1024 caracteres, **sempre entre aspas duplas**, explicando o domínio local, o grounding híbrido e quando invocar.
   - `subagent: true`, `mainAgent: false`.
   - `tools: [read_file, search_web]` (somente leitura + web).
4. Use apenas marcadores `<placeholder>` ao editar rascunhos; nunca deixe placeholders não resolvidos ou chaves duplas no arquivo final.
5. Garanta que o corpo preserve as seções de **Grounding Híbrido**, **Guardrails OWASP (`LLM01`/`ASI01`/`MCP03`/`LLM02`)** e **Entrega via `send_message`** com exatamente uma linha `VEREDITO: PASS` ou `VEREDITO: FAIL`.

### 3. Checklist Rápido dos 4 Eixos por Arquétipo Local

| Arquétipo Local | Base Local (Eixo 1) | Grounding Híbrido / MCP (Eixo 2) | Docs Oficiais e Release Notes (Eixo 3) | Invariantes-Chave (Eixo 4) |
| :--- | :--- | :--- | :--- | :--- |
| **Domínio Transacional / Ledger** (`billing-ledger-architect`) | `.agents/rules/{tech,structure}.md`, `data-contracts-odcs`, `postgres-ci-integration`, `resilience-patterns` | Contratos em `contracts/` + MCP de catálogo/esquema interno | `www.postgresql.org`, `docs.pydantic.dev` + Release Notes PostgreSQL e Pydantic | Partidas dobradas (`débitos == créditos`), append-only sem `UPDATE`/`DELETE`, `idempotency_key` única, zero PII em logs |
| **Integração / Plataforma Interna** (`<sistema>-architect`) | `.agents/rules/{tech,structure}.md`, skills de API/dados aplicáveis e regras de pack | MCP exclusivo do sistema interno + schemas OpenAPI/ODCS locais | Domínios oficiais dos fornecedores + canais de Release Notes vigentes | Contratos tipados na fronteira, timeout/backoff explícito, menor privilégio e testes determinísticos offline |

### 4. Validar com os Sensores

Após criar ou atualizar o especialista local, execute os sensores obrigatórios na raiz do repositório:

```bash
python scripts/harness/check_structure.py
python scripts/harness/verify.py --fast
```

Nenhum especialista local está pronto enquanto `check_structure.py` não imprimir `STRUCTURE VALID` e os gates aplicáveis não fecharem com código `0`.
