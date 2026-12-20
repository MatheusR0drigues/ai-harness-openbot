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

## 4. Sincronização Determinística (Sync Ledger e Fechamento de PRs)

Coordene sessões entre repositórios fora do Git com `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py` (`plugin/scripts/spec_sync.py`), mantendo estritamente **1 sessão por repositório**:

1. **Inicializar Ledger (`init`):** na sessão do produtor, registre `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py init --correlation-id <id> --mode cross-repo --participant <prod> --role producer --repo <slug> --repo-path <abs> --branch <branch> --handoff-path <rel> --contract contracts/<arq>.schema.json=<sha256>`.
2. **Atualizar estado (`update`):** ao passar os gates no produtor, registre `update --status PRODUCER_READY --verify-passed true --review-verdict PASS --remote-pushed true --behind-base-commits 0`. No consumidor, após validar os sidecars `.sha256` normalizados em LF em disco, registre `update --status CONSUMER_READY` com os mesmos flags de qualidade.
3. **Despachar consumidor (`dispatch`):** gere o payload estruturado `openbot.start_task` (`--transport openbot`) para o consumidor executando `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py dispatch --correlation-id <id> --target-repo <slug-consumidor>`.
4. **Aguardar sem tokens (`watch`):** na sessão produtora, execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py watch --correlation-id <id> --until CONSUMER_READY --timeout 1800` (ou `ALL_CONSUMERS_READY`) em background com `NotificationTimeoutSeconds` explícito (modo hookless OpenBot, com `--timeout` explícito).
5. **Validar paridade em disco (`parity`):** antes de gerar links de PR, execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py parity --correlation-id <id>` para recalcular em disco os digests `.sha256` normalizados em LF e confirmar gates e metadados Git (`PARITY VALID`).
6. **Fechar PRs com cross-reference mútua (`pr-links` e `record-pr`):** cada sessão abre apenas o PR do seu próprio repositório após aprovação humana explícita via `pr_via_rest_api.py --request-approval`. Gere o bloco de vínculo com `pr-links` e registre cada PR aberto com `record-pr`. Ao registrar o 2º PR, o Ledger marca `cross_ref_pending` no 1º PR; após confirmação explícita do usuário para editar o corpo do 1º PR, confirme com `record-pr --cross-ref-synced`.
7. **Fallback de closeout (`resume-hint`):** se a sessão produtora encerrar ou o `watch` atingir timeout, execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py resume-hint --correlation-id <id>` para obter o plano determinístico de retomada.
