# ADR-0032: Scanner de Segredos Linear, Novas Formas Cobertas e `safe_value_patterns`

- Date: 2026-11-28
- Status: Accepted

## Context

A adoção do kit no `databricks-etl` registrou quatro lacunas em `scripts/harness/check_secrets.py` (pedidos K-05 a K-08):

1. `generic-secret-assignment` era quadrática em linha longa de identificador com separador: 20.000 caracteres de `a_` levavam cerca de 14 s. A guarda `secret_in_write` roda com timeout de 30 s; ao estourar, a escrita seguia sem decisão (falha aberta). A medição por regra achou o mesmo defeito, em menor grau, em `password-in-url`, `connection-string-credential` e `gcp-service-account-json`.
2. Nenhuma regra embutida acusava `Authorization: Bearer <token>`.
3. Escapavam senha de URL iniciada por `$` minúsculo, esquema de URL em maiúsculas, item de lista YAML (`- password: valor`), aspa escapada do JSON de `.ipynb` e senha com 8 a 11 caracteres. O `databricks-etl` mantinha regex própria para isso.
4. Nome de chave de cofre (`databricks_<nome>`) era acusado como segredo e só saía com marcador de exceção linha a linha.

## Decision

Detalhes e alternativas em `specs/kit-secrets-scanner-hardening/design.md` (D1 a D13):

- **Custo linear:** nome de campo com lookbehind de início de identificador, lookahead da palavra sensível e consumo possessivo; `password-in-url` com quantificadores limitados (esquema até 32, usuário e senha até 256); valor de `connection-string-credential` possessivo e limitado a 512; lookbehind em `sk-`/`xox`; `gcp-service-account-json` por emparelhamento linear de marcadores, com contagem de linha incremental. Sem limite de tamanho de linha: a linha é sempre varrida inteira. Teste de desempenho com 15 linhas adversariais de 200.000 caracteres.
- **`bearer-token`:** valor de 16 ou mais caracteres com ao menos um dígito; interpolação e marcadores não são acusados.
- **Formas comuns:** `password-in-url` sem distinção de caixa e com `$nome` minúsculo acusado (só nessa regra); item de lista na regra sem aspas; aspa escapada na regra genérica; mínimo 8 na família senha (`password`, `passwd`, `pwd`, `senha`, `client_secret`) e 12 nos demais campos; exclusão de nome em maiúsculas, `***` e das palavras `placeholder`, `changeme` e `redacted`.
- **`[secrets] safe_value_patterns`:** lista de padrões no `harness.toml` com gramática restrita: prefixo literal de 4 a 64 caracteres seguido de uma classe positiva de caracteres alfanuméricos, `_`, `.`, `/` e `-` com quantificador (por exemplo `databricks_[a-z0-9_]+`), validada antes de compilar; prefixos de formato de token conhecidos (`eyJ`, `sk_live_`, `ya29.`, `ghp_`, `AKIA` e outros) são recusados. Vale só para `generic-secret-assignment` e `unquoted-secret-assignment`, no gate, no diff e em escritas; nunca em `bearer-token`, `password-in-url`, `azure-sas-token`, `connection-string-credential`, regras de formato de provedor, nem em argumentos de ferramentas classificadas como `other` ou `subagent` (MCP sem escrita em arquivo e subagentes). Uma ferramenta MCP que escreve arquivo (nome com `write`/`edit`/`patch` e argumento de caminho) é classificada como escrita por `payload.py` e recebe os padrões, como já acontecia com `exempt_paths`. O `check_controls` lista os padrões ativos. Entrada inválida falha o carregamento com o índice.
- **Teste de desempenho:** teto de 2 s e razão de crescimento ≤ 3, com até 5 medições e parada na primeira que cumprir o limite, para não estourar o timeout dos testes de exportação que rodam a suíte de novo.

## Consequences

- Linhas longas e conteúdo construído para estourar o timeout deixam de passar sem varredura.
- Novos achados possíveis em repositórios com o kit: tokens Bearer, senhas curtas, URLs com esquema em maiúsculas ou senha `$minúscula`, YAML em lista e `.ipynb`. Falso positivo comprovado usa `secret-scan: allow` ou `safe_value_patterns`.
- Lacunas aceitas: esquema de URL com mais de 32 caracteres, usuário ou senha de URL com mais de 256, valor de connection string com mais de 512, segredo real escrito todo em maiúsculas com `_` (excluído como nome de variável) e `\` antes da aspa de fechamento, que deixa de contar no tamanho mínimo.
- `provider-token` deixa de casar `sk-` e `xox` precedidos de `-`, `_` ou alfanumérico (por exemplo `a-sk-...`).
- `required_guards` em `harness/core.toml` não muda; `harness/baseline.json` precisa de refresh pelo humano no mesmo conjunto de mudanças.
- O `databricks-etl` recebe a correção com `python scripts/harness/cli.py init --force` e pode remover `short-secret-assignment`, `short-secret-key-name` e `password-in-url-any-case` do seu `harness.toml`, declarando `safe_value_patterns = ["databricks_[a-z0-9_]+"]`.
- Defeito anterior, mantido e fora de escopo: em `password-in-url` o valor seguro sintático é testado sobre `usuário:senha` inteiro, então `ftp://$(x:senha)@h` e `ftp://%(a:senha)s@h` não são acusados; registrado como pendência para correção própria.
