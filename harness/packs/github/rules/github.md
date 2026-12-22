---
trigger: glob
globs: ".github/workflows/*.yml, .github/workflows/*.yaml, .github/actions/**/action.yml, .github/actions/**/action.yaml"
description: "Guardrails de segurança, cadeia de suprimentos e FinOps para workflows e composite actions do GitHub Actions."
---

# Workflows e Actions do GitHub (Segurança e FinOps)

Regras específicas do projeto para edição de arquivos em `.github/workflows/` e `.github/actions/`. Para guias completos de OIDC, cross-repo, *Canary* e FinOps 2026, carregue a skill `pipeline-ci-cd`.

## Identidade, Supply Chain e Script Injection

- **Federação OIDC (`id-token: write`):** elimine chaves estáticas de longa duração em secrets de repositório sempre que o provedor suportar OIDC. Declare `permissions:` no topo com menor privilégio (`contents: read`) e conceda `id-token: write` apenas no job que solicita o token efêmero.
- **Actions fixadas por SHA-40:** toda `uses:` externa deve usar hash SHA completo de 40 caracteres com comentário da tag (ex.: `actions/checkout@<40-hex-sha> # vX.Y.Z`); proibido usar `@v4`, `@main` ou `@latest`. Defina `persist-credentials: false` no `actions/checkout`.
- **Prevenção de script injection:** nunca interpole entradas controladas por usuários externos (título/corpo de PR, nome de branch, comentário, input manual) diretamente dentro de `run:`; mapeie na chave `env:` do step e leia com `"$VAR"`.
- **Timeouts e concorrência:** defina `timeout-minutes` em todo job; use `concurrency` com `cancel-in-progress: true` em PRs e `cancel-in-progress: false` em deploys.

## FinOps 2026 e Confiabilidade de Checks

- **Arredondamento `ceil(1 min)` e anti-micro-job:** cada job é cobrado em minutos inteiros arredondados para cima. Consolide etapas leves no mesmo job (`P1`) e só isole jobs por fronteira real de segredo, permissão, `services:`, `environment:` ou matriz (`P2b` com `detect` e `ci-gate` em `ubuntu-slim`).
- **Escolha de runner:** use `ubuntu-slim` para checks leves/API (`<= 15 min`, sem Docker), `ubuntu-24.04` para builds/testes/Docker/Playwright (evite `ubuntu-latest` mutável) e `ubuntu-24.04-arm` apenas para testes puros sem emulação `linux/amd64`.
- **Anti-bypass de ruleset:** não use `on.pull_request.paths` ou `paths-ignore` em workflows que fornecem `required_checks`, e evite duplicar `ci.yml` em `push/main` quando o repositório usa fluxo exclusivo via PR.
- Valide localmente com o gate `github-workflows-lint` (`harness/packs/github/scripts/check_github_workflows.py`).

## Skills Relacionadas

- Carregue `pipeline-ci-cd` ao criar, refatorar ou auditar workflows `.github/workflows/*.yml`, `.github/actions/**/action.yml`, ambientes GitHub, GitHub App tokens cross-repo ou orçamento FinOps 2026.
