---
name: pipeline-ci-cd
description: "CI/CD universal e seguro no GitHub Actions: federação OIDC sem chaves estáticas, Actions fixadas por SHA de 40 caracteres, prevenção de script injection, concurrency, Environments, Reusable Workflows e FinOps 2026. Use ao criar ou revisar workflows .github/workflows/ e composite actions. Não use para pipelines exclusivos de DataOps/DABs (use dataops-ci-cd) ou Terraform puro (use terraform-iac)."
---

# CI/CD Universal e Supply Chain Security no GitHub Actions

Padrão agnóstico de stack para pipelines de integração e entrega contínua no GitHub Actions, focado em autenticidade efêmera, menor privilégio e isolamento contra injeção. Quando o pipeline promover cargas Lakehouse, PySpark, contratos ODCS ou projetos PBIP/TMDL, combine esta skill com [dataops-ci-cd](../dataops-ci-cd/SKILL.md).

## Identidade, Permissões e Cadeia de Suprimentos

1. **Federação OIDC (`id-token: write`):**
   - Proibido armazenar chaves estáticas de longa duração em secrets de repositório quando o provedor suportar federação OIDC.
   - Declare `permissions:` no topo do workflow com menor privilégio (`contents: read`) e conceda `id-token: write` apenas no job que solicita o token efêmero, vinculado a repositório, ambiente e branch autorizados.
2. **Pinning Imutável por SHA de 40 Caracteres:**
   - Toda action externa em `uses:` deve ser fixada pelo **hash SHA completo de 40 caracteres** acompanhado de comentário com a tag de versão (ex.: `actions/checkout@<40-hex-sha> # vX.Y.Z`). Proibido usar tags móveis (`@v4`, `@main`, `@latest`).
   - Todo passo `actions/checkout` deve definir `persist-credentials: false`.
   - Dependências da aplicação ou infraestrutura seguem versões exatas com lockfile verificado.

## Hardening de Execução e Prevenção de Script Injection

- **Sem interpolação direta em `run:`:** nunca injete expressões de contexto do GitHub Actions (`$ + chaves duplas`) diretamente dentro de blocos `run:`, especialmente entradas não confiáveis (títulos/corpos de PR, nomes de branch, comentários ou inputs manuais).
- Mapeie valores dinâmicos na chave `env:` do step e leia-os no shell entre aspas duplas (`"$MINHA_VAR"`).
- Defina `timeout-minutes` explícito em todo job para impedir execuções travadas ou consumo indevido de minutos de runner.

## Orquestração, Concurrency e Promoção por Ambientes

- **Controle de `concurrency`:** use `cancel-in-progress: true` em workflows de Pull Request para cancelar execuções obsoletas e economizar runners; exija `cancel-in-progress: false` em jobs de deploy (`staging`/`prod`) para evitar estado parcial corrompido.
- **GitHub Environments:** proteja promoções para `staging` e `prod` com revisores obrigatórios (*required reviewers*) e restrições de branch/tag.
- **Reusable Workflows e Composite Actions:** centralize lógica compartilhada de build, lint, segurança e deploy em `workflow_call` ou `.github/actions/*/action.yml` em vez de duplicar YAML entre repositórios.

## Orquestração Cross-Repo, Canários Zero-Tráfego e Canais de Preview

- **Tokens efêmeros via GitHub App (`actions/create-github-app-token`):** o `GITHUB_TOKEN` padrão não dispara workflows subsequentes por proteção anti-loop. Em fluxos cross-repo (`repository_dispatch` ou abertura automatizada de PR de sincronização de contratos), emita um token efêmero de GitHub App com escopo mínimo por repositório (`contents: write`, `pull-requests: write`).
- **Gate síncrono de contrato do consumidor:** em PRs do repositório produtor que alterem `contracts/`, execute de forma síncrona a suíte de validação de contrato do consumidor antes do merge para bloquear quebras silenciosas.
- **Canários zero-tráfego e canais de preview:**
  - Promova revisões em duas etapas com `gcloud run deploy --no-traffic --tag=canary`; quando o serviço validar hosts via `TrustedHostMiddleware`, envie o cabeçalho `X-Forwarded-Host` nos *smoke tests* da revisão canário antes de rotear tráfego de produção.
  - Em canais de preview via API REST do Firebase Hosting, clone integralmente `config.headers` (CSP e HSTS) para que o ambiente de preview mantenha paridade estrita com a borda de produção.

