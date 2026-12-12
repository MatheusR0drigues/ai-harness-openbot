---
name: pipeline-ci-cd
description: "CI/CD universal e seguro no GitHub Actions: federação OIDC sem chaves estáticas, Actions fixadas por SHA de 40 caracteres, prevenção de script injection, concurrency, Environments e Reusable Workflows."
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
