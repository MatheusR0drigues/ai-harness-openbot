# Catálogo Declarativo do `ai-harness`

Fonte única de verdade: `harness/catalog.toml` (consultável em runtime por `scripts/harness/catalog.py` ou via `cli.py init --catalog` e `--recommend`).

---

## Perfis de Maturidade (`1..3`)

| Nível | Nome | Skills adicionadas ao Core (`6`) | Quando adotar |
| :--- | :--- | :--- | :--- |
| `1` | `essential` | — | Utilitários, scripts, CLIs internas, POCs e bibliotecas pequenas (`0` sinais arquiteturais). |
| `2` | `standard` | `repo-map`, `pr-impact-analysis` | Microsserviços, APIs, BFFs, servidores MCP e aplicações web (`1`–`2` sinais). |
| `3` | `platform` | `repo-map`, `pr-impact-analysis`, `create-specialist` | Lakehouses, monólitos modulares, plataformas multi-domínio e projetos BI complexos (`3`+ sinais). |

> [!NOTE]
> Todos os perfis incluem automaticamente o **Core Bundle** de `6` skills universais (`regime = core`), `4` regras core e `5` subagentes core (`researcher`, `planner`, `implementer`, `code-reviewer`, `security-auditor`).

---

## Packs Coesos (`15`)

### Categoria `stack` (`6`)

| Pack | Regras | Skills | Agentes | Gates / Hooks |
| :--- | :--- | :--- | :--- | :--- |
| `python` | `python.md` | — | — | Gates: `py-format`, `py-lint`, `py-types`, `py-tests`, `py-audit`, `py-determinism`, `py-comments`. |
| `node` | `node.md` | — | — | Gates: `node-lint`, `node-types`, `node-tests`, `node-audit`. |
| `web-ui` | `ui_ux_design.md` | `dtcg-design-tokens`, `dataviz-accessibility-darkmode`, `frontend-visual-craft` | — | Sem gates; tokens DTCG OKLCH, contraste WCAG 2.2 AA e Core Web Vitals. |
| `web-bff` | `web-bff.md` | `modular-monolith-bff`, `auth-bff-oauth` | — | Sem gates; fronteira BFF, OAuth/OIDC com cookies `__Host-`, CSRF e monólito modular. |
| `terraform` | `terraform.md` | `terraform-iac` | — | Gate: `terraform-sanity`; hook `PreToolUse` (`terraform_guard.py`) agnóstico de nuvem. |
| `azure-cloud` | `azure-cloud.md` | `entra-fabric-oidc`, `azure-terraform-waf` | — | Sem gates; arquitetura Azure (WAF/CAF), Terraform AVM, Entra ID e Microsoft Fabric com identidade federada OIDC. |

### Categoria `security` (`1`)

| Pack | Regras | Skills | Agentes | Gates / Hooks |
| :--- | :--- | :--- | :--- | :--- |
| `research-guard` | `research-policy.md` | — | — | Hook `PreToolUse` (`research_guard.py`) restringindo consulta externa a `docs/` e `<alvo>/docs/links.txt`. |

### Categoria `domain` (`6`)

| Pack | Regras | Skills | Agentes | Gates / Hooks |
| :--- | :--- | :--- | :--- | :--- |
| `data-engineering` | `data-engineering.md` | `medallion-lakeflow`, `spark-delta-optimization` | — | Gate: `spark-antipatterns` (AST PySpark/Delta). |
| `data-contracts` | `data-contracts.md` | `data-contracts-odcs`, `schema-drift-gatekeeper` | — | Sem gates; contratos ODCS declarativos e prevenção de *schema drift*. |
| `api-contracts` | `api-contracts.md` | `json-schema-cross-repo`, `openapi-contract-first`, `cross-repo-handoff` | — | Gate: `contract-hashes` (sidecars `.sha256` normalizados em LF). |
| `bi-pbip` | `bi-pbip.md` | `powerbi-pbip-tmdl`, `dataviz-accessibility-darkmode` | — | Gate: `pbip-sanity` (estrutura PBIR/`$schema`, DAX/BPA, indentação TMDL e PII). |
| `ai-engineering` | `ai-engineering.md` | `anthropic-claude-api`, `mcp-governance`, `secure-rag-design` | — | Sem gates; API Anthropic Claude, governança MCP e arquitetura RAG segura. |
| `chatbot-agents` | `chatbot-agents.md` | `chatbot-context-memory`, `chatbot-agent-loop`, `chatbot-protocols-hitl`, `chatbot-evals-llmops`, `mcp-governance`, `secure-rag-design` | — | Sem gates; *context engineering*, loop durável, protocolos MCP/AG-UI, CaMeL e evals `pass^k`. |

