---
name: cross-repo-handoff
description: "Protocolo de programação agêntica multi-repositório sem Context Rot: mapa frio docs/context/ecosystem-contracts.md (<= 1024 tokens), Handoff Brief extrativo (<= 1500 tokens), ordem Producer-First em 3 ondas e sessão única por repositório."
---

# Cross-Repo Handoff e Orçamento de Contexto Multi-Repo

Use esta skill ao coordenar mudanças de contrato entre repositórios independentes (ex.: `catalog-service` como produtor e `public-storefront` como consumidor) sem degradar o *Prefix Caching* nem inflar a janela de contexto.

## 1. Orçamento de Contexto (Camada Quente vs. Camada Fria)

- **Camada Quente (`AGENTS.md`):** zero catálogos ou esquemas cross-repo inline. Mantenha apenas 1 ponteiro na tabela `## Mapa de Conhecimento` apontando para `docs/context/ecosystem-contracts.md`.
- **Camada Fria (`docs/context/ecosystem-contracts.md`, teto de `1024` tokens):** tabela enxuta contendo:
  - papel do repositório (`producer`, `consumer` ou `peer`);
  - contratos sob `contracts/` e seus digests `.sha256` atuais;
  - lista de repositórios pares (`peers`) declarados em `[ecosystem]` no `harness.toml`.

## 2. Handoff Brief Extrativo (`<= 1500` tokens)

Ao concluir uma alteração de contrato no produtor, gere `specs/<feature>/handoff-<par>.md` limitado a `1500` tokens contendo exclusivamente:

1. **Origem exata:** `<repo_origem>@<commit_sha>`.
2. **Contratos e digests:** lista dos arquivos `contracts/*.schema.json` e os novos digests `.sha256`.
3. **Tabela de delta estrutural:** campos adicionados/alterados, obrigatoriedade e invariantes semânticos.
4. **Critérios EARS binários:** requisitos verificáveis para o repositório consumidor.
5. **O que não mudou:** confirmação explícita das superfícies preservadas.

**Proibido:** colar código-fonte interno do produtor, transcrições brutas ou histórico completo de chat dentro do Handoff Brief.

## 3. Sequenciamento Producer-First (3 Ondas) e Isolamento

1. **Expand (Produtor):** adicione novos campos opcionais ou endpoints, atualize o sidecar `.sha256` e valide retrocompatibilidade.
2. **Adopt (Consumidor):** copie o schema e o `.sha256`, rode `contract-hashes` e adapte o parser tolerante e a UI guiado apenas pelo Handoff Brief.
3. **Contract (Major v2):** remova campos obsoletos somente após todos os consumidores migrarem.

Mantenha **1 sessão `implementer` ativa por repositório** (em worktree dedicada opcional `../wt-<repo>-<feature>`), preservando o cache de prefixo e os guardrails locais de cada repositório.
