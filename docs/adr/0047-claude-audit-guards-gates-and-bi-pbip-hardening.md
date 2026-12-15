# ADR-0047: Refinamento de Guardas, Scanners, Hooks Windows e `bi-pbip` Fast Gate (Auditoria #38–#46)

Status: Accepted  
Date: 2026-12-15

## Contexto

Uma segunda rodada de auditoria empírica sobre sessões do `ai-harness` (incluindo o export para Claude Code e execução no Windows) identificou nove pontos de atrito e falso positivo concentrados em performance de gates rápidos, precisão de scanners, heurísticas de guardas de shell/git/subagentes e codificação de subprocessos no Windows (`#38`–`#46`):

1. **Performance dos fast gates (`#38`):** `check_controls.py` e `check_secrets.py` percorriam a árvore inteira via Python em repositórios grandes em vez de aproveitar filtragem prévia via `git grep` / listagem de candidatos.
2. **Diretórios operacionais do Claude e `for`-loops somente leitura (`#39`):** `privileged_config` bloqueava leituras e operações benignas em diretórios operacionais do Claude (`~/.claude/plans/`, `~/.claude/projects/`) e comandos `git` / loops `for` de leitura.
3. **Inspeção somente leitura em `harness_integrity` (`#40`):** comandos `sed -n` (sem `-i`) e `git config --get`/`--list` disparavam bloqueio indevido de integridade do harness.
4. **Roteamento do subagente `Explore` (`#41`):** `subagent_routing` exigia `model` explícito para `Explore` mesmo quando o chamador omitia o parâmetro para herdar o padrão leve do runtime.
5. **Fluxo `git_workflow` em worktrees (`#42`):** `git merge --ff-only` e atribuições estáticas de variáveis usadas em `cd` falhavam na validação de shell/git.
6. **Comandos shell `rm -rf` seguros (`#43`):** `dangerous_shell` bloqueava limpezas seguras de diretórios efêmeros/build sem distinguir alvos destrutivos de sistema.
7. **Encoding no Windows (`#44`):** `hook.py` e `verify.py` sofriam falhas de `UnicodeEncodeError`/`UnicodeDecodeError` sob `cp1252` no Windows quando subprocessos emitiam UTF-8.
8. **Falsos positivos em scanners (`#45`):** `check_secrets.py` (e `plugin/scripts/check_secrets.py`) e `check_untrusted.py` sinalizavam falsos positivos em padrões benignos de código/documentação.
9. **Escopo do gate `pbip-sanity` (`#46`):** `harness/packs/bi-pbip/scripts/check_pbip_sanity.py` validava todos os projetos PBIP mesmo em modo `--fast`, tornando o `Stop` hook lento em repositórios BI grandes.

## Decisão

1. **Otimização de scanners e controles (`#38`, `#45`):**
   - `scripts/harness/check_controls.py`, `scripts/harness/check_secrets.py`, `plugin/scripts/check_secrets.py` e `scripts/harness/check_untrusted.py` passam a utilizar candidatos filtrados via `git` quando disponível e regras refinadas para reduzir falsos positivos sem enfraquecer detecção de segredos reais ou marcadores de risco.
2. **Precisão nos guardas (`#39`, `#40`, `#41`, `#42`, `#43`):**
   - `scripts/harness/guards.py` e `tools/export_claude.py`: liberação de diretórios operacionais do Claude (`plans/`, `projects/`), loops `for` e comandos `git` somente leitura em `privileged_config`; permissão a `sed` somente leitura e `git config --get`/`--list` em `harness_integrity`; permissão a `Explore` sem `model` explícito em `subagent_routing`; suporte a `git merge --ff-only` e variáveis estáticas em `cd` no `git_workflow`; e refinamento de `rm -rf` seguro em `dangerous_shell`.
3. **Resiliência UTF-8 no Windows (`#44`):**
   - `scripts/harness/hook.py` e `scripts/harness/verify.py` configuram `PYTHONIOENCODING=utf-8` / `PYTHONUTF8=1` e `errors="replace"` no stdio de hooks e subprocessos, prevenindo falhas sob `cp1252`.
4. **Fast gate incremental no pack `bi-pbip` (`#46`):**
   - `harness/packs/bi-pbip/pack.toml` e `harness/packs/bi-pbip/scripts/check_pbip_sanity.py` suportam `--fast` restrito aos arquivos alterados no Git.

## Consequências

- **Controles preservados:** todos os gates e guardas obrigatórios de `harness/core.toml` permanecem ativos (`CONTROLS INTACT`), mantendo bloqueios contra mutações em `cli.py` ([ADR-0009](0009-lock-the-bootstrap-root.md)), segredos reais, egresso não autorizado e commits/merges destrutivos.
- **Baseline de integridade atualizado:** `harness/baseline.json` é regenerado para refletir os hashes SHA-256 exatos de `scripts/harness/*.py` integrados na v0.6.2.
- **Release `0.6.2`:** manifestos e `CHANGELOG.md` são sincronizados para `0.6.2`, promovendo as entradas anteriores de `Unreleased` para `0.6.1`.
