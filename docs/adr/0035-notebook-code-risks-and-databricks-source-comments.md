# ADR-0035: `code-risks` em Células de Notebook e Formato Fonte do Databricks no `py-comments`

- Date: 2026-11-29
- Status: Accepted

## Context

A adoção do kit no `databricks-etl` registrou duas lacunas (pedido K-09):

1. `scripts/harness/check_code_risks.py` só aplicava as regras de Python a `.py` e `.pyi`. Em repositório Databricks, a maior parte do SQL montado por f-string e das chamadas de rede sem timeout fica em células de `.ipynb`, onde o gate não olhava.
2. `harness/packs/python/scripts/verificar_comentarios.py` acusava o separador obrigatório `# COMMAND ----------` do formato fonte do Databricks como `BANNER`. O projeto isentava 8 módulos inteiros em `[comments] exempt_paths`, sem verificação de nenhum comentário deles.

## Decision

Detalhes em `specs/notebook-and-databricks-source-scanning/design.md` (D1 a D5):

- O `code-risks` extrai as células `code` de `.ipynb` e aplica as regras de Python a cada uma, com localização `<arquivo>:cell <n> line <m>`. Células `markdown`/`raw` e linhas de magia (`%`) ou shell (`!`) ficam de fora, preservando a numeração. Notebook que não é JSON ou não tem `cells` falha o gate (`CODE RISK SCAN FAILED`, exit `1`), em vez de passar.
- O `py-comments` reconhece o formato fonte do Databricks só quando a primeira linha é `# Databricks notebook source`: o cabeçalho e os separadores `# COMMAND ---` deixam de ser acusados, e o texto depois de `# MAGIC` é tratado como markdown de notebook (regras de data e de posição valem; `BANNER` e `LABEL`, que são só de comentário, não). O resto do arquivo continua verificado.

## Consequences

- SQL por f-string e chamada sem timeout em notebook passam a ser acusados nos repositórios que incluem `.ipynb` em `[code_risks] include`.
- O `databricks-etl` pode remover de `[comments] exempt_paths` os módulos de `src/shared/` no formato fonte (isenção D15 de lá) depois do `python scripts/harness/cli.py init --force`.
- Não cobertos: código em `# MAGIC %sql`/`%python` no formato fonte e as próprias linhas de magia (`%`, `!`) das células; o restante de uma célula com `%%sql` ou `%%bash` é varrido como Python. Saídas de célula seguem com o gate `secrets`.
- Limitações aceitas na revisão: no formato fonte, qualquer comentário que comece com `# MAGIC` (inclusive indentado, no fim de linha ou sem espaço, como `# MAGICAL`) é tratado como markdown e não recebe `BANNER`/`LABEL`; notebook com BOM UTF-8 falha o `code-risks` como ilegível (o Jupyter também o recusa).
- `required_guards` em `harness/core.toml` não muda; `harness/baseline.json` precisa de refresh pelo humano no mesmo conjunto de mudanças.
