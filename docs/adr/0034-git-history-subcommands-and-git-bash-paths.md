# ADR-0034: Subcomandos de Histórico na Política de Commit e Caminhos do Git Bash

- Date: 2026-11-29
- Status: Accepted

## Context

A adoção do kit no `databricks-etl` registrou duas lacunas em `scripts/harness/guards.py` (pedidos K-01 e K-04):

1. `git_workflow` (ADR-0029, ADR-0030) só avaliava `commit` e `push`. `git merge`, `git pull`, `git rebase`, `git cherry-pick`, `git revert` e `git am` criavam commits no `main` local ou no checkout principal sem passar por guarda; o push seguia bloqueado, mas o próximo push de branch podia levar esses commits junto.
2. No Windows, um caminho no formato do Git Bash (`/c/Users/...`) era resolvido como `C:/c/Users/...`, fora do repositório. No kit Claude exportado, o `privileged_config` o classificava como configuração global porque o caminho contém `/.claude/` (worktrees em `.claude/worktrees/`). A decisão da guarda dependia do formato do caminho, não do arquivo.

## Decision

Detalhes em `specs/git-guard-history-and-msys-paths/design.md` (D1 a D4):

- `git_workflow` aplica a `merge`, `pull`, `rebase`, `cherry-pick`, `revert` e `am` a mesma checagem de `commit`: worktree vinculada e branch que não seja `main`/`master`, com o diretório efetivo da ADR-0030 e falha fechada quando ele não é resolvido estaticamente.
- `--abort` e `--quit`, quando são os únicos argumentos, são permitidos em qualquer lugar: não criam commit e são a saída de um merge ou rebase travado. `git pull --ff-only` no checkout principal continua bloqueado; o fluxo documentado é `git fetch` e worktree a partir de `origin/main`.
- `_strip_win32_device_prefix`, primeiro passo de toda normalização de caminho das guardas e do código exportado para o Claude, converte, só no Windows, `/<letra>/resto` em `<LETRA>:/resto`. Fora do Windows o caminho não muda.

## Consequences

- No checkout principal ou em `main`, o agente não cria commits por nenhum desses subcomandos; em worktree de feature eles continuam livres.
- `_norm_win_segments` normaliza só a parte depois de `X:` com a raiz preservada, então `..` nunca sobe acima da unidade (`C:\..` é `C:\` no Windows). Isso fecha a regressão que a revisão independente achou na conversão (`/c/../<caminho>` virava caminho relativo e saía liberado) e o mesmo defeito que já existia em `main` para `C:/../<caminho>`.
- O mesmo arquivo dá a mesma decisão em `privileged_config`, `git_workflow` e `harness_integrity` com `C:\`, `C:/` ou `/c/`; configuração global real em formato Git Bash continua bloqueada.
- Não cobertos: `git reset` e `git checkout -B` (movem a branch sem criar commit), aliases de git (limitação já existente para `commit`) e caminhos `/cygdrive/c/...`.
- Os testes ponta a ponta de caminho usam as formas que o sistema oferece (três no Windows, a forma POSIX no Linux); a conversão em si é testada com strings fixas em qualquer sistema.
- `required_guards` em `harness/core.toml` não muda; `harness/baseline.json` precisa de refresh pelo humano no mesmo conjunto de mudanças.
- Repositórios com o kit (ex.: `databricks-etl`) recebem a correção com `python scripts/harness/cli.py init --force`.
