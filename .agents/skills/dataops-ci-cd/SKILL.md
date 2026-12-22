---
name: dataops-ci-cd
description: "CI/CD para DataOps e Lakehouse: Databricks Asset Bundles, promoção Write-Audit-Publish (WAP), rollback em Delta Lake, testes PySpark em memória, validação ODCS, checagem PBIP/TMDL e FinOps. Use ao configurar pipelines de entrega DataOps, DABs e gates de dados em CI. Não use para workflows genéricos sem dados/BI (use pipeline-ci-cd) ou modelagem Medallion (use medallion-lakeflow)."
---

# CI/CD para DataOps, Lakehouse e BI Versionado

Especialização de entrega contínua para plataformas de dados sobre a base universal de GitHub Actions e supply chain descrita em [pipeline-ci-cd](../pipeline-ci-cd/SKILL.md).

## Empacotamento Declarativo e Promoção Multi-Ambiente

- **Databricks Asset Bundles:** empacote pipelines, jobs e permissões em `databricks.yml` e promova definições idênticas entre `dev`, `staging` e `prod`, parametrizando apenas catálogo, cluster e identidades federadas OIDC por ambiente.
- Valide o manifesto no Pull Request com `databricks bundle validate` antes de qualquer deploy, mantendo `cancel-in-progress: false` na chave `concurrency` de jobs de deploy/migração.

## Padrão Write-Audit-Publish (WAP) e Rollback em Delta Lake

1. **Write:** grave os dados transformados em tabela de staging, ramo ou partição isolada antes de atualizar a tabela publicada.
2. **Audit:** valide contratos, regras de qualidade e a invariante de conservação `count(entrada) == count(limpos) + count(quarentena)`.
3. **Publish:** promova o ponteiro final para os consumidores apenas após aprovação integral da auditoria.
4. **Rollback transacional:** mantenha procedimento testado de reversão imediata em Delta Lake via `RESTORE TABLE <tabela> TO VERSION AS OF <n>` sem reconstruir o histórico completo.

## Gates Shift-Left em Pull Request (Sem Cluster Remoto)

- **PySpark em memória:** execute testes unitários locais usando `StructType` explícito e `assertDataFrameEqual(..., checkRowOrder=False)` sem depender de cluster remoto.
- **Contratos ODCS e Schema Drift:** execute `datacontract lint` e `datacontract breaking` no padrão **ODCS** (*Open Data Contract Standard*) para bloquear quebras incompatíveis antes do merge.
- **Power BI PBIP/TMDL:** execute checagem estrutural de arquivos `.pbip`/`.pbir`/`.tmdl` (indentação por tabulação e ausência de PII em filtros JSON).

## Controles FinOps

- Configure limites de orçamento/alerta, *auto-termination* curto em clusters interativos e políticas de retenção e limpeza (`VACUUM`) para conter custos de computação e armazenamento ocioso.

## Releases Databricks CLI, Guardrails OWASP e Referências

- Acompanhe mudanças no esquema de `databricks.yml` e flags da CLI nos canais oficiais de Release Notes e proteja pipelines contra injeção de metadados (`LLM01`/`ASI01`/`MCP03`) e exposição de segredos (`LLM02`, incluindo `dbutils.secrets`).
- Leia [Databricks CLI, Releases e Guardrails OWASP](references/databricks-cli-and-security.md) para referências oficiais e checklist de segurança.