## FinOps de CI/CD Agêntico (2026)

### 1. Crédito Compartilhado e Faturamento `ceil(1 min)`

- **Pool de crédito compartilhado:** contas **Free** recebem `$12`/mês e contas **pagas pessoais (`GitHub-Pro`, `$4`/mês) / Team** recebem `$18`/mês, com reset no dia 1º às `00:00 UTC` sem rollover. Esse mesmo saldo é disputado por minutos do GitHub Actions, **GitHub Copilot Code Review** (abate do crédito de Actions em repositórios privados desde jun/2026) e **Cloud Sandboxes**. O *break-even* do plano individual pago (`GitHub-Pro`) frente ao Free ocorre por volta de `2.667 min/mês` (Linux x64).
- **Arredondamento `ceil(1 min)` por job:** cada job executado é cobrado em minutos inteiros arredondados para cima (`ceil(1 min)`). Um job de `12 s` custa `1 min` cheio; dividir um workflow em `5` micro-jobs de `20 s` multiplica a conta por `5x`, além de somar overhead de provisionamento de runner e `checkout`.

| Runner SKU | Tarifa/min | Hardware | Restrições e Regra de Uso |
| :--- | :--- | :--- | :--- |
| `ubuntu-slim` | `$0,002/min` | 1 vCPU, 5 GB RAM, 14 GB SSD | Ideal para `detect`, `ci-gate`, lint leve e scripts REST. Sem Docker-in-Docker; teto rígido de `15 min` por job. |
| `ubuntu-24.04` | `$0,006/min` | 2 vCPU, 8 GB RAM | Padrão para builds, testes médios, Docker e Playwright. **Evite `ubuntu-latest`** mutável (migra para `26.04`). |
| `ubuntu-24.04-arm` | `$0,005/min` | 2 vCPU ARM64, 8 GB RAM | **Proibido** para builds `linux/amd64` destinados ao **Cloud Run** (emulação QEMU anula ganho). Em testes puros Python/Node sem Playwright, só adote se `t_arm / t_x64 <= 1,10`. |

### 2. Topologia (`P1` vs. `P2b`), Anti-Micro-Job e Gatilhos

- **Topologia `P1` (job único consolidado):** para PRs full-stack com duração total `<= 6 min`, prefira `1` único job consolidado em `ubuntu-24.04`, eliminando overhead de orquestração e arredondamento `ceil(1 min)` repetido.
- **Topologia `P2b` (domínios + gate leve):** quando domínios pesados (ex.: backend com PostgreSQL e E2E Playwright) ultrapassarem o limiar ou exigirem `services:` distintos, use um job `detect` em `ubuntu-slim`, jobs por domínio condicionais e um job agregador `ci-gate` em `ubuntu-slim` com `if: always()` como único check obrigatório do ruleset.
- **Regra anti-micro-job:** nunca quebre em jobs separados apenas por estética. Só isole um job quando houver fronteira real de segredo, permissão (`id-token: write`), `services:`, `environment:` ou `strategy.matrix`.
- **Proibição de `on.pull_request.paths` em `required_checks`:** nunca use `on.pull_request.paths` ou `paths-ignore` em workflows que fornecem `required_checks` no ruleset — quando um PR toca só documentação, o workflow não dispara e o check trava em `Pending` indefinidamente.
- **Proibição de `push/main` duplicado:** em repositórios com fluxo exclusivo via PR (squash/merge protegido), não dispare o `ci.yml` em `push/main` em duplicidade com `pull_request`; restrinja `push` apenas a workflows pós-merge dedicados (`deploy` com `paths:`, releases por `tags:` ou sincronizações).

### 3. Fronteira Local vs. CI Server-Side e Path Filtering Anti-Bypass

O harness local (`verify.py --fast`) é **camada de aceleração** para o ciclo agêntico, enquanto o CI é a **fronteira de confiança** inviolável:

- **Nunca saem do gate de PR no CI:** autenticação/RBAC/CSRF e isolamento multi-tenant; build em Linux case-sensitive; validação de contratos OpenAPI e schemas Pydantic ↔ TypeScript; testes reais com PostgreSQL/`pgvector` e ciclo Alembic; `terraform validate` / checagem de `firebase.json`; e *smoke tests* Playwright com verificação de CSP.
- **Obrigatoriedade de `is_full=true` em CI híbrido:** todo evento `push`, alteração em lockfiles ou arquivos de configuração raiz, e qualquer execução onde `actor.endswith("[bot]")` (bots de dependência ou automação) **deve** forçar `is_full=true` no detector de escopo.
- **Padrão anti-bypass de path filtering:**
  1. Use `actions/checkout` com `fetch-depth: 2` em PRs (ou cálculo seguro da base) e compare `HEAD^1 HEAD` (com fallback two-dot caso o histórico seja raso).
  2. Liste arquivos alterados com `git -c core.quotePath=false diff --no-renames -z --name-only` para evitar escape octal de nomes Unicode, truncamento por rename ou quebra com espaços.
  3. Aplique política **fail-open**: se o `git diff` falhar, retornar vazio inesperadamente ou tocar metadados do próprio workflow, force `is_full=true`.

### 4. Higiene de Cache, Artefatos e Egress Docker

- **Cache de dependências (`10 GB` gratuitos / repo, TTL `7 dias`):**
  - Em `astral-sh/setup-uv`, declare `enable-cache: auto` e `prune-cache: true`.
  - Em `actions/setup-node` com `working-directory` não-raiz, informe `cache` e `cache-dependency-path` explícitos.
  - **Exceção de publicação OIDC:** em jobs dedicados exclusivamente a publicar pacotes (`id-token: write` + `uv publish` / `npm publish`), defina `package-manager-cache: false` (e `enable-cache: false` no `setup-uv`) para evitar leitura/escrita desnecessária de cache em job de entrega.
  - **Nunca grave cache Docker em `pull_request`:** PRs só leem cache (`cache-from`) para impedir envenenamento e despejo precoce do teto de `10 GB`.
- **Artefatos de diagnóstico (`500 MB` Free / `1 GB` `GitHub-Pro` compartilhados; excedente `$0,25/GB-mês` em GB-Hours):**
  - Todo `actions/upload-artifact` de diagnóstico (traces Playwright, logs, cobertura, screenshots) deve declarar `retention-days: 3` e `if: failure()`. Artefatos intermediários passados entre jobs via `download-artifact` devem usar `retention-days: 1` ou `2`.
- **Regra de egress Docker:**
  - Abaixo de `60` builds/mês e cache total `< 8 GB`, use `cache-from` / `cache-to: type=gha` com `scope=<imagem>` isolado por imagem para evitar colisões.
  - Acima desse patamar ou com imagens pesadas para o GCP, faça *offload* seletivo para o **Cloud Build**: aproveita `2.500` min/mês grátis em `e2-standard-2` (faturamento por segundo) rodando na mesma região do Artifact Registry com `$0,00/GiB` de egress, contra `$0,11–$0,12/GiB` cobrados ao empurrar/puxar camadas de runners externos.

### 5. Monitoramento de Billing e Cache (API `2026-03-10`)

- Agende o watchdog diário em `ubuntu-slim` com `cron` fora do minuto `:00` (ex.: `17 11 * * *`) para fugir do congestionamento de topo de hora do GitHub Actions.
- Consulte os endpoints vigentes na API versão `2026-03-10` (cabeçalho `X-GitHub-Api-Version: 2026-03-10`):
  - Consumo consolidado de billing: `GET /users/{u}/settings/billing/usage` (ou `/orgs/{o}/settings/billing/usage`).
  - Ocupação de cache do repositório: `GET /repos/{owner}/{repo}/actions/cache/usage`.

### 6. Grounding MCP/CLI, Vetores Operacionais, Orçamento por PR e Release Notes

- Use **GitHub MCP** (para lookup de SHA-40, Environments e Rulesets) e CLI `gh` sem nunca adivinhar hashes ou segredos, e valide workflows estaticamente com `check_github_workflows.py` (`FINOPS-001`..`FINOPS-010`, `--strict-finops`).
- Consulte [FinOps 2026, Vetores Operacionais e Release Notes](references/finops-2026-and-releases.md) para o checklist dos `6` vetores operacionais (`< 15%` cancelados, `< 8 GB` cache, auditoria `pytest --durations=25`/`vitest doctor`), modelo de **Orçamento Estimado por PR**, canais oficiais (`docs.github.com`, `github.blog/changelog/label/github-actions/`, `actions/runner-images/releases`) e guardrails OWASP (`LLM01`, `ASI01`, `MCP03`, `LLM02`).
