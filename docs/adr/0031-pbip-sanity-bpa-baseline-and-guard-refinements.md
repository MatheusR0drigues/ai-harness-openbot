# ADR-0031: Refinamentos de Lint DAX/BPA, Linha de Base por Medida e Hook Stop em Árvore Limpa

- Date: 2026-11-27
- Status: Accepted (emenda a `ADR-0013` e evolução do pack `bi-pbip` da `ADR-0028`). O Requisito 6 (refinamento dos guardas `privileged_config` e `harness_integrity`) foi retirado em 2026-11-28; ver "Retirada do Requisito 6".
- Nota de nome: o arquivo mantém o sufixo `guard-refinements` por já estar referenciado pela spec e pelo histórico; esta entrega NÃO altera `scripts/harness/guards.py`.

## Context

Após a adoção do lint estático DAX/BPA em `harness/packs/bi-pbip/scripts/check_pbip_sanity.py` (`ADR-0028`), o uso em repositórios Power BI reais com medidas legadas evidenciou quatro atritos operacionais:

1. Identificadores entre colchetes (`[...]`) contendo barra (ex.: `[Quant. propostas aprovadas s/ recon]`) disparavam falsos positivos na regra `dax-divide`, porque apenas strings, comentários e aspas simples eram mascarados antes da busca por `/`.
2. Divisões por constantes numéricas diferentes de zero (ex.: `/ 100`, `/ 1000000`, `/ (100)`, `/ 1e6`) eram bloqueadas como `dax-divide`, apesar de o Best Practice Analyzer da Microsoft dispensar `DIVIDE()` quando o denominador constante é garantidamente não nulo.
3. A regra de estilo `dax-var-return` (medidas com 6 ou mais linhas sem `VAR` e `RETURN`) bloqueava o gate sem mecanismo de adoção gradual por medida, enquanto em Windows (`PYTHONIOENCODING=cp1252`) saídas capturadas pelo `verify.py` corrompiam acentos de caminhos `.tmdl`.
4. No hook `Stop` (`scripts/harness/hook.py` e transpilação em `tools/export_claude.py`), turnos encerrados sem nenhuma alteração no working tree Git ainda executavam `verify --fast`, disparando até 2 continuações automáticas (`ADR-0013`) em repositórios consumidores com dívida preexistente em packs.

Um quinto atrito, falsos positivos de leitura nos guardas `privileged_config` e `harness_integrity`, motivou o Requisito 6 original e foi retirado desta entrega (ver "Retirada do Requisito 6").

## Decision

1. **Evolução do gate `pbip-sanity` (`harness/packs/bi-pbip/scripts/check_pbip_sanity.py`):**
   - **`M1` (remoção léxica de `[...]`):** `_DAX_STRING_OR_COMMENT_RE` e `_strip_dax_literals_and_comments` passam a substituir identificadores entre colchetes `[...]` (incluindo colchete de fechamento escapado `]]`) por espaços preservando quebras de linha, junto com strings, comentários (`//`, `--`, `/* */`) e identificadores entre aspas simples `'...'`, antes de buscar `/` e `IFERROR()`.
   - **`M2` (denominador numérico não nulo):** `_is_nonzero_numeric_denominator` libera `/` quando o denominador imediato na expressão sanitizada for literal numérico diferente de zero (inteiro, decimal ou notação científica, com sinal ou parênteses balanceados opcionais) e não seguido pelo operador `^`, mantendo `/ 0`, `/ 0.0`, `/ (0)`, `/ (100 + [y])` e `/ 2 ^ [n]` bloqueantes.
   - **`M3` (`dax-var-return` como aviso):** medidas sem `VAR`/`RETURN` emitem achado com `severity="warning"` (`exit 0`) por padrão, com opção `--strict-var-return` para torná-las bloqueantes (`exit 1`), sem adicionar chaves em `harness.toml` nem alterar `scripts/harness/config.py`.
   - **`M4` (linha de base versionada por medida):** `load_baseline` e `write_baseline` gerenciam `harness/pbip-sanity-baseline.json` (`version: 1`) via `--baseline` e `--write-baseline`, identificando achados por chave determinística `(path, measure, rule)` sem número de linha. A supressão é restrita a `BASELINE_ELIGIBLE_RULES` (`{"dax-divide", "dax-iferror", "dax-var-return"}`), mantendo PII em filtros JSON, `$schema` PBIR e indentação TMDL sempre bloqueantes; JSON/schema inválido (inclusive chaves desconhecidas ou regras inelegíveis) falha fechado (`exit 1`), e `--write-baseline` rejeita caminhos (explícito ou padrão via symlink) que escapem da raiz do repositório (proteção contra *path traversal*). Entradas obsoletas em varredura completa emitem aviso sem falhar o gate.
   - **`M5` (UTF-8 e invariante `stdlib-only`):** `_configure_utf8_stdio()` reconfigura `sys.stdout` e `sys.stderr` para `encoding="utf-8"` (`errors="replace"`) no início de `main()`, preservando o script 100% `stdlib-only` e importando de `scripts/harness/` exclusivamente `check_secrets`.