### Categoria `ci` (`2`)

| Pack | Regras | Skills | Agentes | Gates / Hooks |
| :--- | :--- | :--- | :--- | :--- |
| `github` | `github.md` | `pipeline-ci-cd` | — | Sem gates; workflows GitHub Actions com OIDC e Actions fixadas por SHA-40. |
| `release-craft` | `release-craft.md` | `conventional-commits-pr`, `changelog-patch-notes` | — | Gate: `changelog-sanity` (Keep a Changelog EN/PT-BR + SemVer em `CHANGELOG.md`). |

---

## Skills do Catálogo (`49` em `plugin/skills/`)

### Regime `core` (`6` universais)

| Skill | Regime | `min_profile` | Compõe com | Propósito |
| :--- | :--- | :--- | :--- | :--- |
| `spec-fast-track` | `core` | `1` | `write-tests`, `review` | Fluxo inline Tier 1 para mudanças focalizadas sem pasta em `specs/`. |
| `spec-driven` | `core` | `1` | `write-tests`, `review`, `repo-map`, `pr-impact-analysis` | Conduz entregas Tier 2 (`Specify -> Design -> Tasks -> Implement`). |
| `review` | `core` | `1` | `write-tests`, `pr-impact-analysis` | Auditoria independente baseada em evidências com veredito `PASS` ou `FAIL`. |
| `fix-bug` | `core` | `1` | `write-tests`, `review` | Correção de defeito começando por teste de regressão que falha antes do ajuste. |
| `write-tests` | `core` | `1` | `review` | Escrita de testes determinísticos com dados sintéticos e asserção comportamental. |
| `git-worktree-flow` | `core` | `1` | `review`, `pr-via-rest-api` | Ciclo Git em branch de feature com worktree opcional e confirmação de PR. |

### Regime `profile` (`3`)

| Skill | Regime | `min_profile` | Compõe com | Propósito |
| :--- | :--- | :--- | :--- | :--- |
| `repo-map` | `profile` | `2` | `spec-driven`, `create-specialist` | Mapeamento econômico do repositório via subagente de leitura. |
| `pr-impact-analysis` | `profile` | `2` | `review`, `spec-driven` | Análise de raio de impacto, contratos quebrados e riscos operacionais. |
| `create-specialist` | `profile` | `3` | `repo-map`, `mcp-governance` | Criação padronizada de subagentes especialistas locais somente leitura (`.agents/agents/<dominio>-architect.md`). |

### Regime `constellation` (`24`, vinculadas a packs)

