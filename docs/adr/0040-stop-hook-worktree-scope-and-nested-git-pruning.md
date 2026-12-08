# ADR-0040: Escopo do Stop Hook na Worktree da Sessão e Poda de Worktrees Git Aninhadas

- Date: 2026-12-08
- Status: Accepted

## Context

Em sessões executadas dentro de git worktrees aninhadas (especialmente no Claude Code, que cria worktrees em `.claude/worktrees/<nome>`), o `Stop` hook disparava `verify --fast` entrando em timeout por dois motivos combinados:

1. **Escopo do `Stop` hook (`scripts/harness/hook.py`):** no evento `stop`, `event.cwd` já era usado para `default_has_changes`, mas `fast_verify()` e `default_tamper_notice()` continuavam ancorados em `config.REPO_ROOT` (que no Claude aponta para o checkout principal via `${CLAUDE_PROJECT_DIR}`, conforme ADR-0033). Assim, uma mudança na worktree disparava o `verify --fast` sobre o repositório principal, sem validar a worktree da sessão.
2. **Varredura de worktrees aninhadas nos walkers de disco:** sensores que usam `os.walk` / `rglob` (`check_secrets.iter_repo_files`, `verify.has_matching_file`, `check_controls.count_markers` e scanners dos packs) filtravam apenas `EXCLUDED_DIRS` (`.git`, `.venv`, etc.), percorrendo integralmente todas as cópias do repositório em `.claude/worktrees/*` a cada execução — inclusive quando `verify.py` é executado manualmente na raiz principal.

## Decision

Adotar uma correção em duas camadas complementares:

1. **Camada 1 — Escopo do `Stop` hook na worktree da sessão (`scripts/harness/hook.py`):**
   - `resolve_stop_root(cwd, repo_root)` resolve `git rev-parse --show-toplevel` a partir de `event.cwd` e valida contra `ASI03` exigindo que `git rev-parse --git-common-dir` coincida com o de `repo_root`; caso contrário, faz fallback para `repo_root`.
   - `fast_verify(root)` carrega `root / "harness.toml"` (com fallback de `core.toml` e packs em `REPO_ROOT`) e executa `verify.run_gates` com `cwd=root` e `root=root`.
   - `run()` passa `stop_root` para `fast_verify` e `default_tamper_notice` quando nenhum fake foi injetado. `handle_stop` permanece inalterado para preservar os patches estruturais de `tools/export_claude.py`.
2. **Camada 2 — Poda de worktrees e repositórios Git aninhados nos walkers:**
   - `check_secrets.should_prune_dir(parent, name)` (sincronizado em `plugin/scripts/check_secrets.py`) poda diretórios em `EXCLUDED_DIRS`, `.claude/worktrees` e qualquer subdiretório que contenha `.git` (arquivo de worktree ou pasta de clone/submódulo).
   - `check_secrets.iter_repo_files`, `verify.has_matching_file` e os walkers dos packs (`terraform`, `python`, `bi-pbip`, `data-engineering`) aplicam essa poda.
   - `check_controls.count_markers` passa a usar `check_secrets.expand_targets([], root)` (respeitando `git ls-files` e `.git/info/exclude`, com fallback para `iter_repo_files` já podado).

## Consequences

- O `Stop` hook passa a validar exatamente a worktree onde a sessão está trabalhando, tanto no Claude Code quanto no Antigravity (caso uma sessão mude de diretório para outra worktree do mesmo repositório).
- Execuções manuais de `verify.py` na raiz principal deixam de varrer `.claude/worktrees/*` ou submódulos/worktrees aninhados, evitando timeouts proporcionais ao número de worktrees.
- **Risco aceito (inalterado):** conforme ADR-0033 (D5), guardas de `PreToolUse` continuam avaliando caminhos relativos contra `REPO_ROOT`.
