---
name: cross-repo-handoff
description: "Protocolo de programação agêntica multi-repositório sem Context Rot: mapa frio docs/context/ecosystem-contracts.md (<= 1024 tokens), Handoff Brief extrativo (<= 1500 tokens), ordem Producer-First em 3 ondas e sessão única por repositório."
---

# Cross-Repo Handoff e Orçamento de Contexto Multi-Repo

Use esta skill ao coordenar mudanças de contrato entre repositórios independentes (ex.: `catalog-service` como produtor e `public-storefront` como consumidor) sem degradar o *Prefix Caching* nem inflar a janela de contexto.

## 1. Topologia, Classes Taxonômicas e Orçamento de Contexto

- **Modos de topologia em `[ecosystem]` (`harness.toml`):**
  - **Federado por Aresta:** pares conectam-se diretamente via `owned_edges`, `consumed_edges`, `communicates_with` (pode formar ciclos) e `conformance_profiles`, sem exigir repositório central.
  - **Híbrido (`control_repo`):** `role = "hybrid"` com `control_repo` fino opcional coordenando releases sem substituir a verdade local de cada repositório.
- **4 classes taxonômicas em `specs/<feature>/spec.meta.json` (`xrepo-spec-meta-v1`):**
  - `api_data`: contratos de API/payload (`contracts/*.schema.json` ou digest JCS).
  - `bidirectional`: exige `rollback_order` não vazio e `depends_on` acíclica.
  - `semantic_state`: estados, transições e `approved_scenarios` não vazio (`odcs_lite`), sem exigir `.schema.json`.
  - `fanout_1_to_n`: exige `conformance_profile`, `wave_stage` (`"canary"` ou `"rollout"`) e `canary_digest` em `rollout`.
- **Camada Quente (`AGENTS.md`):** zero catálogos ou esquemas cross-repo inline. Mantenha apenas 1 ponteiro na tabela `## Mapa de Conhecimento` apontando para `docs/context/ecosystem-contracts.md`.
- **Camada Fria (`docs/context/ecosystem-contracts.md`, teto de `1024` tokens):** tabela enxuta gerada por `validate_spec.py --render-ecosystem-index --write` contendo papel (`producer`, `consumer`, `peer`, `hybrid`), contratos/arestas e pares declarados em `[ecosystem]` no `harness.toml`.

## 2. Handoff Brief Extrativo (`<= 1500` tokens) e Selagem em Dois Tempos

Use **Selagem em Dois Tempos** com digest canônico `jcs-sha256-v1:<64-hex>` para desacoplar a revisão pré-merge do SHA mutável da branch:

1. **Tempo 1 (Pré-review / Branch):** ao concluir a alteração no produtor, gere `specs/<feature>/handoff-<par>.md` via `python scripts/harness/validate_spec.py --emit-handoff specs/<feature> --target-repo <par> --write` (limitado a `1500` tokens), contendo:
   - **Origem e digest:** `<repo_origem>`, `target_contract_digest` (`jcs-sha256-v1:...`) e `base_contract_digest`.
   - **Contratos / estados:** `contracts/*.schema.json` + `.sha256` ou `semantic_contract` / `conformance_profile`.
   - **Tabela de delta estrutural:** campos adicionados/alterados, obrigatoriedade e invariantes semânticos.
   - **Critérios EARS binários e superfícies preservadas:** requisitos verificáveis e confirmação do que não mudou.
2. **Tempo 2 (Pós-merge / Imutável):** após o merge no produtor, grave `.spec-lock.json` (`xrepo-lock-v1`) executando `python scripts/harness/validate_spec.py --seal-lock specs/<feature> --anchor-ref <sha40-ou-tag>`. O comando rejeita âncoras mutáveis (`main`, `master`, `latest`, `HEAD`) e conflito `stale base_contract_digest`.