| Skill | Regime | `min_profile` | `group` | `requires_skills` | Compõe com | Propósito |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `dtcg-design-tokens` | `constellation` | `2` | `web-ui` | — | `dataviz-accessibility-darkmode`, `frontend-visual-craft`, `verify-app` | Design Tokens W3C DTCG em 3 camadas com espaço OKLCH e SemVer. |
| `dataviz-accessibility-darkmode` | `constellation` | `2` | `web-ui` | — | `dtcg-design-tokens`, `frontend-visual-craft`, `powerbi-pbip-tmdl`, `verify-app` | Visualização acessível (Okabe-Ito, Viridis) e Dark Mode WCAG 2.2 AA. |
| `frontend-visual-craft` | `constellation` | `2` | `web-ui` | — | `dtcg-design-tokens`, `dataviz-accessibility-darkmode`, `verify-app`, `playwright-edge-synthetic` | Composição visual em 6 pilares, tipografia fluida, corte de ornamentos, motion/copy e crítica visual em browser real. |
| `modular-monolith-bff` | `constellation` | `2` | `web-bff` | — | `auth-bff-oauth`, `resilience-patterns`, `verify-app` | Fronteiras de monólito modular, contratos tipados, cursor e TanStack Query. |
| `auth-bff-oauth` | `constellation` | `2` | `web-bff` | — | `modular-monolith-bff`, `verify-app` | Autenticação BFF OAuth 2.1 + PKCE, cookies `__Host-`, CSRF e rotação de refresh token. |
| `terraform-iac` | `constellation` | `2` | `terraform` | — | `entra-fabric-oidc`, `pipeline-ci-cd` | Terraform seguro com state remoto, OIDC/WIF, `ephemeral`/`*_wo` e segregação Plan/Apply. |
| `entra-fabric-oidc` | `constellation` | `2` | `azure-cloud` | — | `terraform-iac`, `azure-terraform-waf`, `pipeline-ci-cd` | Identidade federada OIDC entre GitHub/Terraform e Entra ID / Microsoft Fabric. |
| `azure-terraform-waf` | `constellation` | `2` | `azure-cloud` | — | `entra-fabric-oidc`, `terraform-iac`, `pipeline-ci-cd`, `mcp-governance` | Arquitetura Azure (WAF/CAF), Terraform (`azurerm`/`azapi`/AVM), Key Vault, Private Endpoints e Azure MCP. |
| `medallion-lakeflow` | `constellation` | `2` | `data-engineering` | — | `spark-delta-optimization`, `data-contracts-odcs`, `etl-queue-wip` | Arquitetura Medallion (Bronze/Silver/Gold), Lakeflow e rota de quarentena/DLQ. |
| `spark-delta-optimization` | `constellation` | `2` | `data-engineering` | — | `medallion-lakeflow`, `pipeline-ci-cd` | Otimização PySpark/Delta Lake, Z-Order/Liquid Clustering e prevenção de anti-patterns. |
| `data-contracts-odcs` | `constellation` | `2` | `data-contracts` | — | `schema-drift-gatekeeper`, `medallion-lakeflow` | Contratos de dados declarativos no padrão Open Data Contract Standard (ODCS). |
| `schema-drift-gatekeeper` | `constellation` | `2` | `data-contracts` | `data-contracts-odcs` | `medallion-lakeflow`, `powerbi-pbip-tmdl` | Validação proativa de evolução de esquema e bloqueio de quebras de contrato. |
| `powerbi-pbip-tmdl` | `constellation` | `2` | `bi-pbip` | — | `dataviz-accessibility-darkmode`, `data-contracts-odcs` | Modelagem semântica Power BI em PBIP/PBIR/TMDL e boas práticas DAX. |
| `chatbot-context-memory` | `constellation` | `2` | `chatbot-agents` | — | `chatbot-agent-loop`, `secure-rag-design` | Engenharia de contexto, KV-Cache, memória CoALA e invalidação bi-temporal. |
| `chatbot-agent-loop` | `constellation` | `2` | `chatbot-agents` | — | `chatbot-context-memory`, `chatbot-protocols-hitl`, `resilience-patterns` | Orquestração durável, handoffs tipados, detecção de doom loops e Cascade Routing. |
| `chatbot-protocols-hitl` | `constellation` | `2` | `chatbot-agents` | `mcp-governance` | `chatbot-agent-loop`, `chatbot-evals-llmops` | Protocolos MCP/AG-UI/A2A, isolamento CaMeL e Human-in-the-Loop graduado por risco. |
| `chatbot-evals-llmops` | `constellation` | `2` | `chatbot-agents` | — | `chatbot-agent-loop`, `write-tests` | Avaliação contínua `pass^k`, OpenTelemetry GenAI e higiene de eval harness. |
| `pipeline-ci-cd` | `constellation` | `2` | `github` | — | `entra-fabric-oidc`, `spark-delta-optimization`, `data-contracts-odcs`, `dataops-ci-cd` | CI/CD universal no GitHub Actions com OIDC, SHA-40, concurrency, GitHub App cross-repo e canários. |
| `json-schema-cross-repo` | `constellation` | `2` | `api-contracts` | — | `openapi-contract-first`, `cross-repo-handoff`, `write-tests` | Produtor estrito Draft 2020-12 (`FormatChecker` RFC 3339), consumidor tolerante sem Ajv no bundle CSP e `.sha256`. |
| `openapi-contract-first` | `constellation` | `2` | `api-contracts` | — | `json-schema-cross-repo`, `modular-monolith-bff`, `cross-repo-handoff` | Exportação determinística offline OpenAPI 3.1, `openapi-typescript`, zero drift, `openapi-fetch` e `openapi-msw`. |
| `cross-repo-handoff` | `constellation` | `2` | `api-contracts` | — | `spec-driven`, `pr-impact-analysis`, `git-worktree-flow`, `json-schema-cross-repo`, `ecosystem-audit-triage`, `ecosystem-delivery-orchestrator` | Mapa frio (<= 1024 tokens), Handoff Brief extrativo (<= 1500 tokens), ordem Producer-First e isolamento por repositório. |
| `conventional-commits-pr` | `constellation` | `1` | `release-craft` | — | `git-worktree-flow`, `pr-impact-analysis`, `changelog-patch-notes` | Commits atômicos Conventional Commits 1.0.0 e PRs com impacto, evidência e rollback. |
| `changelog-patch-notes` | `constellation` | `1` | `release-craft` | — | `conventional-commits-pr`, `pr-impact-analysis`, `product-video-tutorial` | `CHANGELOG.md` Keep a Changelog + SemVer e Patch Notes factuais (`<= 3` entregas + `held_back`). |
| `anthropic-claude-api` | `constellation` | `2` | `ai-engineering` | — | `mcp-governance`, `secure-rag-design`, `resilience-patterns` | API da Anthropic (`/v1/messages`), SDKs, Prompt Caching, Adaptive/Extended Thinking, Tool Use e Batches. |

