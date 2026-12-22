---
trigger: glob
globs: "**/*odcs*.yaml, **/*odcs*.yml, **/datacontract*.yaml, **/datacontract*.yml, contracts/**/*.yaml, contracts/**/*.yml, schemas/**/*.yaml, schemas/**/*.yml"
description: "Diretrizes para contratos de dados ODCS v3 YAML, evolução SemVer e prevenção proativa de schema drift entre produtores e consumidores."
---

# Contratos de Dados (ODCS v3) e Prevenção de Schema Drift

Regras específicas do projeto para definição, evolução e validação de contratos de dados declarativos entre produtores e consumidores.

## Contratos ODCS v3 e Evolução SemVer

- Todo manifesto ODCS YAML exposto entre domínios deve declarar identidade (`id`), versão SemVer (`MAJOR.MINOR.PATCH`), domínio proprietário, classificação LGPD/PII, esquema físico tipado com nulabilidade explícita, semântica de negócio (unidade e fuso horário) e SLAs de frescor, completude e unicidade.
- Respeite a compatibilidade SemVer: use `PATCH` para ajustes documentais, `MINOR` apenas para adição de coluna opcional (`nullable: true`) e `MAJOR` com janela *expand-contract* para remoções, renomeações ou mudanças incompatíveis de tipo/chave.
- Valide alterações em CI com `datacontract lint` e `datacontract breaking` antes de publicar nova versão.
- Nunca inclua amostras reais com PII nos exemplos do contrato; use apenas dados sintéticos.

## Fronteira Estrita e Linhagem Consumidora

- Rejeite `inferSchema=True` e `SELECT *` em fronteiras de produção, camadas Gold e views consumidas por BI; valide explicitamente com `StructType`, Pandera ou Pydantic v2.
- Desvie payloads ou lotes com *schema drift* inesperado para quarentena sem vazar valores pessoais nos logs (registre apenas nomes de colunas e tipos divergentes).
- Antes de renomear ou alterar colunas expostas, rastreie a linhagem consumidora em SQL, modelos `.tmdl`, expressões M e visuais PBIR.

## Skills Relacionadas

- Carregue `data-contracts-odcs` ao redigir, versionar ou validar manifestos ODCS v3 YAML e fluxos `datacontract lint`/`breaking`.
- Carregue `schema-drift-gatekeeper` ao projetar validação estrita em fronteiras, evolução controlada de esquema e análise de impacto em SQL ou BI/PBIP.