**Proibido no Handoff Brief:** colar código-fonte interno do produtor, transcrições brutas, caminhos absolutos locais, segredos ou marcação EchoLeak (`![](http...)`, `<script`, `<iframe`, `<img`).

## 3. Sequenciamento Producer-First (3 Ondas) e Isolamento

1. **Expand (Produtor):** adicione novos campos opcionais ou endpoints, atualize o sidecar `.sha256` e valide retrocompatibilidade.
2. **Adopt (Consumidor):** copie o schema e o `.sha256`, rode `contract-hashes` e adapte o parser tolerante e a UI guiado apenas pelo Handoff Brief.
3. **Contract (Major v2):** remova campos obsoletos somente após todos os consumidores migrarem.

Mantenha **1 sessão `implementer` ativa por repositório** (em worktree dedicada opcional `../wt-<repo>-<feature>`), preservando o cache de prefixo e os guardrails locais de cada repositório.

## 4. Separação de Responsabilidades e Sync Ledger (`spec_sync.py`)

A **verdade durável** (esquemas, digest `jcs-sha256-v1`, `.spec-lock.json`, `--emit-handoff`, `--seal-lock` e `--risk-tier`) vive versionada no Git e é validada offline por `validate_spec.py` (sem estado externo). O módulo `/data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py` (`plugin/scripts/spec_sync.py`) atua exclusivamente como **runtime efêmero** de coordenação entre sessões (fora do Git), mantendo estritamente **1 sessão por repositório**:

1. **Inicializar Ledger (`init`):** na sessão do produtor, registre `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py init --correlation-id <id> --mode cross-repo --participant <prod> --role producer --repo <slug> --repo-path <abs> --branch <branch> --spec-meta specs/<feature>/spec.meta.json` (ou informe explicitamente `--handoff-path <rel>`, `--contract contracts/<arq>.schema.json=<sha256>` e `--contract-digest jcs-sha256-v1:<64-hex>` para fluxos sem `.schema.json`).
2. **Atualizar estado (`update`):** ao passar os gates no produtor, registre `update --status PRODUCER_READY --verify-passed true --review-verdict PASS --remote-pushed true --behind-base-commits 0`. No consumidor, após validar os sidecars `.sha256` normalizados em LF em disco, registre `update --status CONSUMER_READY` com os mesmos flags de qualidade.
3. **Despachar consumidor (`dispatch`):** gere o payload estruturado `openbot.start_task` (`--transport openbot`) para o consumidor executando `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py dispatch --correlation-id <id> --target-repo <slug-consumidor>`.
4. **Aguardar sem tokens (`watch`):** na sessão produtora, execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py watch --correlation-id <id> --until CONSUMER_READY --timeout 1800` (ou `ALL_CONSUMERS_READY`) em background com `NotificationTimeoutSeconds` explícito (modo hookless OpenBot, com `--timeout` explícito).
5. **Validar paridade em disco (`parity`):** antes de gerar links de PR, execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py parity --correlation-id <id>` para recalcular em disco os digests `.sha256` normalizados em LF e confirmar gates e metadados Git (`PARITY VALID`).
6. **Fechar PRs com cross-reference mútua (`pr-links` e `record-pr`):** cada sessão abre apenas o PR do seu próprio repositório após aprovação humana explícita via `pr_via_rest_api.py --request-approval`. Gere o bloco de vínculo com `pr-links` e registre cada PR aberto com `record-pr`. Ao registrar o 2º PR, o Ledger marca `cross_ref_pending` no 1º PR; após confirmação explícita do usuário para editar o corpo do 1º PR, confirme com `record-pr --cross-ref-synced`.
7. **Fallback de closeout (`resume-hint`):** se a sessão produtora encerrar ou o `watch` atingir timeout, execute `python /data/OpenBot/Shared/ai-harness-openbot/plugin/scripts/spec_sync.py resume-hint --correlation-id <id>` para obter o plano determinístico de retomada.