### Regime `standalone` (`15`, avulsas via `--skills`)

| Skill | Regime | `min_profile` | Compõe com | Propósito |
| :--- | :--- | :--- | :--- | :--- |
| `dataops-ci-cd` | `standalone` | `2` | `pipeline-ci-cd`, `medallion-lakeflow`, `data-contracts-odcs` | CI/CD DataOps: Databricks Asset Bundles, promoção WAP, rollback Delta, ODCS e PBIP. |
| `verify-app` | `standalone` | `1` | `write-tests`, `review` | Protocolo Control-Glass em 5 etapas para verificação real de apps em browser. |
| `resilience-patterns` | `standalone` | `2` | `modular-monolith-bff`, `chatbot-agent-loop` | Timeout, Backoff com Jitter, Circuit Breaker, Bulkhead, Outbox, Saga e Cache Stampede. |
| `streamlit-production` | `standalone` | `1` | `verify-app`, `write-tests` | Arquitetura Streamlit em 4 camadas, cache correto, `@st.fragment` e testes `AppTest`. |
| `etl-queue-wip` | `standalone` | `2` | `medallion-lakeflow`, `resilience-patterns` | Dimensionamento de filas ETL/streaming (Lei de Little, WIP 80–85% e backpressure). |
| `vault-graph-rag` | `standalone` | `2` | `secure-rag-design`, `repo-map` | Navegação em grafos Markdown/Obsidian por camadas para economia de tokens. |
| `pr-via-rest-api` | `standalone` | `1` | `git-worktree-flow`, `pr-impact-analysis` | Abertura de Pull Requests no GitHub via API REST HTTPS sem expor token. |
| `responsible-scraping` | `standalone` | `1` | `resilience-patterns`, `write-tests` | Coleta web responsável: `robots.txt` (RFC 9309), minimização LGPD, backoff e higiene. |
| `mcp-governance` | `standalone` | `2` | `chatbot-protocols-hitl`, `secure-rag-design` | Governança OWASP MCP (`MCP03`, `MCP09`, `MCP10`): fixação exata e escopo mínimo. |
| `secure-rag-design` | `standalone` | `2` | `mcp-governance`, `vault-graph-rag`, `chatbot-context-memory` | RAG seguro (`LLM01`, `LLM02`, `LLM08`): Authorization-First Retrieval e segregação de índices. |
| `postgres-ci-integration` | `standalone` | `2` | `write-tests`, `pipeline-ci-cd`, `secure-rag-design`, `resilience-patterns` | PostgreSQL/pgvector em `tmpfs` (`fsync=off`), Alembic completo (`VARCHAR(32)`), Outbox lease fencing e Neon condicional. |
| `playwright-edge-synthetic` | `standalone` | `2` | `verify-app`, `auth-bff-oauth`, `pipeline-ci-cd` | `bypassCSP: false`, `page.clock` para `AbortController`, `tsconfig.e2e.json`, `APIRequestContext` e `@smoke` sintético. |
| `product-video-tutorial` | `standalone` | `2` | `changelog-patch-notes`, `dtcg-design-tokens`, `verify-app`, `playwright-edge-synthetic`, `streamlit-production`, `powerbi-pbip-tmdl` | Vídeos tutoriais e patch notes determinísticos em 2 camadas (`--mode draft` US$ 0,00 -> gate -> `--mode studio` Vertex AI ADC). |
| `ecosystem-audit-triage` | `standalone` | `2` | `ecosystem-delivery-orchestrator`, `cross-repo-handoff`, `pr-impact-analysis`, `repo-map` | Auditoria e triagem read-only multi-repositório (`gh-issues`, `git-parity`, `P0`–`P3`/FinOps e `audit-candidates.json` v1.0). |
| `ecosystem-delivery-orchestrator` | `standalone` | `2` | `ecosystem-audit-triage`, `git-worktree-flow`, `fix-bug`, `write-tests`, `cross-repo-handoff`, `review`, `terraform-iac`, `changelog-patch-notes`, `product-video-tutorial` | Orquestração de entrega multi-repositório (`batch-plan`, Lote 1 `code` / Lote 2 `iac`, `1` executor/repo e `cleanup-worktrees`). |

