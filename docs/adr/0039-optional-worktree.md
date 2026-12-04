# ADR-0039: Worktree Opcional no Fluxo Git

- Date: 2026-12-04
- Status: Accepted (substitui a obrigatoriedade de worktree da `ADR-0029`; preserva `ADR-0030` e `ADR-0034`).

## Context

A `ADR-0029` impôs, pela guarda `git_workflow`, que toda edição, `commit`, subcomando de histórico e `push` implícito ocorresse em `git worktree` vinculada. No checkout principal o agente ficava bloqueado mesmo em branch de feature. Para trabalho de uma única sessão isso é atrito sem ganho: a pessoa precisa criar e depois limpar uma worktree para qualquer ajuste. O usuário pediu a remoção da obrigatoriedade, mantendo o funcionamento normal das sessões que já abrem worktree (`.claude/worktrees/` no Claude Code e `~/.gemini/antigravity/worktrees/` no Antigravity).

## Decision

Detalhes em `specs/optional-worktree/design.md` (D1 a D5):

- `git_workflow` deixa de bloquear por estar no checkout principal. Escrita, `commit`, `merge`, `pull`, `rebase`, `cherry-pick`, `revert`, `am` e `push` (sem refspec ou com `HEAD`) passam a depender só da branch do diretório de trabalho alvo.
- A proteção de `main`/`master` não muda: continua bloqueando escrita, criação de commit e push em qualquer checkout, principal ou vinculado.
- Como a branch é lida de `HEAD` antes de o comando rodar, `git switch`/`git checkout` para `main`/`master` (ou para alvo não estático: variável, crase, `-`) seguido de `commit`, `push` ou subcomando de histórico na mesma linha de comando é bloqueado. Antes esse caso era coberto pelo bloqueio do checkout principal.
- A falha fechada para diretório não resolvido estaticamente (`ADR-0030`) e a exceção de `--abort`/`--quit` (`ADR-0034`) não mudam.
- Nenhum caminho de worktree é tratado como caso especial: `_worktree_info` segue avaliando o `.git` mais próximo do alvo, então uma worktree aninhada em `.claude/worktrees/` usa a própria branch.
- Regras, skill `git-worktree-flow` (nome mantido) e documentação passam a descrever a worktree como recomendada para trabalho em paralelo, não como exigência.

## Consequences

- Este é um afrouxamento intencional de controle: o agente pode editar e commitar no checkout principal desde que ele esteja em branch de feature.
- Sem worktree, duas sessões no mesmo checkout podem sobrescrever o trabalho uma da outra. Risco operacional aceito; a worktree continua recomendada nesse cenário.
- `git pull` no checkout principal passa a ser permitido em branch de feature e continua bloqueado em `main`/`master`; para atualizar a branch principal local o humano roda o comando, ou o agente usa `git fetch`.
- `privileged_config`, `harness_integrity`, `pr_confirmation` e `dangerous_shell` não mudam; `required_guards` em `harness/core.toml` não muda.
- O fluxo OpenBot continua orquestrando tarefas em worktree por desenho e não foi alterado.
- `harness/baseline.json` precisa de refresh pelo humano no mesmo conjunto de mudanças; repositórios com o kit recebem a mudança com `python scripts/harness/cli.py init --force`.