2. **Guardas (`scripts/harness/guards.py`): sem alteração.** O arquivo é idêntico ao de `fa5275d` (`git diff fa5275d -- scripts/harness/guards.py` vazio). `privileged_config` e `harness_integrity` bloqueiam e liberam exatamente o que bloqueavam em `fa5275d`; a leitura Git direta (`git show`, `git diff`, `git log`) já é liberada pela base.

3. **Emenda explícita à `ADR-0013` no hook `Stop` (`scripts/harness/hook.py` e `tools/export_claude.py`):**
   - Introduzir `HasChangesFn` e `default_has_changes` (`git -c core.fsmonitor=false -C <target> status --porcelain --untracked-files=normal`) em `handle_stop` e `run` (e atualizar `_adapt_hook_py` em `tools/export_claude.py` para manter o espelho Claude Code alinhado).
   - Quando o working tree Git estiver limpo (`not has_changes_fn()`), o hook `Stop` zera o contador de continuações e encerra sem executar `verify --fast`.
   - `tamper_fn()` mantém precedência absoluta **antes** de `has_changes_fn()` e dos motivos terminais; erros de Git, timeout ou execução fora de repositório Git falham de forma segura (`return True`), executando `verify_fn()` normalmente e preservando o teto de `MAX_CONTINUATIONS = 2` da `ADR-0013`.
   - `run` usa `event.cwd` (quando é diretório) como raiz do detector padrão.

## Consequences

- Repositórios Power BI adotam o pack `bi-pbip` sem falsos positivos em `[colunas/medidas]` ou divisões por constantes não nulas, podendo inventariar dívida DAX legada em `harness/pbip-sanity-baseline.json` sem afrouxar checagens de PII, PBIR ou indentação TMDL.
- Turnos sem modificações locais não acionam loops de continuação no hook `Stop`.
- Os guardas permanecem exatamente como em `fa5275d`: nenhum comando passa a ser liberado ou bloqueado por esta entrega.
- **Limites assumidos (`Stop`):**
  - Um `git commit` executado sem `verify --fast` prévio deixa o working tree limpo ao fim do turno e faz o `Stop` encerrar sem rodar o gate; esse cenário permanece coberto pela regra de commit do fluxo de worktree (`ADR-0029`), pela execução obrigatória de `verify.py` antes do PR e pelo CI no GitHub.
  - Além do `git commit`, `git stash`, `git update-index --skip-worktree`/`--assume-unchanged` e entradas em `.git/info/exclude` também deixam o working tree aparentemente limpo e fazem o `Stop` pular o gate; a cobertura é a mesma.
  - Um `.pyc` ignorado e plantado em diretório do harness mantém a árvore "limpa" (`git status` não o lista); a cobertura é a mesma.
  - O atalho consulta `git status` em `event.cwd`, que pode ser outro repositório limpo; nesse caso o `Stop` pula `verify --fast` mesmo com o repositório do harness alterado. A adulteração do harness continua coberta por `tamper_fn` (incondicional), pelos gates antes do PR e pelo CI.