### Pré-requisitos Externos Declarados (`external_requirements`)

Skills com dependências fora do runtime `stdlib-only` declaram `external_requirements` em `harness/catalog.toml` (exibido em `catalog.py list` e `--json`), mantendo `doctor.py` 100% offline:

| Skill | Pré-requisitos declarados | Observação de custo / escopo |
| :--- | :--- | :--- |
| `product-video-tutorial` | `ffmpeg`, `playwright>=1.66`, `edge-tts>=7.4`, `gcp-vertex-ai-adc (--mode studio)` | Estágio 1 (`--mode draft`) roda localmente a US\$ 0,00; Vertex AI ADC (`GCP_PROJECT_ID`) só é acionado no `--mode studio` após aprovação humana. |
| `ecosystem-audit-triage` | `gh (opcional)`, `terraform (opcional)` | `gh` para coleta read-only de issues e token em memória (`--gh-user`) via `ecosystem_ops.py`; `terraform` apenas na triagem de alvos IaC. |
| `ecosystem-delivery-orchestrator` | `gh (opcional)`, `terraform (opcional)` | `gh` para checagens/PRs pós-Gate Humano 2; `terraform` apenas no Lote 2 (`iac`, com segregação `plan` vs. `apply`). |

### Regime `meta` (`1`, usada no onboarding e não projetada em repositórios consumidores)

| Skill | Regime | `min_profile` | Compõe com | Propósito |
| :--- | :--- | :--- | :--- | :--- |
| `harness-setup` | `meta` | `1` | `repo-map`, `create-specialist` | Orquestra o diagnóstico, instalação do kit e organização das camadas Quente/Morna/Fria. |