- **Baseline de integridade:** `harness/baseline.json` é atualizado via `scripts/harness/check_tamper.py --update` para registrar o novo digest SHA-256 de `scripts/harness/hook.py`; o digest de `scripts/harness/guards.py` volta ao de `fa5275d`.

## Correções do Gate 4 (revisão independente)

A primeira revisão independente (`code-reviewer` e `security-auditor`) reprovou o Gate 4. As correções que permanecem na entrega:

- **`--write-baseline` (major):** a raiz precisa ser raiz de repositório ou worktree Git (entrada `.git`), e o alvo precisa ser `.json` dentro dela, sem componente de diretório oculto (`.*`) no caminho relativo à raiz, fora de `scripts/harness`, sem `mcp` no nome, diferente de `harness/baseline.json` e, se já existir, uma linha de base `version: 1` válida; a combinação com caminhos parciais é recusada. O destino com `:` (stream alternativo NTFS) é recusado. A regra é neutra de IDE: uma primeira versão listava `.agents`/`.claude` pelo nome e violou a regra de vazamento de termos de outras IDEs nos packs (repositório de origem e exportadores Claude/OpenBot), então nenhum nome de diretório de IDE aparece no script do pack.
- **Denominador DAX (major):** operandos removidos (`[...]`, `'...'`, strings) viram `_` na busca de `/`, de modo que `[Atual] / [Anterior] -1` volta a ser `dax-divide`.
- **Hook `Stop` (major):** `default_has_changes` executa `git -c core.fsmonitor=false -C <raiz> status --porcelain --untracked-files=normal`, alinhado à proteção de `check_secrets.py` contra `.git/config` adulterado.

## Retirada do Requisito 6

Decisão do usuário de 2026-11-28: o Requisito 6 (refinamento dos guardas `privileged_config` e `harness_integrity`) sai desta entrega, e `scripts/harness/guards.py` volta byte a byte a `fa5275d`.

- **Motivo:** as três liberações originais (leitura Git envolvida por wrapper, `sed -n` sobre `scripts/harness` e caminho externo contendo `scripts/harness`) foram retiradas uma a uma, após as rodadas 3, 6 e 9 do Gate 4, por abrirem mutações que `fa5275d` bloqueava; a leitura Git direta já é liberada em `fa5275d` (medido em processo); e todas as reprovações do Gate 4 desde a 2ª rodada vinham dos guardas. Sem as liberações, o Requisito 6 não entregava ganho funcional e concentrava o risco de regressão num ponto sensível.
- **Histórico (REVOGADO, sem vigência):** a 2ª rodada encontrou regressões de `harness_integrity` contra `fa5275d` (destino de diretório sem barra, caminhos não canônicos, expansões `$PWD`/`~`/`/c/...`); a 3ª e a 4ª, ponto/espaço final, junctions, `-Filter`/`-Include` e `privileged_config` em wrapper; a 5ª e a 6ª, a gramática de `sed` e o cwd filho de wrapper; a 7ª e a 8ª, programa externo por ambiente/`-c`, `sudo -e`, orçamento de custo e falsos bloqueios; a 9ª, link pendente em `_resolve`, leitura Git em pipeline com `xargs rm` e 24,7 s com `env -C` ×5. Cada rodada corrigiu por remendo uma liberação que estreitava o escopo antes das checagens da base; o padrão (anti-loop) motivou a retirada.
- **Decisões de guarda REVOGADAS** (não vigoram; código, testes e critérios removidos): `G1`/`G2` (`_Segment.unwrapped`, `_GIT_VERBS`, `_GIT_GLOBAL_VALUE_OPTS`, `env_tainted`, `_MAX_PARSED_SEGMENTS`/`_MAX_ANALYZED_TOKENS`/`_MAX_PATH_COMPONENTS` e `_SegmentBudgetExceeded`, `_event_cache`, `_glob_matches_segments` memoizado, `_git_runs_external_program`, `_base_harness_net`, `_unresolved_harness_path`, dupla avaliação de cwd filho, `_resolve` memoizado e `_existing_prefix`), a lista fechada de `sed`, a exceção para caminho externo, a lista fechada de wrappers, a exceção de `-Filter`/`-Include` e `--opção=valor` em `privileged_config` (critérios 6.3 a 6.13 originais).
- **Efeito:** nenhuma mutação deixa de ser bloqueada e nenhuma leitura nova é liberada; os testes de guarda voltam ao arquivo de `fa5275d`.

## Para a spec de acompanhamento

Escopo sugerido: liberar leituras nos guardas sem estreitar o escopo antes das checagens da base (superconjunto por construção), com parser completo ou delegação a `cat`/`Read` quando houver `sed`.

**Liberações pedidas** (hoje bloqueadas ou não liberadas em `fa5275d`):

- leitura Git envolvida por wrapper (`cmd /c`, `pwsh -Command`, `timeout`, `env`, `bash -c`) sobre arquivos privilegiados (`git show origin/main:harness/core.toml`);
- `sed -n` somente leitura sobre `scripts/harness`;
- caminho absoluto externo que contém `scripts/harness` (`/tmp/scratch/scripts/harness/guards.py` em leitura ou cópia legítima);
- `rm -rf **/__pycache__` (bloqueado porque o glob `**` pode alcançar `scripts/harness`).

**Lacunas pré-existentes** (idênticas em `fa5275d`, catalogadas em `progress.md`):

- `env` aninhado além da profundidade 5 (`depth > 5` devolve `[]`): libera `cp x scripts/harness/fnmatch.py` sob sete `env`;
- `pwsh -Command "& {...}"`, alias UNC (`\\localhost\c$`) e `.git` falso em `--write-baseline` (raiz Git forjada);
- escapes de shell dentro dos tokens (crase do PowerShell, `^` do `cmd`, `\` do bash), expansão de chaves (`{a,b}`), substituição de processo (`<(...)`) e programa embutido em valor de variável de ambiente ou em `-c`;
- `copy`/`xcopy`/`New-Item`/`Tee-Object`, `python -c` com `open`, `git checkout --`, `rsync`, `install`, `dd of=`, `cmd /c rd /s /q %CD%\...`, escrita através de `ln -s`/`mklink /J` e `sed.exe -i`/`gsed`;
- nomes curtos 8.3 e semântica DOS de `?` no filtro de `_protected_parent`;
- `cd` entre segmentos, `sed`/`perl` e `ruff --output-file` dentro de `privileged_config`, pipelines PowerShell (`Get-ChildItem | Remove-Item`), agrupamento com separador interno (`(git log; Remove-Item .agents)`) e pipeline de leitura Git direta para `xargs rm` (`git ls-files harness/core.toml | xargs rm`);
- configuração Git que executa programa (`-c alias.x=!cmd`, `core.fsmonitor`, `credential.helper`, `GIT_EXTERNAL_DIFF`, `GIT_PAGER`, `GIT_CONFIG_COUNT`), `.git/config` plantado e atribuição de ambiente persistida por segmento anterior (`export X=...; git diff ...`);
- custo de análise: caminhos profundos (mais de 30 s com ~60 KB de caminhos de 255 níveis, também na base, que é cerca de 2x mais rápida) contra o timeout do hook de 30 s, cujo efeito no Antigravity é desconhecido.

A spec deve medir o custo contra `fa5275d` na mesma entrada, tratar `env -C` com duas resoluções e manter o critério de encerramento: nenhuma mutação bloqueada em `fa5275d` pode ser liberada.
